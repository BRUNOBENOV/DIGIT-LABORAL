"""Advisory annual control. Historical movements are never treated as reconciled balances."""
from collections import defaultdict
from datetime import date

from sqlalchemy import select, func

from .labor_calculator import anniversary
from .labor_rules import completed_years, vacation_entitlement_days
from .models import EmployeeEvent, Vacation
from .legacy_vacation_import import EVENT_TYPE

INACTIVE = {"Anulada", "Rechazada", "Cancelada"}
ACTIVE_GO = {"Aprobada", "Completada"}


def annual_control(admission, as_of, records):
    """Period year means year in which the service anniversary is acquired.

    Recorded entitlements may be grants or repeated snapshots, so do not
    silently treat their sum as a legally verified entitlement.
    """
    groups = defaultdict(list)
    for record in records:
        if record.status not in INACTIVE:
            groups[record.period_year].append(record)
    periods = {}
    for year_no in range(1, completed_years(admission, as_of) + 1):
        acquired = anniversary(admission, year_no)
        periods[acquired.year] = (acquired, anniversary(admission, years=year_no, months=6),
                                  int(vacation_entitlement_days(admission, acquired).value))
    result = []
    for year in sorted(set(periods) | set(groups), reverse=True):
        acquired, deadline, legal_days = periods.get(year, (None, None, 0))
        rows = groups[year]
        from .vacation_integration import ledger_entitlement
        granted = ledger_entitlement(rows)
        used = sum(max(0, int(x.used_days or 0)) for x in rows if x.status == "Completada")
        scheduled = sum(max(0, int(x.entitled_days or 0)) for x in rows
                        if x.status == "Aprobada" and x.start_date and x.end_date)
        warnings = []
        if not acquired:
            warnings.append("Año sin aniversario adquirido; revisar asignación.")
        if len(rows) > 1:
            warnings.append("Múltiples movimientos: conciliar concesiones y fraccionamientos.")
        if granted > legal_days and acquired:
            warnings.append("Concesión superior al mínimo: verificar beneficio o duplicación.")
        if any(x.used_days and x.status != "Completada" for x in rows):
            warnings.append("Días usados en un movimiento no completado.")
        if used > legal_days and acquired:
            warnings.append("Uso superior a la referencia legal; revisar respaldo.")
        if any(x.status == "Completada" and (not x.paid_amount or not x.payment_date) for x in rows):
            warnings.append("Hay movimientos completados sin pago documentado.")
        dated = sorted((x.start_date, x.end_date) for x in rows if x.status in ACTIVE_GO and x.start_date and x.end_date)
        if any(b[0] <= a[1] for a,b in zip(dated, dated[1:])):
            warnings.append("Fechas de goce superpuestas; revisar duplicación.")
        if deadline and as_of > deadline and used < legal_days:
            warnings.append("Plazo de goce superado según referencia; verificar arts. 221–223.")
        result.append(dict(year=year, acquired=acquired, deadline=deadline, legal_days=legal_days,
                           granted=granted, used=used, scheduled=scheduled, records=len(rows),
                           recorded_balance=granted-used, warnings=warnings))
    return result


