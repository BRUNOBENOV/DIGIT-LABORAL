"""Explicit, reversible-in-source vacation integration; never asserts payment."""
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .legacy_vacation_import import EVENT_TYPE, event_legacy_data
from .models import Employee, EmployeeEvent, Vacation
from .unified_labor_history import vacation_period_dates

MARK = "[vacation-source:"
INACTIVE = {"Anulada", "Rechazada", "Cancelada"}


def parse_date(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def is_integrated(row):
    return bool(re.match(r"^\[vacation-source:\d+\]", getattr(row, "notes", "") or ""))


def ledger_entitlement(rows):
    """Imported goce consumes entitlement; it is not another annual grant.
    Preserve existing explicit grants. With only integrated goce, the known
    grant is at least those days; further available days require verification.
    """
    ordinary = sum(max(0, int(r.entitled_days or 0)) for r in rows if not is_integrated(r))
    integrated = sum(max(0, int(r.used_days or 0)) for r in rows if is_integrated(r))
    return max(ordinary, integrated) if integrated else ordinary


def source_row(event, today):
    data = event_legacy_data(event) or {}
    worker = event.employee
    start, end = parse_date(data.get("vacation_start")), parse_date(data.get("vacation_end"))
    before, after = parse_date(data.get("period_from")), parse_date(data.get("period_to"))
    days = data.get("days")
    row = dict(event_id=event.id, employee_id=worker.id, name=worker.full_name,
               start=start, end=end, year=after.year if after else None, days=days,
               source_hash=data.get("source_hash"), amount=data.get("vacation_amount"))
    if not all((start,end,before,after)) or type(days) is not int or not 1 <= days <= 365:
        return dict(row,status="review",reason="Fechas o días incompletos.")
    if not worker.admission_date or (before,after) != vacation_period_dates(worker,after.year):
        return dict(row,status="review",reason="Período no coincide con el aniversario del vínculo.")
    if (start < after or start > end or end > today or event.effective_date != start
            or days > (end-start).days+1 or
            (worker.termination_date and end > worker.termination_date)):
        return dict(row,status="review",reason="Goce incompatible con las fechas del vínculo o aún no concluido.")
    if not isinstance(row["source_hash"],str) or not re.fullmatch(r"[a-fA-F0-9]{64}",row["source_hash"]):
        return dict(row,status="review",reason="Falta huella del respaldo.")
    return dict(row,status="ready",reason="Fechas y período compatibles; confirmar goce real.")


def preview(db, company_id, today):
    employee_ids = select(Employee.id).where(Employee.company_id==company_id)
    events = list(db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id.in_(employee_ids),
        EmployeeEvent.event_type==EVENT_TYPE).options(selectinload(EmployeeEvent.employee)).order_by(EmployeeEvent.id)))
    records = list(db.scalars(select(Vacation).where(Vacation.employee_id.in_(employee_ids))))
    by_employee=defaultdict(list)
    for rec in records:
        by_employee[rec.employee_id].append(rec)
    rows=[source_row(e,today) for e in events]
    by_source=defaultdict(list)
    for row in rows:
        if row["start"] and row["end"]:
            by_source[row["employee_id"]].append(row)
    for row in rows:
        if row["status"]!="ready":
            continue
        existing=by_employee[row["employee_id"]]
        marker=f"{MARK}{row['event_id']}]"
        if any((r.notes or "").startswith(marker) for r in existing):
            row.update(status="existing",reason="Ya fue integrado; no se vuelve a cargar.")
            continue
        overlapping=[r for r in existing if r.status not in INACTIVE and r.start_date and r.end_date
                     and r.start_date<=row["end"] and r.end_date>=row["start"]]
        if overlapping:
            if len(overlapping)==1 and overlapping[0].status=="Completada" and (
                overlapping[0].period_year,overlapping[0].start_date,overlapping[0].end_date,overlapping[0].used_days
            )==(row["year"],row["start"],row["end"],row["days"]):
                row.update(status="existing",reason="Ya existe un movimiento completado equivalente.")
            else:
                row.update(status="review",reason="Superposición con otro movimiento registrado.")
            continue
        if any(other["event_id"]!=row["event_id"] and other["start"]<=row["end"]
               and other["end"]>=row["start"] for other in by_source[row["employee_id"]]):
            row.update(status="review",reason="Dos respaldos se superponen; revisar individualmente.")
    # A stale preview may not be applied if a row or its original data changed.
    payload=json.dumps(rows,default=str,sort_keys=True,ensure_ascii=False)
    return dict(rows=rows,counts=Counter(r["status"] for r in rows),
                fingerprint=hashlib.sha256(payload.encode()).hexdigest())


def apply_ready(db, report):
    for row in report["rows"]:
        if row["status"]!="ready":
            continue
        db.add(Vacation(employee_id=row["employee_id"],period_year=row["year"],
            entitled_days=row["days"],used_days=row["days"],start_date=row["start"],end_date=row["end"],
            status="Completada",notes=f"{MARK}{row['event_id']}] Goce confirmado mediante integración; respaldo original conservado.",
            paid_amount=None,payment_date=None))
    return report["counts"]["ready"]
