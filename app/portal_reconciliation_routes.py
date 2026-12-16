"""Read-only reconciliation of an opened IPS planilla against saved Digit salaries."""
from __future__ import annotations

import json
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from . import main as core
from .models import CalculationRecord, Company, Employee, Payroll, PayrollLine, SalaryImportDetail, User
from .portal_reconciliation import SnapshotError, digits, validate_snapshot, rei_patronal_key as _rei_patronal_key
from .reop_assistant import REOP_ASSISTANT_ID
from .salary_data import APPROVED, calculation_fingerprint, object_json, salary_query, select_salary_versions

router = APIRouter()
PATH = "/app/compliance/portal-reconciliation"
Operator = Annotated[User, Depends(core.require_roles("administrador", "contador"))]
Database = Annotated[Session, Depends(core.get_db)]


def _company(db: Session, user: User, company_id: int) -> Company:
    return core.company_allowed(db, user, company_id)


def _normalized_expr():
    return func.replace(
        func.replace(func.replace(func.replace(Employee.document_number, ".", ""), "-", ""), " ", ""), "/", ""
    )


@router.get(PATH, response_class=HTMLResponse)
def portal_reconciliation_page(
    request: Request, user: Operator, db: Database,
    company_id: int | None = None, period: str = "",
):
    ids = core.company_ids_for_user(db, user)
    options = list(db.scalars(
        select(Company).where(
            Company.id.in_(ids), Company.status != "Archivada"
        ).order_by(Company.legal_name)
    )) if ids else []
    company = _company(db, user, company_id) if company_id is not None else None
    from .portal_reconciliation import PERIOD
    if period and not PERIOD.fullmatch(period):
        raise HTTPException(422, "El período debe tener el formato AAAA-MM.")
    return core.render(
        request, "portal_reconciliation.html", db, user,
        companies=options, selected_company=company, period=period,
        assistant_id=REOP_ASSISTANT_ID,
    )


@router.post(PATH + "/preview")
async def portal_reconciliation_preview(
    request: Request, user: Operator, db: Database,
):
    try:
        payload = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "No se pudo leer la planilla.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(422, "Se esperaba una planilla estructurada.")
    try:
        company_id = int(payload.get("company_id"))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "Seleccioná una empresa.") from exc
    company = _company(db, user, company_id)
    period = str(payload.get("period") or "")
    try:
        items = validate_snapshot(payload.get("snapshot"), company.ips_employer_number, period)
    except SnapshotError as exc:
        raise HTTPException(422, str(exc)) from exc

    docs = {row["document"] for row in items}
    scoped = list(db.scalars(select(Employee).where(
        Employee.company_id.in_(core.company_ids_for_user(db, user)),
        _normalized_expr().in_(docs),
    ).options(selectinload(Employee.company)).order_by(Employee.id)))
    related: dict[str, list[Employee]] = {}
    for employee in scoped:
        related.setdefault(digits(employee.document_number), []).append(employee)
    selected_ids = [employee.id for employee in scoped if employee.company_id == company.id]

    latest = select_salary_versions(db.scalars(
        salary_query(company.id, period).where(CalculationRecord.employee_id.in_(selected_ids))
    ).all())
    payroll = db.scalar(select(Payroll).where(Payroll.company_id == company.id, Payroll.period == period))
    payroll_lines = {x.employee_id: x for x in db.scalars(
        select(PayrollLine).where(
            PayrollLine.payroll_id == payroll.id, PayrollLine.employee_id.in_(selected_ids)
        )
    )} if payroll and selected_ids else {}
    approved_ids = [item.id for eid, item in latest.items() if eid in selected_ids and item.status in APPROVED]
    annexes = {x.calculation_record_id: x for x in db.scalars(
        select(SalaryImportDetail).where(SalaryImportDetail.calculation_record_id.in_(approved_ids))
    )} if approved_ids else {}

    output, counts = [], {"same_company": 0, "prior_company": 0, "not_found": 0, "approved": 0, "pending": 0}
    for row in items:
        matches = related.get(row["document"], [])
        current_matches = [x for x in matches if x.company_id == company.id]
        ambiguous = len(current_matches) > 1
        current = current_matches[0] if len(current_matches) == 1 else None
        elsewhere = [x for x in matches if x.company_id != company.id]
        record = latest.get(current.id) if current else None
        stored = object_json(record.result_json) if record else {}
        inputs = object_json(record.input_json) if record else {}
        candidate_annex = annexes.get(record.id) if record else None
        annex = candidate_annex if candidate_annex and record and candidate_annex.source_sha256 == calculation_fingerprint(record) else None
        payroll_line = payroll_lines.get(current.id) if current else None
        # A calculation's .amount is the net amount; never mislabel it as gross.
        gross = stored.get("gross")
        if not isinstance(gross, int) or isinstance(gross, bool) or gross < 0:
            gross = int(payroll_line.gross) if payroll_line else None
        status = record.status if record else (payroll.status if payroll_line and payroll else "Sin liquidación")
        if current or ambiguous: counts["same_company"] += 1
        elif elsewhere: counts["prior_company"] += 1
        else: counts["not_found"] += 1
        if record and record.status in APPROVED: counts["approved"] += 1
        else: counts["pending"] += 1

        attended_days = annex.days_worked if annex else inputs.get("days_worked")
        attended_hours = str(annex.hours_worked) if annex else inputs.get("hours_worked")
        payment = annex.payment_method if annex else inputs.get("payment_method")
        payment_date = annex.payment_date.isoformat() if annex and annex.payment_date else inputs.get("payment_date")
        if ambiguous:
            status = "Cédula duplicada · revisar legajos"
            action = {"label": "Revisar legajos", "url": f"/app/employees?company_id={company.id}&q={row['document']}"}
        elif current:
            action = {"label": "Abrir legajo en " + company.legal_name, "url": f"/app/employees/{current.id}"}
        elif len(elsewhere) > 1:
            action = {"label": "Revisar vínculos anteriores", "url": f"/app/employees?q={row['document']}"}
        elif elsewhere:
            action = {
                "label": "Crear vínculo en " + company.legal_name,
                "url": f"/app/employees/{elsewhere[0].id}/change-company?destination_company_id={company.id}#newEmployer",
            }
        else:
            action = {"label": "Crear funcionario en " + company.legal_name,
                      "url": f"/app/employees?company_id={company.id}"}
        output.append({
            **row, "company_id": company.id, "employee_id": current.id if current else None,
            "identity_ambiguous": ambiguous,
            "matching_employee_ids": [x.id for x in current_matches],
            "multiple_prior_employers": len(elsewhere) > 1 and not current and not ambiguous,
            "other_employers": [{"name": x.company.legal_name, "employee_id": x.id} for x in elsewhere],
            "saved_gross": gross, "salary_status": status,
            "salary_source": "Liquidación guardada Digit" if record else ("Nómina guardada Digit" if payroll_line else "Sin datos"),
            "days_actual": attended_days, "hours_actual": attended_hours,
            "payment_method": payment, "payment_date": payment_date,
            "attendance_source": "Anexo de cálculo aprobado" if annex else ("Cálculo guardado Digit" if record else "Sin soporte"),
            "action": action,
            "missing": [name for name, value in [
                ("Jornadas efectivas", attended_days), ("Horas trabajadas", attended_hours),
                ("Forma de pago", payment), ("Fecha de pago", payment_date),
            ] if value in (None, "")],
        })
    return {
        "company": company.legal_name, "period": period, "count": len(output),
        "patronal_verified_in_digit": True, "counts": counts, "rows": output,
        "notice": "Vista de conciliación en lectura. Los importes IPS son declarados; no prueban pago ni equivalen necesariamente al bruto de Digit. No se guardó ni aprobó ningún salario.",
    }