def employee_control(db, employee, today):
    as_of = min(today, employee.termination_date) if employee.termination_date else today
    from .employment_period_service import require_legacy_period_scope, periods_for_employee
    from .models import EmploymentVacationLink
    from .employment_period_review import vacation_candidates
    records = list(db.scalars(select(Vacation).where(Vacation.employee_id == employee.id)))
    links = periods_for_employee(db, employee.id)
    effective = [p for p in links if p.status in {"Vigente","Cerrado"}]
    try:
        if len(effective) <= 1:
            require_legacy_period_scope(db, employee, as_of, as_of)
        else:
            period = next((p for p in effective if p.admission_date==employee.admission_date
                and p.admission_date<=as_of and (p.termination_date is None or p.termination_date>=as_of)),None)
            if period is None or period.seniority_from!=period.admission_date:
                raise ValueError("La antigüedad o las fechas del vínculo requieren conciliación.")
            attribution = {v.vacation_id:v.employment_period_id for v in db.scalars(
                select(EmploymentVacationLink).where(EmploymentVacationLink.vacation_id.in_([v.id for v in records])))}
            selected = []
            for row in records:
                if row.status in INACTIVE:
                    continue
                linked = attribution.get(row.id)
                if linked is None or vacation_candidates(links,row)!=[linked]:
                    raise ValueError("Existen movimientos vacacionales sin atribución inequívoca.")
                if linked==period.id:
                    selected.append(row)
            records=selected
    except ValueError as exc:
        return dict(employee=employee, as_of=as_of, periods=[], historical_count=0,
                    period_error=str(exc))
    history_count = db.scalar(select(func.count(EmployeeEvent.id)).where(
        EmployeeEvent.employee_id == employee.id, EmployeeEvent.event_type == EVENT_TYPE)) or 0
    return dict(employee=employee, as_of=as_of, periods=annual_control(employee.admission_date, as_of, records),
                historical_count=history_count)


def duplicate_go(db, employee_id, start, end, status, exclude_id=None):
    """Only block exact duplicate dates; distinct allocations may overlap legitimately."""
    if status not in ACTIVE_GO or not start or not end:
        return False
    query = select(Vacation.id).where(Vacation.employee_id == employee_id,
            Vacation.start_date == start, Vacation.end_date == end, Vacation.status.in_(ACTIVE_GO))
    if exclude_id is not None:
        query = query.where(Vacation.id != exclude_id)
    return db.scalar(query.limit(1)) is not None


def current_vacation_link(db, employee, record):
    """Resolve the same new-movement scope for the HTML form and API."""
    from .employment_period_service import periods_for_employee
    from .employment_period_review import vacation_candidates
    periods=periods_for_employee(db,employee.id)
    if not periods or record.status in INACTIVE:
        return None
    active=[p for p in periods if p.status=="Vigente"]
    if (len(active)!=1 or employee.status!="Activo"
            or active[0].admission_date!=employee.admission_date
            or active[0].seniority_from!=active[0].admission_date
            or vacation_candidates(periods,record)!=[active[0].id]):
        raise ValueError("El nuevo movimiento requiere un único vínculo vigente y un aniversario inequívoco.")
    return active[0].id


def validate_vacation_api_change(db, item, proposed):
    """Never relocate an attributed movement or change a historical contract through CRUD."""
    from .employment_period_service import periods_for_employee
    from .employment_period_review import vacation_candidates
    from .models import EmploymentVacationLink, ComplianceEvent
    periods=periods_for_employee(db,item.employee_id)
    link=db.scalar(select(EmploymentVacationLink).where(EmploymentVacationLink.vacation_id==item.id))
    if not periods and not link:
        return
    active=[p for p in periods if p.status=="Vigente"]
    if (not link or len(active)!=1 or item.employee.status!="Activo"
            or active[0].id!=link.employment_period_id
            or active[0].admission_date!=item.employee.admission_date
            or active[0].seniority_from!=active[0].admission_date
            or vacation_candidates(periods,item)!=[link.employment_period_id]
            or vacation_candidates(periods,proposed)!=[link.employment_period_id]):
        raise ValueError("El movimiento pertenece a un vínculo histórico o no conciliado. Revisalo desde el expediente; no se modifica por API.")
    sent=db.scalar(select(ComplianceEvent.id).where(
        ComplianceEvent.company_id==item.employee.company_id,
        ComplianceEvent.employee_id==item.employee_id,
        ComplianceEvent.authority=="REOP",
        ComplianceEvent.source_key==f"vacation:{item.id}:reop",
        ComplianceEvent.status!="Borrador").limit(1))
    if sent is not None:
        raise ValueError("La comunicación ya no está en borrador. Requiere revisión o rectificación documentada.")
