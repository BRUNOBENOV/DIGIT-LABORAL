"""Read-only inventory of salary receipts for mixed employment months.

A receipt is evidence for its own effective link, never for another contract.
This report does not establish payment, create payroll lines or authorize export.
"""
from types import SimpleNamespace
from datetime import date
from calendar import monthrange

from .employment_period_service import payroll_period_intersections
from .salary_data import salary_query, object_json, PENDING, APPROVED, calculation_fingerprint
from .partial_month_salary import approved_partial_payroll_values
from .approved_salary_import import _saved_no_ips

MONEY = ("gross", "ips_employee", "total_discounts", "net")


def mixed_receipt_inventory(employee, periods, year, month, records):
    first = date(year, month, 1)
    last = first.replace(day=monthrange(year, month)[1])
    reference = first.strftime("%Y-%m")
    try:
        intervals = payroll_period_intersections(periods, first, last)
    except ValueError as exc:
        return dict(rows=[], errors=[str(exc)], complete=False, totals=None)
    if len(intervals) < 2:
        return None
    links = {p.id:p for p in periods}
    expected = {str(row["employment_period_id"]) for row in intervals}
    decisions, drafts, errors = {}, {}, []
    # salary_query supplies descending creation time and ID. Do not allow a
    # newer draft to replace a decision; a newer annulment blocks that link.
    for item in records:
        if (item.employee_id != employee.id or item.company_id != employee.company_id
                or item.reference_period != reference):
            continue
        inputs, result = object_json(item.input_json), object_json(item.result_json)
        raw = inputs.get("employment_period_id")
        key = str(raw) if type(raw) in (str,int) else ""
        if key not in expected or result.get("employment_period_id") != links[int(key)].id:
            if item.status not in PENDING and item.status in APPROVED:
                errors.append(f"Recibo aprobado #{item.id} sin atribución inequívoca al vínculo; requiere revisión.")
            continue
        if item.status in PENDING:
            drafts.setdefault(key,item)
        else:
            decisions.setdefault(key,item)
    rows = []
    for interval in intervals:
        pid=interval["employment_period_id"]
        key=str(pid)
        row=dict(**interval,status="Sin recibo",receipt_id=None,amounts=None,issue="")
        item=decisions.get(key) or drafts.get(key)
        if item:
            row["receipt_id"]=item.id
            if item.status not in APPROVED:
                row.update(status=item.status,issue="Falta un recibo aprobado vigente para este vínculo.")
            else:
                try:
                    inputs=object_json(item.input_json)
                    flag=inputs.get("apply_ips")
                    if not (type(flag) is bool or isinstance(flag,str) and flag.strip().lower() in
                            {"","on","true","1","yes","si","sí","off","false","0","no"}):
                        raise ValueError("Falta condición IPS explícita en el recibo guardado.")
                    # Use only the recorded IPS condition for historical
                    # document checks; never inherit the current dossier.
                    identity=SimpleNamespace(id=employee.id,company_id=employee.company_id,
                        ips_contributor=not _saved_no_ips(inputs))
                    values,detail=approved_partial_payroll_values(links[pid],identity,first,last,item)
                    row.update(status="Verificado",amounts={f:values[f] for f in MONEY},
                               concepts=values, attendance=detail, ips_contributor=identity.ips_contributor,
                               source_fingerprint=calculation_fingerprint(item))
                except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
                    row.update(status="Revisión necesaria",issue=str(exc))
        else:
            row["issue"]="No hay un recibo salarial identificado para este tramo."
        rows.append(row)
    complete=not errors and all(row["status"]=="Verificado" for row in rows)
    totals={f:sum(row["amounts"][f] for row in rows) for f in MONEY} if complete else None
    return dict(rows=rows,errors=errors,complete=complete,totals=totals)


def employee_mixed_receipt_inventory(db, employee, periods, year, month):
    first=date(year,month,1)
    last=first.replace(day=monthrange(year,month)[1])
    try:
        if len(payroll_period_intersections(periods,first,last))<2:
            return None
    except ValueError as exc:
        return dict(rows=[],errors=[str(exc)],complete=False,totals=None)
    records=db.scalars(salary_query(employee.company_id,first.strftime("%Y-%m"),employee.id))
    return mixed_receipt_inventory(employee,periods,year,month,records)


def matching_allocation_proposal(inventory, allocation):
    """Only prefill a documentary allocation if every source and total matches.

    The user must still review, document and confirm through the existing
    server-side allocation workflow. Never save or infer payment here.
    """
    if not inventory or not inventory["complete"] or not allocation or not allocation["can_confirm"]:
        return {}
    from .payroll_period_reconciliation import FIELDS, validate_saved_allocation
    if any(inventory["totals"].get(f) != allocation["snapshot"].get(f) for f in FIELDS):
        return {}
    rows = [dict(employment_period_id=row["employment_period_id"],
                 start=row["start"].isoformat(), end=row["end"].isoformat(),
                 **row["amounts"]) for row in inventory["rows"]]
    try:
        validate_saved_allocation(allocation["snapshot"], rows, allocation["intervals"])
    except (ValueError, TypeError, KeyError):
        return {}
    return {row["employment_period_id"]: row for row in rows}


def verify_allocation_proposal(inventory, allocation, allocations, fingerprint):
    """Revalidate the receipt-backed proposal before saving a closed allocation.

    A manual distribution is a separate documented workflow. A receipt-backed
    confirmation must match the exact latest snapshots, dates and amounts.
    """
    from .mixed_payroll_draft import prepare_mixed_payroll
    proposal = matching_allocation_proposal(inventory, allocation)
    draft = prepare_mixed_payroll(inventory)
    if not proposal or not draft or not fingerprint or draft["fingerprint"] != fingerprint:
        raise ValueError("Los recibos o la propuesta cambiaron; volvé a consultar la conciliación.")
    fields = ("gross", "ips_employee", "total_discounts", "net")
    if len(allocations) != len(proposal):
        raise ValueError("La distribución no coincide con la propuesta de recibos.")
    seen = set()
    for row in allocations:
        pid = row.get("employment_period_id")
        expected = proposal.get(pid)
        if (expected is None or pid in seen
                or any(row.get(field) != expected[field] for field in fields)):
            raise ValueError("La distribución no coincide con la propuesta de recibos.")
        seen.add(pid)
    return draft["fingerprint"]