# Upload REI PDF and prepare ordinary salary drafts using the existing motor.
from hashlib import sha256
from fastapi import File, Form, UploadFile
from .rei_pdf_salary import parse_rei_pdf, MAX_BYTES

REI_PDF_PATH = "/app/compliance/portal-reconciliation/importar-pdf"

@router.get(REI_PDF_PATH, response_class=HTMLResponse)
def rei_pdf_page(request: Request, user: Operator, db: Database):
    from .salary_ips import regime_options
    return core.render(request, "rei_pdf_salary.html", db, user, ips_options=regime_options())

def _rei_ruc_matches(registered, declared):
    """Accept base RUC, formatted RUC, or a validated compact check digit."""
    def parts(value):
        value = re.sub(r"[.\s]", "", str(value or ""))
        match = re.fullmatch(r"(\d+)(?:-(\d))?", value)
        return match.groups() if match else ("", None)
    def valid_compact(full, base):
        if len(full) != len(base) + 1 or not full.startswith(base):
            return False
        remainder = sum(int(digit) * (2 + i % 10)
                        for i, digit in enumerate(reversed(base))) % 11
        return full[-1] == str(11 - remainder if remainder > 1 else 0)
    left, ldv = parts(registered)
    right, rdv = parts(declared)
    if not left or not right:
        return False
    if left == right:
        return ldv is None or rdv is None or ldv == rdv
    if ldv is None and valid_compact(left, right):
        return rdv is None or left[-1] == rdv
    if rdv is None and valid_compact(right, left):
        return ldv is None or right[-1] == ldv
    return False


def _rei_company_match(db, user, plan):
    from .models import Branch, BranchComplianceProfile
    companies = list(db.scalars(select(Company).where(
        Company.id.in_(core.company_ids_for_user(db,user)), Company.status != "Archivada")))
    profiles = db.execute(select(Branch.company_id, Branch.id, BranchComplianceProfile.ips_employer_number)
        .join(BranchComplianceProfile, BranchComplianceProfile.branch_id == Branch.id)
        .where(Branch.company_id.in_([c.id for c in companies]), Branch.active.is_(True))).all()
    branch_numbers = {(company_id, branch_id): number for company_id, branch_id, number in profiles if number}
    target = _rei_patronal_key(plan["patronal"])
    ruc_matches = [c for c in companies if _rei_ruc_matches(c.ruc, plan["ruc"])]
    matches = [c for c in ruc_matches if target and (
        _rei_patronal_key(c.ips_employer_number) == target or any(
            cid == c.id and _rei_patronal_key(number) == target
            for (cid, _), number in branch_numbers.items()))]
    if len(matches) == 1:
        return matches[0], branch_numbers
    identity = f'RUC {plan["ruc"]} · Patronal IPS {plan["patronal"]}'
    if len(matches) > 1:
        raise HTTPException(422, f"{identity}. Coincide con más de una empresa autorizada. Revisá los registros duplicados en Mantenimientos → Empresas.")
    if ruc_matches:
        details = []
        for company in ruc_matches[:5]:
            numbers = [company.ips_employer_number] + [n for (cid,_),n in branch_numbers.items() if cid == company.id]
            registered = ", ".join(dict.fromkeys(str(n) for n in numbers if n)) or "sin patronal IPS registrada"
            details.append(f"{company.legal_name}: {registered}")
        raise HTTPException(422, f"{identity}. El RUC coincide, pero la patronal no está registrada para esa empresa. En DIGIT: {'; '.join(details)}. Verificá la patronal IPS de la casa matriz o sucursal en Mantenimientos → Empresas; no uses la patronal MTESS.")
    raise HTTPException(422, f"{identity}. La patronal y el RUC no identifican una empresa autorizada: no se encontró ese RUC en tu estudio. Revisá Mantenimientos → Empresas.")


