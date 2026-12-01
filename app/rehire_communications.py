"""Internal entry drafts tied to an effective rehire, not external submission."""
import json
from sqlalchemy import or_, select

from .compliance_service import _branch_context, _patronal_for_branch, ensure_compliance_event
from .employment_period_service import periods_for_employee, period_on, period_salary_on
from .models import ComplianceEvent, Employee


def entry_preview(db, employee, period):
    """The current dossier provides proposed regime data, not historic proof."""
    branches, profiles = _branch_context(db, employee.company_id)
    salary = period_salary_on(db, period, period.admission_date)
    issues = []
    if not (employee.document_number or "").strip():
        issues.append("Falta documento del funcionario.")
    if not (employee.company.ruc or "").strip():
        issues.append("Falta RUC de la empresa.")
    if employee.branch_id is not None and employee.branch_id not in branches:
        issues.append("La sucursal no corresponde a la empresa.")
    if salary is None or salary <= 0:
        issues.append("Falta salario inicial fechado y positivo.")
    if period.seniority_from is None:
        issues.append("Falta antigüedad reconocida.")
    if not (period.position or "").strip() or not (employee.contract_type or "").strip() or not (employee.payment_frequency or "").strip():
        issues.append("Falta cargo o régimen contractual/remunerativo.")
    items = []
    for authority in ("REOP", "REI"):
        if authority == "REI" and not employee.ips_contributor:
            continue
        patronal = _patronal_for_branch(employee.company, authority, employee.branch_id, profiles)
        if not (patronal or "").strip():
            issues.append(f"Falta número patronal {authority}; no se generará el alta sin verificarlo.")
        key = f"employee:{employee.id}:period:{period.id}:entry:{authority.lower()}"
        payload = dict(employee_id=employee.id, employment_period_id=period.id,
            source="reingreso", admission_date=period.admission_date.isoformat(),
            seniority_from=period.seniority_from.isoformat() if period.seniority_from else None,
            initial_salary=salary, position=period.position, contract_type=employee.contract_type,
            payment_frequency=employee.payment_frequency, ips_contributor=bool(employee.ips_contributor),
            document_number=employee.document_number, employee_name=employee.full_name,
            company_id=employee.company_id, company_ruc=employee.company.ruc,
            branch_id=employee.branch_id, patronal=patronal, authority=authority,
            source_key=key, snapshot_version=1)
        items.append(dict(authority=authority, source_key=key, payload=payload))
    return dict(items=items, issues=issues)


def create_entry_drafts(db, *, employee_id, allowed_company_ids, period_id, today, actor):
    """Called only after actual activation; caller owns atomic transaction.

    Never generate an entry for a proposal or reuse a conflicting source key.
    A repeated request with identical evidence returns the existing drafts.
    """
    employee = db.scalar(select(Employee).where(Employee.id==employee_id,
        Employee.company_id.in_(allowed_company_ids)).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    periods = periods_for_employee(db, employee.id)
    period = period_on(periods, today)
    if (period is None or period.id != period_id or period.status != "Vigente"
            or employee.status != "Activo" or employee.company.status == "Archivada"
            or period.admission_date != employee.admission_date
            or period.employee_exit_id is not None or employee.termination_date is not None
            or sum(p.status=="Vigente" for p in periods)!=1):
        raise ValueError("Solo se generan borradores de entrada para el vínculo vigente sin egreso programado.")
    earlier = [p for p in periods if p.id != period.id]
    if not earlier or any(p.status!="Cerrado" or not p.termination_date or p.termination_date>=period.admission_date for p in earlier):
        raise ValueError("El reingreso no tiene vínculos anteriores cerrados y no superpuestos.")
    preview = entry_preview(db, employee, period)
    if preview["issues"]:
        raise ValueError(" ".join(preview["issues"]))
    rows = []
    # Prevalidate every existing communication before staging any new event.
    for item in preview["items"]:
        key, payload, authority = item["source_key"], item["payload"], item["authority"]
        existing = list(db.scalars(select(ComplianceEvent).where(
            ComplianceEvent.company_id==employee.company_id, ComplianceEvent.authority==authority,
            or_(ComplianceEvent.source_key==key, ComplianceEvent.payload_json.contains(f'"source_key": "{key}"')))))
        if len(existing)>1:
            raise ValueError("Hay comunicaciones duplicadas para el vínculo.")
        if existing:
            row=existing[0]
            try:
                saved=json.loads(row.payload_json)
            except (TypeError,ValueError):
                raise ValueError("La comunicación anterior no contiene evidencia legible.") from None
            if (not isinstance(saved,dict) or row.status=="Anulado" or row.employee_id!=employee.id
                    or row.branch_id!=employee.branch_id or row.event_type!="Entrada"
                    or row.event_date!=period.admission_date or row.source_key!=key
                    or any(saved.get(k)!=v for k,v in payload.items())):
                raise ValueError("Ya existe una comunicación con datos diferentes; requiere revisión, no se reemplaza.")
            rows.append((item,row))
        else:
            rows.append((item,None))
    result=[]
    for item,row in rows:
        if row is None:
            row=ensure_compliance_event(db,company_id=employee.company_id,employee_id=employee.id,
                branch_id=employee.branch_id,authority=item["authority"],event_type="Entrada",
                event_date=period.admission_date,due_date=None,payload=item["payload"],
                created_by=actor,source_key=item["source_key"])
        result.append(row)
    db.flush()
    return result
