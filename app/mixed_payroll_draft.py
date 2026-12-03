"""Prepare an exact, non-persistent mixed payroll proposal from verified receipts.

Never recalculate a receipt or collapse incompatible insurance regimes.
The proposal is not payment authorization or an official export.
"""
from decimal import Decimal
from hashlib import sha256
import json

from .payroll_period_reconciliation import MAX_AMOUNT

EARNINGS = ("base_salary","overtime","commissions","bonuses","other_income")
DEDUCTIONS = ("ips_employee","absences_discount","advances","other_discount")
MONEY = EARNINGS + DEDUCTIONS + ("ips_base","gross","total_discounts","net")
SUPPLEMENTS = ("overtime_day","overtime_night","night_surcharge","holidays","family_allowance","employer_ips")


def prepare_mixed_payroll(inventory):
    """Build a reproducible draft from independent approved snapshots.

    Preserve each receipt's separate amounts, base, rate and attendance.
    A single monthly line is representable only with compatible attributes;
    this function deliberately performs no writes.
    """
    if not inventory:
        return None
    if not inventory["complete"]:
        return dict(ready=False, errors=["Faltan recibos verificados por vínculo."], totals=None, rows=[], fingerprint="")
    rows = inventory["rows"]
    errors = []
    totals = {}
    try:
        if len(rows)<2 or len({row["employment_period_id"] for row in rows})!=len(rows):
            raise ValueError("Se requieren dos o más vínculos distintos.")
        if len({row["receipt_id"] for row in rows})!=len(rows):
            raise ValueError("No se puede reutilizar un recibo en dos vínculos.")
        for row in rows:
            values, detail = row["concepts"], row["attendance"]
            if any(type(values.get(f)) is not int or not 0<=values[f]<=MAX_AMOUNT for f in MONEY):
                raise ValueError("Importes del vínculo fuera del rango admitido.")
            if any(type(detail.get(f)) is not int or not 0<=detail[f]<=MAX_AMOUNT for f in SUPPLEMENTS):
                raise ValueError("Complementos del vínculo fuera del rango admitido.")
            if (sum(values[f] for f in EARNINGS)!=values["gross"]
                    or sum(values[f] for f in DEDUCTIONS)!=values["total_discounts"]
                    or values["gross"]-values["total_discounts"]!=values["net"]):
                raise ValueError("Los conceptos de un vínculo no concilian con sus importes.")
            if (detail["period_start"],detail["period_end"])!=(row["start"],row["end"]):
                raise ValueError("La asistencia no corresponde al intervalo efectivo.")
            days=detail["days_worked"]
            hours=Decimal(str(detail["hours_worked"]))
            if (type(days) is not int or not 0<=days<=(row["end"]-row["start"]).days+1
                    or not hours.is_finite() or not 0<=hours<=days*24):
                raise ValueError("Asistencia inválida en un vínculo.")
        ordered=sorted(rows,key=lambda row:row["start"])
        if any(b["start"]<=a["end"] for a,b in zip(ordered,ordered[1:])):
            raise ValueError("Los intervalos de la propuesta se superponen.")
        totals={f:sum(row["concepts"][f] for row in rows) for f in MONEY}
        totals.update({f:sum(row["attendance"][f] for row in rows) for f in SUPPLEMENTS})
        totals["days_worked"]=sum(row["attendance"]["days_worked"] for row in rows)
        totals["hours_worked"]=sum((Decimal(str(row["attendance"]["hours_worked"])) for row in rows),Decimal(0))
        if any(totals[f]>MAX_AMOUNT for f in MONEY+SUPPLEMENTS):
            errors.append("Los importes consolidados exceden el rango de la nómina.")
        if any(totals[f]!=inventory["totals"][f] for f in ("gross","ips_employee","total_discounts","net")):
            raise ValueError("Los totales no coinciden con el inventario verificado.")
        rates={Decimal(str(row["concepts"]["ips_rate"])) for row in rows}
        regimes={row["ips_contributor"] for row in rows}
        methods={str(row["attendance"].get("payment_method") or "").strip() for row in rows}
        if len(regimes)!=1 or len(rates)!=1:
            errors.append("Los vínculos tienen distinta condición o tasa IPS; necesitan líneas independientes.")
        else:
            totals["ips_rate"]=next(iter(rates))
            # Rounding each approved receipt can legitimately differ from
            # rounding a combined base. Never adjust the approved deduction.
            from .labor_calculator import amount
            if amount(Decimal(totals["ips_base"])*totals["ips_rate"]/100)!=totals["ips_employee"]:
                errors.append("El aporte IPS sumado no coincide con una única base redondeada; conservar los tramos por separado.")
        if len(methods)!=1 or "" in methods:
            errors.append("Las formas de pago no son únicas y documentadas; conservar los tramos por separado.")
        else:
            totals["payment_method"]=next(iter(methods))
        evidence=[dict(period_id=row["employment_period_id"],receipt_id=row["receipt_id"],
                       fingerprint=row["source_fingerprint"],start=row["start"].isoformat(),
                       end=row["end"].isoformat()) for row in ordered]
        signature=sha256(json.dumps(evidence,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        return dict(ready=False,errors=[str(exc)],totals=None,rows=[],fingerprint="")
    return dict(ready=not errors,errors=errors,totals=totals,rows=ordered,fingerprint=signature)


def verified_mixed_values(db, employee, periods, first, last):
    """Internal payroll values for a documented, representable mixed month.

    No official declaration or second payment is created. Reject mismatched
    current IPS status, incompatible receipts and any unverified interval.
    """
    from .mixed_payroll_sources import employee_mixed_receipt_inventory
    from .payroll_period_reconciliation import FIELDS
    inventory=employee_mixed_receipt_inventory(db,employee,periods,first.year,first.month)
    draft=prepare_mixed_payroll(inventory)
    if not draft or not draft["ready"]:
        raise ValueError("Nómina mixta: "+("; ".join(draft["errors"]) if draft else "faltan vínculos efectivos."))
    rows=draft["rows"]
    if any(row["ips_contributor"] != bool(employee.ips_contributor) for row in rows):
        raise ValueError("Nómina mixta: condición IPS actual difiere de los recibos; requiere revisión.")
    totals=draft["totals"]
    values={k:totals[k] for k in MONEY+("ips_rate",)}
    ids=", ".join("#"+str(row["receipt_id"]) for row in rows)
    values.update(employee_id=employee.id,
                  ips_basis_note=("Consolidación de recibos aprobados "+ids)[:300],
                  other_discount_note="Ver respaldo de descuentos en los recibos individuales." if totals["other_discount"] else "")
    detail={k:totals[k] for k in SUPPLEMENTS+("days_worked","hours_worked","payment_method")}
    # The enclosing range is a display envelope, NOT continuous employment.
    # Exact dates of each interval are persisted separately at closure.
    detail.update(period_start=rows[0]["start"],period_end=rows[-1]["end"])
    allocations=[dict(employment_period_id=row["employment_period_id"],
        start=row["start"].isoformat(),end=row["end"].isoformat(),receipt_id=row["receipt_id"],
        source_fingerprint=row["source_fingerprint"],**{f:row["amounts"][f] for f in FIELDS}) for row in rows]
    return values,detail,allocations,draft["fingerprint"]


def validate_mixed_line(db, employee, periods, first,last,line,detail):
    values,expected,allocations,signature=verified_mixed_values(db,employee,periods,first,last)
    if any(getattr(line,k,None)!=v for k,v in values.items()):
        raise ValueError("Nómina mixta: la fila no coincide exactamente con los recibos aprobados vigentes.")
    if detail is None or any(getattr(detail,k,None)!=v for k,v in expected.items()):
        raise ValueError("Nómina mixta: asistencia y complementos no coinciden con los recibos aprobados.")
    if any(getattr(detail,k,0)!=0 for k in ("vacation_pay","other_income_detail")):
        raise ValueError("Nómina mixta: hay complementos adicionales sin respaldo.")
    return allocations,signature