def _rei_existing_comparison(record, plan, row):
    """Compare only declared values backed by a prior REI PDF, not net salary."""
    evidence = object_json(record.result_json).get("rei_pdf_evidence")
    comparison = {"record_id": record.id, "status": record.status, "differences": [],
                  "state": "unverified", "prior_plan": None}
    if not isinstance(evidence, dict):
        return comparison
    if (evidence.get("period") != plan["period"]
            or _rei_patronal_key(evidence.get("patronal")) != _rei_patronal_key(plan["patronal"])
            or not re.fullmatch(r"[0-9a-f]{64}", str(evidence.get("sha256", "")))
            or not evidence.get("plan_id")
            or evidence.get("document", row["document"]) != row["document"]):
        return comparison
    fields = (("days_ips", "days_ips", "Días IPS"),
              ("real", "salary_real_ips", "Salario real"),
              ("imponible", "salary_paid_ips", "Imponible IPS"),
              ("movement", "movement", "Movimiento"))
    differences = []
    for previous, incoming, label in fields:
        old, new = evidence.get(previous), row[incoming]
        if previous == "movement":
            if old not in {"NORMAL", "REPOSO"}:
                return comparison
        elif type(old) is not int or old < 0:
            return comparison
        if old != new:
            differences.append({"field":label, "before":old, "after":new})
    comparison["differences"] = differences
    comparison["prior_plan"] = str(evidence["plan_id"])
    comparison["state"] = "changed" if comparison["differences"] else "same"
    return comparison


def _rei_replaceable_draft(db, record):
    from .models import (IntegrationBatch, ExternalSalaryRectification,
                         FinalSettlement, HistoricalMovReconciliation)
    from .calculator_routes import SOURCE
    if (record.status != "Borrador" or record.source != SOURCE
            or record.calculation_type != "suite_salary" or record.notes):
        return False
    inputs = object_json(record.input_json)
    saved = object_json(record.result_json)
    if (inputs.get("rectifies_record_id") or inputs.get("attendance_source_id")
            or inputs.get("attendance_override") == "on" or inputs.get("payment_date")
            or saved.get("external_rectification_provenance")
            or saved.get("vacation_payment_provenance") or saved.get("advance_provenance")):
        return False
    return not any(db.scalar(select(model.id).where(
        model.calculation_record_id == record.id).limit(1)) is not None
        for model in (IntegrationBatch, ExternalSalaryRectification, FinalSettlement,
                      HistoricalMovReconciliation, SalaryImportDetail))


