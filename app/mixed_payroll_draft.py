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


MIXED_PREFIX = "Nómina mixta verificada · SHA256: "


def mixed_line_values(inventory, employee):
    """Convert compatible, verified receipt snapshots to an internal accounting line.

    The dates of the segments stay in the documentary allocation, not a
    synthetic continuous attendance range. Never round or recalculate a receipt.
    """
    draft=prepare_mixed_payroll(inventory)
    if not draft or not draft["ready"]:
        raise ValueError("No se puede consolidar la nómina mixta: "+("; ".join(draft["errors"]) if draft else "faltan vínculos efectivos."))
    rows,totals=draft["rows"],draft["totals"]
    if any(row["ips_contributor"]!=bool(employee.ips_contributor) for row in rows):
        raise ValueError("La condición IPS guardada difiere de la ficha; requiere revisión de los vínculos.")
    values={k:totals[k] for k in MONEY}
    values.update(employee_id=employee.id,ips_rate=totals["ips_rate"],
        ips_basis_note=MIXED_PREFIX+draft["fingerprint"],
        other_discount_note="Ver respaldo de descuentos en recibos individuales." if totals["other_discount"] else "")
    detail={k:totals[k] for k in SUPPLEMENTS+("days_worked","hours_worked","payment_method")}
    detail.update(period_start=None,period_end=None,vacation_pay=0,other_income_detail=0)
    if detail["days_worked"]>31 or detail["hours_worked"]>744:
        raise ValueError("La asistencia consolidada supera el período mensual.")
    allocations=[dict(employment_period_id=row["employment_period_id"],start=row["start"].isoformat(),
                      end=row["end"].isoformat(),receipt_id=row["receipt_id"],
                      receipt_fingerprint=row["source_fingerprint"],**row["amounts"]) for row in rows]
    return values,detail,allocations


def is_mixed_line(line):
    return str(getattr(line,"ips_basis_note","") or "").startswith(MIXED_PREFIX)


def verify_mixed_line(db, payroll, line, detail, periods):
    """Revalidate sources at closure, refusing changed amounts or attendance."""
    from .mixed_payroll_sources import employee_mixed_receipt_inventory
    from .salary_data import official_salary_period_submitted
    if not is_mixed_line(line) or detail is None:
        raise ValueError("La línea mixta no tiene respaldo de recibos verificados.")
    if official_salary_period_submitted(db,payroll.company_id,payroll.period):
        raise ValueError("El período ya fue presentado; requiere conciliación oficial independiente.")
    year,month=map(int,payroll.period.split("-"))
    inventory=employee_mixed_receipt_inventory(db,line.employee,periods,year,month)
    values,expected_detail,allocations=mixed_line_values(inventory,line.employee)
    if any(getattr(line,k,None)!=v for k,v in values.items()):
        raise ValueError("Los recibos o conceptos de la nómina mixta cambiaron; no se puede cerrar.")
    if any(getattr(detail,k,None)!=v for k,v in expected_detail.items()):
        raise ValueError("La asistencia o los complementos de la nómina mixta cambiaron.")
    return allocations