def _rei_pdf_proposals(db, user, plan, lock=False, *, reviews=None):
    from .salary_ips import REGIMES, verify_regime
    from .salary_reconciliation import verified_daily, month31_match, validate_exception
    from .calculator_routes import context, calculate_scoped, private_context
    from .salary_month_defaults import salary_month_defaults
    from .salary_novelties import salary_novelties
    from .salary_data import SALARY_TYPES, official_salary_period_submitted
    from .labor_calculator import CalculationError
    from .payroll_calendar import monthly_salary_type, monthly_profile_candidate, unknown_profile_value
    from .labor_calculator import amount
    from decimal import Decimal
    from datetime import date
    from calendar import monthrange
    from .vacation_attendance import reposo_dates
    from .models import EmployeeComplianceProfile
    company, branch_numbers = _rei_company_match(db, user, plan)
    period = plan["period"]
    if period >= core.current_paraguay_date().strftime("%Y-%m"):
        raise HTTPException(422, "La carga automática está habilitada para meses finalizados.")
    docs = [r["document"] for r in plan["rows"]]
    query = select(Employee).where(Employee.company_id == company.id,_normalized_expr().in_(docs)).order_by(Employee.id)
    workers = list(db.scalars(query.with_for_update() if lock else query))
    by_doc = {}
    for worker in workers:
        by_doc.setdefault(digits(worker.document_number), []).append(worker)
    ids = [w.id for w in workers]
    existing = {}
    existing_query = select(CalculationRecord).where(
        CalculationRecord.company_id==company.id, CalculationRecord.reference_period==period,
        CalculationRecord.calculation_type.in_(SALARY_TYPES), CalculationRecord.status.notin_(("Anulado","Rectificado")),
        CalculationRecord.employee_id.in_(ids)).order_by(CalculationRecord.id)
    for record in db.scalars(existing_query.with_for_update() if lock else existing_query):
        existing.setdefault(record.employee_id, []).append(record)
    payroll_ids = set(db.scalars(select(PayrollLine.employee_id).join(Payroll).where(
        Payroll.company_id==company.id,Payroll.period==period,PayrollLine.employee_id.in_(ids))))
    submitted = official_salary_period_submitted(db,company.id,period)
    out = []
    for row in plan["rows"]:
        item = dict(row, issues=[], data=None, result=None, employee_id=None,
                    expected_days=None, expected_hours=None, observed_days=None, observed_hours=None,
                    reposo_days=0, preview_net=None, preview_ips=None, preview_employer_ips=None, schedule_reference=False, review_notes=[], legajo_action=None, legajo_fields={})
        out.append(item)
        matches = by_doc.get(row["document"],[])
        if len(matches)!=1:
            item["issues"].append("Cédula duplicada; revisar legajos." if matches else "Funcionario sin legajo en esta empresa.")
            if not matches:
                item["legajo_action"]="create"
                item["legajo_fields"]={"full_name":row["name"],"position":"","admission_date":"",
                    "base_salary":row["salary_real_ips"] if row["days_ips"]==30 and row["movement"]=="NORMAL" else "",
                    "contract_type":"","payment_frequency":"","shift":"","daily_hours":"","weekly_hours":""}
            continue
        worker=matches[0]
        item["employee_id"]=worker.id
        effective_patronal = branch_numbers.get((company.id, worker.branch_id), company.ips_employer_number)
        if _rei_patronal_key(effective_patronal) != _rei_patronal_key(plan["patronal"]):
            item["issues"].append("El legajo pertenece a otra patronal IPS o no tiene patronal registrada. Revisá su sucursal antes de guardar.")
            continue
        replace_origin = None
        if worker.id in existing or worker.id in payroll_ids or submitted:
            records = existing.get(worker.id, [])
            if len(records) == 1:
                comparison = _rei_existing_comparison(records[0], plan, row)
                comparison["official_review"] = bool(submitted or worker.id in payroll_ids)
                item["existing_comparison"] = comparison
                if comparison["state"] == "same":
                    item["issues"].append("Sin cambios en los datos declarados al IPS. Ya existe una liquidación; no se duplica.")
                elif comparison["state"] == "changed" and not comparison["official_review"] and _rei_replaceable_draft(db, records[0]):
                    replace_origin = records[0]
                    comparison["draft_replacement_candidate"] = True
                    comparison["origin_fingerprint"] = calculation_fingerprint(replace_origin)
                elif comparison["state"] == "changed":
                    item["issues"].append("La planilla cambia datos declarados al IPS. " +
                        ("Requiere conciliación de nómina o rectificación oficial." if comparison["official_review"]
                         else "Revisá las diferencias y rectificá la liquidación existente."))
                else:
                    item["issues"].append("Ya existe una liquidación sin evidencia REI comparable; verificá su origen.")
            elif len(records) > 1:
                item["issues"].append("Hay múltiples liquidaciones vigentes; conciliá los vínculos o versiones antes de rectificar.")
            else:
                item["issues"].append("Ya existe nómina o presentación oficial; no se reemplaza.")
            if replace_origin is None:
                continue
        try:
            profile=db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==worker.id))
            missing={}
            if unknown_profile_value(worker.payment_frequency):
                missing["payment_frequency"]=""
            if not profile or unknown_profile_value(profile.salary_type):
                if "payment_frequency" not in missing:
                    missing["salary_type"]=""
            if not profile or unknown_profile_value(profile.shift):
                missing["shift"]=""
            if not profile or not profile.daily_hours:
                missing["daily_hours"]=""
            if not profile or not profile.weekly_hours:
                missing["weekly_hours"]=""
            if missing:
                item["legajo_action"]="complete"
                item["legajo_fields"]=missing
                item["legajo_context"]={"payment_frequency":worker.payment_frequency,
                    "salary_type":getattr(profile,"salary_type",None),
                    "shift":getattr(profile,"shift",None),"daily_hours":getattr(profile,"daily_hours",None),
                    "weekly_hours":getattr(profile,"weekly_hours",None)}
            first = date.fromisoformat(period+"-01")
            last = first.replace(day=monthrange(first.year,first.month)[1])
            item["reposo_days"] = len(reposo_dates(db,worker.id,first,last))
            monthly_candidate = monthly_profile_candidate(worker,profile)
            monthly_verified = monthly_salary_type(worker.payment_frequency) or monthly_salary_type(getattr(profile,"salary_type",None))
            review = (reviews or {}).get(row["document"], {})
            code = review.get("regime", "general")
            reference = review.get("reference", "").strip()
            daily = verified_daily(worker, profile)
            item.update(daily=daily, regime=code)
            if code not in REGIMES:
                raise ValueError("Régimen IPS no admitido para importación automática.")
            label, personal, employer = REGIMES[code]
            verify_regime(code, Decimal(personal), Decimal(employer), reference)
            item["regime_label"] = label
            if worker.ips_contributor:
                item["preview_ips"] = amount(Decimal(row["salary_paid_ips"]) * Decimal(personal) / 100)
                item["preview_employer_ips"] = amount(Decimal(row["salary_paid_ips"]) * Decimal(employer) / 100)
                if row["salary_real_ips"] == row["salary_paid_ips"]:
                    item["preview_net"] = row["salary_real_ips"]-item["preview_ips"]
            defaults=salary_month_defaults(db,worker,period)
            nov=salary_novelties(db,company.id,worker.id,period,"daily" if daily else "monthly")
            item["observed_days"]=nov["observed_worked_days"] if nov["can_apply_attendance"] else None
            item["observed_hours"]=nov["observed_ordinary_hours"] if nov["can_apply_attendance"] else None
            item["expected_days"]=defaults["expected_days"]
            item["expected_hours"]=defaults["expected_hours"]
            item["schedule_reference"]=bool(not profile or unknown_profile_value(worker.payment_frequency)
                or unknown_profile_value(getattr(profile,"salary_type",None))
                or unknown_profile_value(getattr(profile,"shift",None))
                or not getattr(profile,"daily_hours",None) or not getattr(profile,"weekly_hours",None))
            if item["expected_days"] is None and profile and profile.daily_hours and profile.weekly_hours:
                # A known schedule can be displayed even if the wage modality
                # is not supported by the importer's monetary motor.
                from .payroll_calendar import daytime_shift, has_night_schedule, standard_schedule_proposal
                from .vacation_attendance import vacation_dates
                if daytime_shift(profile.shift) and not has_night_schedule(profile.work_schedule):
                    try:
                        from datetime import timedelta
                        schedule, reference = standard_schedule_proposal(period,profile,profile.shift,"legajo")
                        start=date.fromisoformat(defaults["period_start"])
                        end=date.fromisoformat(defaults["period_end"])
                        excluded=reposo_dates(db,worker.id,start,end)|vacation_dates(db,worker.id,start,end)
                        holidays={d for d,_ in schedule["holidays"]}
                        day=start
                        days=hours=0
                        while day<=end:
                            duration=schedule["daily"] if day.weekday()<5 else schedule["saturday"] if day.weekday()==5 else 0
                            if duration and day not in excluded and day.isoformat() not in holidays:
                                days+=1
                                hours+=duration
                            day+=timedelta(days=1)
                        item.update(expected_days=days,expected_hours=hours,schedule_reference=True)
                    except (ValueError,TypeError):
                        pass
            if not worker.ips_contributor:
                raise ValueError("El REI incluye al funcionario, pero el legajo no está marcado como aportante IPS.")
            if not monthly_candidate and not daily:
                raise ValueError("Modalidad no mensual o contradictoria; revisar legajo.")
            if defaults["partial"] or (not daily and int(defaults["salary"] or 0)<=0) or "parcial" in str(worker.contract_type or "").casefold():
                raise ValueError("Vínculo parcial o salario base pendiente.")
            if row["movement"] not in {"NORMAL","REPOSO"} or not 1<=row["days_ips"]<=30:
                raise ValueError("Movimiento o días requieren revisión individual.")
            if not monthly_verified and not daily:
                item["review_notes"].append("Modalidad mensual propuesta; confirmar en el legajo antes de aprobar.")
            pending_reposo = (
                not daily and row["movement"] == "REPOSO" and last.day == 30
                and item["reposo_days"] == 30-row["days_ips"] and nov.get("reposo_present")
                and nov.get("reposo_requires_review") and nov["unpaid_days"] == 0
                and nov["paid_leave_days"] == 0 and not nov["daily_attendance"]
                and nov.get("rei_pending_reposo_days") == item["reposo_days"]
                and not nov.get("can_apply_paid_days"))
            if pending_reposo:
                item["reposo_candidates"] = nov["rei_pending_reposos"]
                item["review_notes"].append("Reposos coinciden con REI: "+str(item["reposo_days"])+
                    " días de reposo y "+str(row["days_ips"])+" días IPS. Confirmar tratamiento salarial antes de aprobar; no acredita cobro del subsidio.")
            reconciled31 = (not daily and monthly_verified and row["movement"] == "REPOSO"
                            and month31_match(nov, row["days_ips"]))
            if (nov["requires_review"] and not (pending_reposo or reconciled31)) or defaults.get("vacation_salary_draft"):
                details = [w for w in nov["warnings"] if not w.startswith(("No hay una asistencia", "Las horas registradas"))]
                details.extend(e["detail"] for e in nov["events"] if e.get("detail") and e["type"] != "Horas")
                if defaults.get("vacation_salary_draft"):
                    details.append("Existe una liquidación de vacaciones pendiente.")
                raise ValueError("Novedades o vacaciones pendientes de conciliación." +
                    (" " + " · ".join(dict.fromkeys(details)) if details else ""))
            if daily:
                if (not nov.get("daily_reposo_eligible") or nov["observed_worked_days"] != row["days_ips"]
                        or bool(nov.get("reposo_present")) != (row["movement"] == "REPOSO")):
                    raise ValueError("Conciliá las jornadas aprobadas y los reposos con el REI antes de importar el jornal.")
                if review.get("confirmed") != "yes" or not re.fullmatch(r"[1-9][0-9]{0,10}", review.get("jornal", "")):
                    raise ValueError("Ingresá el jornal pactado y confirmá la asistencia completa en esta fila.")
            elif row["movement"] == "REPOSO":
                if not (pending_reposo or reconciled31) and (not nov.get("reposo_present") or
                        not nov["can_apply_paid_days"] or nov["suggested_paid_days"] != row["days_ips"]):
                    raise ValueError("Conciliá los reposos existentes con los días declarados al IPS.")
            elif nov.get("reposo_present") or (row["days_ips"] != 30 and not nov["can_apply_paid_days"]):
                raise ValueError("Días reducidos sin respaldo local o reposo incompatible con movimiento NORMAL.")
            data=context("salary")["values"]
            data.update(kind="salary",company_id=str(company.id),employee_id=str(worker.id),
                month=period,salary=defaults["salary"],days_paid=str(row["days_ips"]),
                pay_basis="daily" if daily else "monthly",apply_ips="on",ips_regime=code,
                ips_rate=personal,employer_rate=employer,ips_reason=reference,
                period_start=defaults["period_start"],period_end=defaults["period_end"],
                monthly_proration_rounding="ips_truncate",days_worked="",hours_worked="",payment_date="")
            if daily:
                data.update(daily_rate=review["jornal"],days_worked=str(nov["observed_worked_days"]),
                            hours_worked=nov["observed_ordinary_hours"],novelties_attendance_confirmed="on",
                            novelties_fingerprint=nov["fingerprint"])
            elif item["expected_days"] is not None and item["expected_hours"] is not None:
                data.update(days_worked=str(item["expected_days"]),hours_worked=str(item["expected_hours"]),
                            forecast_prefilled="on")
            result=calculate_scoped(data,db,private_context(db,user,data,include_ui=False))
            if (str(data["days_paid"])!=str(row["days_ips"]) or result["gross"]!=row["salary_real_ips"]
                or row["salary_real_ips"]!=row["salary_paid_ips"] or result.get("vacation_payment_provenance")
                or result.get("vacation_separate_pending")):
                raise ValueError("El motor no coincide con el salario real/imponible; revisar los conceptos sin inventar diferencias.")
            result["rei_pdf_evidence"]={"plan_id":plan["plan_id"],"sha256":plan["sha256"],
                "period":period,"patronal":plan["patronal"],"days_ips":row["days_ips"],
                "real":row["salary_real_ips"],"imponible":row["salary_paid_ips"],"movement":row["movement"]}
            if code != "general" and not (daily or monthly_verified):
                raise ValueError("Confirmá la modalidad salarial del régimen especial en el legajo.")
            if daily or reconciled31 or (code != "general" and not pending_reposo):
                kind = "daily" if daily else "month31" if reconciled31 else "regime"
                result["rei_pdf_evidence"].update(reconciliation=kind, novelties=nov["fingerprint"],
                                                  document=row["document"])
                validate_exception(db, worker, data, result, nov)
                item["reconciliation"] = kind
                result["notes"].append({
                    "daily": "Jornal pactado y asistencia aprobada confirmados.",
                    "month31": "Reposo de mes de 31 días conciliado con los días y el salario real de la planilla REI.",
                    "regime": "Régimen especial conciliado con los datos del legajo y la planilla REI.",
                }[kind])
            if pending_reposo and monthly_verified and code == "general" and not missing and all(
                    op["status"] == "Aprobado" for op in item["reposo_candidates"]):
                proof = dict(result["rei_pdf_evidence"], reconciliation="reposo_rei_period",
                    novelties=nov["fingerprint"], document=row["document"], reposo_days=item["reposo_days"],
                    confirmed_period=period, confirmed_by=user.email)
                try:
                    validate_exception(db, worker, data, dict(result, rei_pdf_evidence=proof), nov)
                except (ValueError, ArithmeticError, TypeError, KeyError):
                    pass
                else:
                    item["reposo_batch_proof"] = proof
            if item["review_notes"]:
                result["rei_pdf_review_pending"] = {"monthly_proposed": not monthly_verified,
                    "reposo_pending": pending_reposo}
                result["warnings"].extend(item["review_notes"])
            result["notes"].append("Planilla REI conciliada. Días IPS no equivalen a jornadas efectivas; verificar asistencia y pagos antes de aprobar.")
            if replace_origin is not None:
                from .salary_data import validate_rectification_scope
                if item["review_notes"] or item["legajo_action"] or result.get("advance_provenance"):
                    raise ValueError("La rectificación del borrador requiere resolver primero las novedades pendientes.")
                validate_rectification_scope(db,replace_origin,period,data,result)
                # Preserve independently edited data rather than silently replacing it.
                old_inputs = object_json(replace_origin.input_json)
                allowed_changes = {"days_paid","days_worked","hours_worked","salary",
                    "novelties_applied","novelties_fingerprint","auto_novelties_checked",
                    "forecast_prefilled","period_start","period_end"}
                if any(old_inputs.get(key) != data.get(key)
                       for key in set(old_inputs) | set(data) if key not in allowed_changes):
                    raise ValueError("El borrador anterior contiene datos o ajustes distintos; revisá la rectificación individual.")
                item["replace_draft_id"] = replace_origin.id
                result["rei_draft_replacement"] = {"record_id":replace_origin.id,
                    "fingerprint":calculation_fingerprint(replace_origin),
                    "previous_plan":item["existing_comparison"]["prior_plan"],
                    "differences":item["existing_comparison"]["differences"]}
                result["notes"].append("Sustituye borrador REI #"+str(replace_origin.id)+"; original conservado.")
            item.update(data=data,result=result)
        except (ValueError,CalculationError,ArithmeticError) as exc:
            item["issues"].append(str(exc))
    return company,out


def _rei_save_legajo(db,user,company,plan,row,fields):
    """Only explicit operator-confirmed fields, never overwrite known data."""
    from datetime import date
    from calendar import monthrange
    from sqlalchemy.exc import IntegrityError
    from .models import EmployeeComplianceProfile
    from .payroll_calendar import unknown_profile_value
    action=row.get("legajo_action")
    expected=row.get("legajo_fields") or {}
    if action not in {"create","complete"} or not isinstance(fields,dict) or set(fields)!=set(expected):
        raise HTTPException(409,"Los datos pendientes cambiaron. Analizá nuevamente la planilla.")
    if any(not isinstance(v,str) for v in fields.values()):
        raise HTTPException(422,"Datos de legajo inválidos.")
    fields={k:v.strip() for k,v in fields.items()}
    def invalid():
        raise HTTPException(422,"Confirmá los datos reales de modalidad, horario y legajo.")
    for key in ("payment_frequency","salary_type"):
        if key in fields and fields[key] not in {"Mensual","Jornal","Quincenal","Semanal","Por hora"}:
            invalid()
    if "shift" in fields and fields["shift"] not in {"Diurno","Nocturno","Mixto"}:
        invalid()
    for key,maximum in (("daily_hours",8),("weekly_hours",48)):
        if key in fields:
            try:
                fields[key]=int(fields[key])
            except ValueError:
                invalid()
            if not 1<=fields[key]<=maximum:
                invalid()
    if action=="create":
        if fields["contract_type"] not in {"Tiempo indefinido","Plazo determinado","Obra o servicio"}:
            invalid()
        try:
            admission=date.fromisoformat(fields["admission_date"])
            first=date.fromisoformat(plan["period"]+"-01")
            last=first.replace(day=monthrange(first.year,first.month)[1])
            base=int(fields["base_salary"])
        except (ValueError,TypeError):
            invalid()
        if (not fields["full_name"] or len(fields["full_name"])>180 or not fields["position"]
                or len(fields["position"])>140 or not 0<base<=2147483647
                or admission>last or admission>core.current_paraguay_date()):
            invalid()
        if not row["document"].isascii() or not row["document"].isdigit() or len(row["document"])>40:
            invalid()
        if db.scalar(select(Employee.id).where(Employee.company_id==company.id,_normalized_expr()==row["document"])):
            raise HTTPException(409,"Ya existe un legajo para esta cédula.")
        _,numbers=_rei_company_match(db,user,plan)
        target=_rei_patronal_key(plan["patronal"])
        branches=[bid for (cid,bid),num in numbers.items() if cid==company.id and _rei_patronal_key(num)==target]
        if _rei_patronal_key(company.ips_employer_number)==target and not branches:
            branch_id=None
        elif _rei_patronal_key(company.ips_employer_number)!=target and len(branches)==1:
            branch_id=branches[0]
        else:
            raise HTTPException(409,"La sucursal no es única; completá el alta en Mantenimientos.")
        code=core._next_employee_code(db,company.id)
        if not 1<=code<=2147483647:
            raise HTTPException(409,"No hay código de legajo disponible.")
        worker=Employee(company_id=company.id,branch_id=branch_id,employee_code=code,
            document_number=row["document"],full_name=fields["full_name"],position=fields["position"],
            admission_date=admission,base_salary=base,contract_type=fields["contract_type"],
            payment_frequency=fields["payment_frequency"],ips_contributor=True,status="Activo",updated_by=user.email)
        db.add(worker)
        try:
            db.flush()
            db.add(EmployeeComplianceProfile(employee_id=worker.id,salary_type=fields["payment_frequency"],
                shift=fields["shift"],daily_hours=fields["daily_hours"],weekly_hours=fields["weekly_hours"]))
            core.add_employee_event(db,worker,user,"Alta","Incorporación de legajo",
                "Datos confirmados por el operador; sin alta oficial.",admission,base)
            core.write_audit(db,user,"crear","funcionario",str(worker.id),"Legajo desde REI · SHA-256 "+plan["sha256"])
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409,"La cédula o el código ya existe. Analizá nuevamente.") from exc
        return worker.id
    worker=db.scalar(select(Employee).where(Employee.id==row["employee_id"],Employee.company_id==company.id).with_for_update())
    if not worker:
        raise HTTPException(409,"Legajo no disponible.")
    profile=db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==worker.id).with_for_update())
    if "payment_frequency" in fields and (not profile or unknown_profile_value(profile.salary_type)):
        # Same confirmed modality fills both missing representations.
        fields["salary_type"]=fields["payment_frequency"]
    if "payment_frequency" in fields:
        if not unknown_profile_value(worker.payment_frequency):
            raise HTTPException(409,"La modalidad ya fue completada.")
        worker.payment_frequency=fields.pop("payment_frequency")
    if profile is None:
        profile=EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    else:
        for key in fields:
            old=getattr(profile,key)
            if (old not in (None,0,"") if key in {"daily_hours","weekly_hours"} else not unknown_profile_value(old)):
                raise HTTPException(409,"El dato ya fue completado. Revisá el legajo.")
    for key,value in fields.items():
        setattr(profile,key,value)
    worker.updated_by=user.email
    core.write_audit(db,user,"actualizar","funcionario",str(worker.id),"Completar datos faltantes desde REI · SHA-256 "+plan["sha256"])
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,"El legajo cambió. Analizá nuevamente.") from exc
    return worker.id


@router.post(REI_PDF_PATH)
async def rei_pdf_import(request: Request, user: Operator, db: Database,
                         upload: UploadFile=File(...), confirm: str=Form(""),
                         fingerprint: str=Form(""), legajo_document: str=Form(""), legajo_data: str=Form(""),
                         salary_reviews: str=Form("{}"), reposo_document: str=Form(""),
                         reposo_reference: str=Form(""), reposo_confirm: str=Form(""),
                         reposo_batch_confirm: str=Form("")):
    from .calculator_routes import SOURCE
    try:
        plan=parse_rei_pdf(await upload.read(MAX_BYTES+1))
    except SnapshotError as exc:
        raise HTTPException(422,str(exc)) from None
    try:
        if len(salary_reviews) > 240000:
            raise ValueError
        reviews = json.loads(salary_reviews)
        docs = {row["document"] for row in plan["rows"]}
        if not isinstance(reviews, dict) or not reviews.keys() <= docs:
            raise ValueError
        for values in reviews.values():
            if (not isinstance(values, dict) or not values.keys() <= {"regime", "reference", "jornal", "confirmed"}
                    or any(not isinstance(v, str) or len(v) > 300 for v in values.values())):
                raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(422, "Revisión por funcionario inválida. Analizá nuevamente la planilla.") from None
    if reposo_document and (confirm or legajo_document):
        raise HTTPException(422,"Confirmá una sola operación por solicitud.")
    if legajo_document or reposo_document:
        selected,_=_rei_company_match(db,user,plan)
        db.scalar(select(Company).where(Company.id==selected.id).with_for_update())
    company,rows=_rei_pdf_proposals(db,user,plan,lock=confirm=="yes" or bool(legajo_document or reposo_document), reviews=reviews)
    ready=[r for r in rows if r["result"] is not None]
    digest=sha256(json.dumps({"plan":plan["sha256"],"company":company.id,"rows":rows},sort_keys=True,default=str).encode()).hexdigest()
    legajo_saved=None
    reposo_saved=False
    if reposo_document:
        from .models import LaborOperation
        from .salary_data import SALARY_TYPES, official_salary_period_submitted
        if fingerprint != digest:
            raise HTTPException(409,"La vista previa cambió. Analizá nuevamente.")
        reference = reposo_reference.strip()
        if reposo_confirm != "yes" or not 3 <= len(reference) <= 300:
            raise HTTPException(422,"Confirmá el tratamiento de todas las fechas y consigná el respaldo (3 a 300 caracteres).")
        row = next((r for r in rows if r["document"] == reposo_document), None)
        candidates = row.get("reposo_candidates", []) if row and row["result"] else []
        if not candidates or any(op["status"] != "Aprobado" for op in candidates):
            raise HTTPException(409,"Solo se pueden conciliar reposos aprobados y compatibles con REI.")
        ids = [op["id"] for op in candidates]
        operations = list(db.scalars(select(LaborOperation).where(
            LaborOperation.id.in_(ids), LaborOperation.company_id == company.id,
            LaborOperation.employee_id == row["employee_id"]).order_by(LaborOperation.id).with_for_update()))
        if len(operations) != len(ids):
            raise HTTPException(409,"Los reposos cambiaron. Analizá nuevamente.")
        for op in operations:
            from datetime import date
            period_cursor = op.effective_date.replace(day=1)
            while period_cursor <= op.end_date:
                affected = period_cursor.strftime("%Y-%m")
                if affected != plan["period"]:
                    existing = db.scalar(select(CalculationRecord.id).where(
                        CalculationRecord.company_id == company.id,
                        CalculationRecord.employee_id == row["employee_id"],
                        CalculationRecord.reference_period == affected,
                        CalculationRecord.calculation_type.in_(SALARY_TYPES),
                        CalculationRecord.status.notin_(("Anulado","Rectificado"))).limit(1))
                    payroll = db.scalar(select(PayrollLine.id).join(Payroll).where(
                        Payroll.company_id == company.id, Payroll.period == affected,
                        PayrollLine.employee_id == row["employee_id"]).limit(1))
                    if existing or payroll or official_salary_period_submitted(db, company.id, affected):
                        raise HTTPException(409,"El reposo abarca otro mes con liquidación, nómina o presentación existente ("+affected+"). Revisá ese período antes de cambiar el tratamiento completo.")
                period_cursor = date(period_cursor.year + (period_cursor.month == 12), period_cursor.month % 12 + 1, 1)
            payload = core._operation_payload_from_model(op)
            if op.status != "Aprobado" or payload.get("pay_treatment") not in {"ips","review"}:
                raise HTTPException(409,"El tratamiento del reposo cambió. Analizá nuevamente.")
            payload.update(pay_treatment="unpaid", reason=reference)
            allowed_company, employee, values = core._validated_operation_context(db,user,payload)
            core._save_labor_operation(db,user,allowed_company,employee,values,op)
            core.write_audit(db,user,"conciliar_rei","operacion_laboral",str(op.id),
                "Tratamiento sin remuneración patronal confirmado · planilla "+plan["plan_id"]+" · "+plan["sha256"])
        company,rows=_rei_pdf_proposals(db,user,plan,reviews=reviews)
        updated=next((r for r in rows if r["document"]==reposo_document),None)
        if not updated or not updated["result"] or updated.get("reposo_candidates"):
            db.rollback()
            raise HTTPException(409,"El tratamiento no produce una conciliación válida; no se guardaron cambios.")
        ready=[r for r in rows if r["result"] is not None]
        digest=sha256(json.dumps({"plan":plan["sha256"],"company":company.id,"rows":rows},sort_keys=True,default=str).encode()).hexdigest()
        db.commit()
        reposo_saved=True
    if legajo_document:
        if confirm or fingerprint!=digest:
            raise HTTPException(409,"La vista previa cambió. Analizá nuevamente.")
        row=next((r for r in rows if r["document"]==legajo_document),None)
        if not row:
            raise HTTPException(422,"La cédula no figura en esta planilla.")
        try:
            fields=json.loads(legajo_data)
        except (ValueError,TypeError):
            raise HTTPException(422,"No se pudieron leer los datos del legajo.") from None
        legajo_saved=_rei_save_legajo(db,user,company,plan,row,fields)
        company,rows=_rei_pdf_proposals(db,user,plan,reviews=reviews)
        ready=[r for r in rows if r["result"] is not None]
        digest=sha256(json.dumps({"plan":plan["sha256"],"company":company.id,"rows":rows},sort_keys=True,default=str).encode()).hexdigest()
    created=[]
    created_by_document={}
    if confirm=="yes":
        if fingerprint!=digest:
            raise HTTPException(409,"Los datos o novedades cambiaron desde la vista previa; consultá nuevamente.")
        for row in ready:
            result=row["result"]
            if reposo_batch_confirm == "yes" and row.get("reposo_batch_proof"):
                result["rei_pdf_evidence"] = row["reposo_batch_proof"]
                pending = result.pop("rei_pdf_review_pending", {})
                if pending.get("monthly_proposed"):
                    result["rei_pdf_review_pending"] = dict(pending, reposo_pending=False)
                result["warnings"] = [w for w in result["warnings"] if w not in row["review_notes"]]
                result["notes"].append("Tratamiento del período confirmado en lote con la planilla REI; no modifica reposos ni acredita subsidio.")
                row["review_notes"] = []
                row["reposo_reconciled"] = True
            record=CalculationRecord(company_id=company.id,employee_id=row["employee_id"],
                calculation_type="suite_salary",reference_period=plan["period"],
                input_json=json.dumps(row["data"],ensure_ascii=False),result_json=json.dumps(result,ensure_ascii=False),
                amount=result["net"],status="Borrador",source=SOURCE,notes="",created_by=user.full_name)
            db.add(record)
            db.flush()
            if row.get("replace_draft_id"):
                origin = db.get(CalculationRecord,row["replace_draft_id"])
                if not origin or not _rei_replaceable_draft(db,origin) or calculation_fingerprint(origin) != result["rei_draft_replacement"]["fingerprint"]:
                    raise HTTPException(409,"Cambió el borrador anterior. Analizá nuevamente.")
                origin.status = "Rectificado"
                core.write_audit(db,user,"rectificar_borrador_rei","liquidacion",str(origin.id),
                    "Borrador sustituido por #"+str(record.id)+" · planilla "+plan["plan_id"]+" · "+plan["sha256"])
            core.write_audit(db,user,"crear","liquidacion",str(record.id),
                "Conciliación planilla IPS "+plan["plan_id"]+" · "+plan["sha256"])
            created.append(record.id)
            created_by_document[row["document"]]=record.id
        db.commit()
    return {"company":company.legal_name,"period":plan["period"],"total":plan["total"],
            "plan_id":plan["plan_id"],"fingerprint":digest,"ready":len(ready),"created":created,"created_by_document":created_by_document,"legajo_saved":legajo_saved,"reposo_saved":reposo_saved,"company_id":company.id,
            "rows":[{**{k:v for k,v in row.items() if k not in {"data","result","reposo_batch_proof"}},
                     "reposo_batch_eligible":bool(row.get("reposo_batch_proof")),
                     "net":row["result"]["net"] if row["result"] else None} for row in rows]}
