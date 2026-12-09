"""Labor exit workflow, final-settlement payment and dossier status corrections.

Employment termination is distinct from accounting approval and proof of payment.
Historical imports do not create these manual exit workflows.
"""
from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import main as core
from .document_export import build_document_body, encode_metadata
from .models import (
    AuditLog, CalculationRecord, Company, Document, Employee, EmployeeEvent,
    EmployeeExit, FinalSettlement, GeneratedCertificate, Studio, User,
)
from .period_coverage import current_paraguay_date
from .post_import_reactivation import reactivation_issue
from .salary_history import salary_at
from .database import SessionLocal, apply_session_tenant_context

router = APIRouter()

EXIT_REASONS = {
    "resignation": "Renuncia",
    "dismissal": "Despido sin causa",
    "justified": "Despido con causa",
    "worker_justified": "Retiro justificado",
    "fixed_term_expiration": "Vencimiento de contrato",
    "mutual_consent": "Mutuo consentimiento",
    "death": "Fallecimiento",
    "other": "Otro",
}
REVIEW_STATES = ("Pendiente de Cálculo", "En Revisión", "Aprobada", "Pagada")
ARCHIVE_MARKER = "ARCHIVE_STATE_V1:"

def _dossier_period(db: Session, employee: Employee):
    """Find the effective/closed period represented by the mutable dossier."""
    from .employment_period_service import periods_for_employee
    periods = periods_for_employee(db, employee.id)
    if not periods:
        return None
    matches = [p for p in periods if p.status in {"Vigente", "Cerrado"}
               and p.admission_date == employee.admission_date]
    if len(matches) != 1:
        raise HTTPException(409, "La ficha no identifica un único vínculo laboral efectivo.")
    return matches[0]


def latest_exit(db: Session, employee_id: int) -> EmployeeExit | None:
    employee = db.get(Employee, employee_id)
    period = _dossier_period(db, employee) if employee else None
    if period is not None:
        record = db.get(EmployeeExit, period.employee_exit_id) if period.employee_exit_id else None
        if record is None:
            if period.status == "Cerrado" or period.employee_exit_id:
                raise HTTPException(409, "Falta el egreso asociado al vínculo laboral.")
            return None
        if (record.employee_id != employee_id or record.company_id != employee.company_id
                or record.effective_date < period.admission_date or record.status == "Cancelado"):
            raise HTTPException(409, "El egreso asociado no corresponde al vínculo laboral.")
        return record
    return db.scalar(
        select(EmployeeExit).where(
            EmployeeExit.employee_id == employee_id,
            EmployeeExit.status != "Cancelado",
        ).order_by(EmployeeExit.id.desc()).limit(1)
    )

def latest_settlement(db: Session, employee_id: int) -> FinalSettlement | None:
    employee = db.get(Employee, employee_id)
    period = _dossier_period(db, employee) if employee else None
    if period is not None:
        record = latest_exit(db, employee_id)
        if record is None:
            return None
        return db.scalar(select(FinalSettlement).where(
            FinalSettlement.employee_exit_id == record.id,
            FinalSettlement.employee_id == employee_id,
            FinalSettlement.company_id == employee.company_id))
    return db.scalar(
        select(FinalSettlement).where(FinalSettlement.employee_id == employee_id)
        .order_by(FinalSettlement.id.desc()).limit(1)
    )

def _allowed_employee(db: Session, user: User, employee_id: int, *, lock: bool = False) -> Employee:
    query = select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(core.company_ids_for_user(db, user)),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    employee = db.scalar(query)
    if employee is None:
        raise HTTPException(404, "Funcionario no encontrado en tu estudio.")
    return employee

def _allowed_exit(db: Session, user: User, exit_id: int) -> tuple[EmployeeExit, Employee]:
    exit_record = db.get(EmployeeExit, exit_id)
    if not exit_record or exit_record.company_id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Egreso no encontrado.")
    employee = _allowed_employee(db, user, exit_record.employee_id)
    if employee.company_id != exit_record.company_id:
        raise HTTPException(409, "El egreso no corresponde a la empresa del legajo.")
    return exit_record, employee

def _allowed_settlement(db: Session, user: User, settlement_id: int, *, lock: bool = False) -> tuple[FinalSettlement, EmployeeExit, Employee]:
    query=select(FinalSettlement).where(FinalSettlement.id==settlement_id,
        FinalSettlement.company_id.in_(core.company_ids_for_user(db,user)))
    if lock:
        query=query.with_for_update().execution_options(populate_existing=True)
    settlement=db.scalar(query)
    if not settlement or settlement.company_id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Liquidación final no encontrada.")
    exit_record, employee = _allowed_exit(db, user, settlement.employee_exit_id)
    if (settlement.employee_id != employee.id or settlement.company_id != exit_record.company_id):
        raise HTTPException(409, "La liquidación no corresponde al procedimiento.")
    return settlement, exit_record, employee

def _validated_upload(file: UploadFile, content: bytes) -> str:
    if not content:
        raise HTTPException(422, "El documento adjunto está vacío.")
    if len(content) > min(core.MAX_UPLOAD_SIZE, 5 * 1024 * 1024):
        raise HTTPException(413, "El documento excede el límite de 5 MB.")
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise HTTPException(422, "Solo se admiten documentos PDF, PNG o JPEG verificables.")

async def _attach_document(
    db: Session, employee: Employee, user: User, file: UploadFile,
    category: str, title: str,
) -> Document:
    raw = await file.read(min(core.MAX_UPLOAD_SIZE, 5 * 1024 * 1024) + 1)
    media_type = _validated_upload(file, raw)
    filename = core.safe_filename(file.filename or "respaldo")
    stored = f"documents/{employee.company_id}/{uuid.uuid4().hex}_{filename}"
    # Store the bytes in the database even with local storage so redeploys do not
    # destroy mandatory legal and accounting evidence.
    doc = Document(
        company_id=employee.company_id, employee_id=employee.id, category=category,
        title=title[:200], stored_name=stored, original_name=filename,
        content_type=media_type, content_bytes=raw, uploaded_by=user.email,
    )
    db.add(doc)
    return doc

def _issue_work_certificate(db: Session, employee: Employee, exit_record: EmployeeExit) -> GeneratedCertificate:
    """Generate an unsigned, downloadable draft with dated employment details."""
    today = current_paraguay_date()
    company = db.get(Company, employee.company_id)
    from .models import EmploymentPeriod
    from .employment_period_service import period_salary_on
    link = db.scalar(select(EmploymentPeriod).where(
        EmploymentPeriod.employee_id == employee.id, EmploymentPeriod.employee_exit_id == exit_record.id))
    recorded_salary = period_salary_on(db, link, exit_record.effective_date) if link else salary_at(db, employee, exit_record.effective_date)
    if recorded_salary is None or (link and recorded_salary <= 0):
        raise HTTPException(409, "El vínculo no tiene salario fechado para la constancia de egreso.")
    admission = link.admission_date if link else employee.admission_date
    position = link.position if link else employee.position
    meta = {
        "notes": "Borrador generado al registrar egreso; requiere revisión y firma del empleador.",
        "effective_date": exit_record.effective_date.isoformat(),
        "last_period_salary_amount": recorded_salary,
        "include_salary": "on",
    }
    title, body = build_document_body(
        "certificado_trabajo_a",
        company_name=company.legal_name, company_ruc=company.ruc,
        company_address=company.address, company_phone=company.phone,
        company_email=company.email, legal_representative=company.legal_representative,
        employee_name=employee.full_name, employee_document=employee.document_number,
        position=position, admission_date=admission,
        salary=recorded_salary, issue_date=today, city=company.city or "Ciudad del Este",
        metadata=meta,
    )
    item = GeneratedCertificate(
        company_id=employee.company_id, employee_id=employee.id,
        document_type="certificado_trabajo_a", title=title,
        city=(company.city or "Ciudad del Este")[:120], issue_date=today,
        company_name_snapshot=company.legal_name,
        employee_name_snapshot=employee.full_name,
        employee_document_snapshot=employee.document_number,
        position_snapshot=position,
        admission_date_snapshot=admission,
        salary_snapshot=recorded_salary, observations=encode_metadata(**meta),
        body=body, status="Borrador", created_by="Sistema · egreso",
    )
    db.add(item)
    db.flush()
    exit_record.constancia_certificate_id = item.id
    return item

def _make_exit_effective(db: Session, exit_record: EmployeeExit, employee: Employee, actor: User | None = None) -> bool:
    if exit_record.status != "Programado" or exit_record.effective_date > current_paraguay_date():
        return False
    link = _dossier_period(db, employee)
    period_payload = {}
    if link is not None:
        if link.status != "Vigente" or link.employee_exit_id != exit_record.id or exit_record.effective_date < link.admission_date:
            raise HTTPException(409, "El egreso programado no corresponde al vínculo vigente.")
        from .employment_period_service import period_salary_on
        if not period_salary_on(db, link, exit_record.effective_date):
            raise HTTPException(409, "Falta salario fechado para el egreso del vínculo.")
        link.status = "Cerrado"
        link.termination_date = exit_record.effective_date
        period_payload = {"employment_period_id": link.id}
    exit_record.status = "Efectivo"
    exit_record.effective_at = datetime.now(UTC)
    if employee.status != "Archivado":
        employee.status = "Desvinculado"
    employee.termination_date = exit_record.effective_date
    employee.updated_at = datetime.now(UTC)
    employee.updated_by = actor.email if actor else "Sistema · egreso programado"
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type="Egreso",
        title=f"Egreso efectivo · {EXIT_REASONS.get(exit_record.reason, exit_record.reason)}",
        detail=f"Procedimiento #{exit_record.id}; causal: {EXIT_REASONS.get(exit_record.reason, exit_record.reason)}; iniciado por: {exit_record.initiated_by}. Pago de liquidación registrado por separado.",
        effective_date=exit_record.effective_date,
        created_by=actor.email if actor else "Sistema",
    ))
    core.ensure_compliance_event(
        db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
        authority="REOP", event_type="Salida", event_date=exit_record.effective_date,
        due_date=None, payload={"employee_exit_id": exit_record.id, "source": "procedimiento_de_egreso", **period_payload},
        created_by=actor.email if actor else "Sistema",
        source_key=f"employee:{employee.id}:exit-workflow:{exit_record.id}:reop",
    )
    if employee.ips_contributor:
        core.ensure_compliance_event(
            db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
            authority="REI", event_type="Salida", event_date=exit_record.effective_date,
            due_date=None, payload={"employee_exit_id": exit_record.id, "source": "procedimiento_de_egreso", **period_payload},
            created_by=actor.email if actor else "Sistema",
            source_key=f"employee:{employee.id}:exit-workflow:{exit_record.id}:rei",
        )
    if not exit_record.constancia_certificate_id:
        _issue_work_certificate(db, employee, exit_record)
    return True

def sync_due_employee_exits(db: Session, *, employee_id: int | None = None) -> int:
    """Idempotently activate due notices; caller owns the transaction."""
    today = current_paraguay_date()
    query = select(EmployeeExit).where(
        EmployeeExit.status == "Programado",
        EmployeeExit.effective_date <= today,
    ).order_by(EmployeeExit.effective_date, EmployeeExit.id)
    if employee_id is not None:
        query = query.where(EmployeeExit.employee_id == employee_id)
    changed = 0
    for record in db.scalars(query):
        employee = db.get(Employee, record.employee_id)
        if employee and employee.company_id == record.company_id:
            changed += int(_make_exit_effective(db, record, employee))
    return changed

def sync_due_employee_exits_all_studios() -> int:
    """Periodic sweep, scoped tenant by tenant; no cross-tenant visibility."""
    count = 0
    with SessionLocal() as db:
        # RLS does not expose the studio registry to an unbound session.
        # Enumerate as the trusted service context, then scope every exit query.
        core.use_privileged_auth_context(db)
        studio_ids = list(db.scalars(select(Studio.id)))
        for studio_id in studio_ids:
            db.info["studio_id"] = studio_id
            db.info["is_superadmin"] = False
            apply_session_tenant_context(db)
            count += sync_due_employee_exits(db)
            db.commit()
    return count

@router.post("/app/employees/{employee_id}/exit")
async def register_exit(
    employee_id: int,
    effective_date: date = Form(...),
    reason: str = Form(...),
    initiated_by: str = Form(...),
    pre_notice_notified: str = Form(""),
    notice_date: str = Form(""),
    notes: str = Form(""),
    supporting_file: UploadFile | None = File(None),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    employee = _allowed_employee(db, user, employee_id, lock=True)
    today = current_paraguay_date()
    if employee.status != "Activo":
        raise HTTPException(409, "Solo se puede iniciar un egreso desde un legajo activo.")
    link = _dossier_period(db, employee)
    if link is not None and link.status != "Vigente":
        raise HTTPException(409, "El legajo no tiene un vínculo vigente para registrar egreso.")
    if latest_exit(db, employee.id):
        raise HTTPException(409, "Ya existe un procedimiento de egreso para este vínculo.")
    if link is not None:
        from .employment_period_service import period_salary_on
        if not period_salary_on(db, link, effective_date):
            raise HTTPException(409, "El vínculo no tiene salario fechado a la fecha de egreso.")
    if reason not in EXIT_REASONS or initiated_by not in {"Empleador", "Trabajador"}:
        raise HTTPException(422, "La causal o el iniciador del egreso no son válidos.")
    if effective_date < employee.admission_date:
        raise HTTPException(422, "La fecha de egreso no puede anteceder al ingreso.")
    notice_on = core.optional_date(notice_date, field="fecha de notificación") if notice_date else None
    future = effective_date > today
    if future and (pre_notice_notified != "on" or notice_on is None or notice_on > today or notice_on > effective_date):
        raise HTTPException(422, "El egreso futuro exige un preaviso/notificación ya comunicado y su fecha válida.")
    if len(notes) > 3000:
        raise HTTPException(422, "Las observaciones exceden los 3.000 caracteres.")
    exit_record = EmployeeExit(
        company_id=employee.company_id, employee_id=employee.id,
        effective_date=effective_date, reason=reason,
        initiated_by=initiated_by, pre_notice_notified=pre_notice_notified == "on",
        notice_date=notice_on, status="Programado", source="Manual",
        notes=notes.strip(), created_by=user.email,
    )
    db.add(exit_record)
    db.flush()
    if link is not None:
        link.employee_exit_id = exit_record.id
    db.add(FinalSettlement(
        company_id=employee.company_id, employee_id=employee.id,
        employee_exit_id=exit_record.id, status="Pendiente de Cálculo",
        created_by=user.email,
    ))
    employee.termination_date = effective_date
    employee.updated_by = user.email
    if supporting_file and supporting_file.filename:
        await _attach_document(
            db, employee, user, supporting_file, "Respaldo de egreso",
            f"Respaldo de egreso #{exit_record.id} · {EXIT_REASONS[reason]}",
        )
    core.add_employee_event(
        db, employee, user, "Egreso",
        f"{'Egreso programado' if future else 'Egreso registrado'} · {EXIT_REASONS[reason]}",
        f"Procedimiento #{exit_record.id}; inicia: {initiated_by}; fecha efectiva: {effective_date.isoformat()}; notificación: {notice_on or 'No informada'}; liquidación económica independiente.",
        today,
    )
    if not future:
        _make_exit_effective(db, exit_record, employee, user)
    core.write_audit(db, user, "registrar_egreso", "funcionario", str(employee.id), f"Procedimiento #{exit_record.id}, fecha {effective_date}, motivo {reason}")
    db.commit()
    return RedirectResponse(
        f"/app/liquidaciones?tipo=settlement&company_id={employee.company_id}&employee_id={employee.id}&exit_id={exit_record.id}",
        status_code=303,
    )

def _prepared_rehire_rows(db, employee):
    from .employment_period_service import periods_for_employee, period_salary_on
    return [{"id": p.id, "admission": p.admission_date, "position": p.position,
             "salary": period_salary_on(db, p, p.admission_date), "seniority_from": p.seniority_from}
            for p in periods_for_employee(db, employee.id) if p.status == "Preparado"]


@router.get("/app/employees/{employee_id}/period-review")
def employment_period_review(employee_id: int, request: Request, month: str = "",
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(core.get_db),
):
    from .employment_period_review import review_periods
    today = current_paraguay_date()
    selected_month = month or today.strftime("%Y-%m")
    try:
        first = date.fromisoformat(selected_month + "-01")
        if not 1900 <= first.year <= 2100:
            raise ValueError("Mes fuera de rango.")
        review = review_periods(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user),
            year=first.year, month=first.month, today=today)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return core.render(request, "employment_period_review.html", db, user,
        review=review, selected_month=selected_month)


@router.post("/app/employees/{employee_id}/period-review/payroll/{line_id}/reconcile")
async def reconcile_period_payroll(employee_id: int, line_id: int, request: Request,
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .payroll_period_reconciliation import confirm_allocation
    from sqlalchemy.exc import IntegrityError
    if len(await request.body()) > 32000:
        raise HTTPException(413, "Formulario demasiado grande.")
    form = await request.form(max_fields=100, max_files=0)
    if form.get("acknowledgment") != "confirm":
        raise HTTPException(422, "Confirmá la distribución documental.")
    try:
        ids = form.getlist("period_id")
        fields = {name: form.getlist(name) for name in ("gross", "ips_employee", "total_discounts", "net")}
        if not ids or any(len(values) != len(ids) for values in fields.values()):
            raise ValueError("Distribución incompleta.")
        rows = [dict(employment_period_id=int(value),
                     **{name: int(values[i]) for name, values in fields.items()})
                for i, value in enumerate(ids)]
        mode = form.get("source_mode") or "manual"
        if mode not in ("manual", "receipts"):
            raise ValueError("Origen de distribución inválido.")
        fingerprint = str(form.get("receipt_fingerprint") or "") if mode == "receipts" else None
        if mode == "receipts" and not fingerprint:
            raise ValueError("Falta la huella de los recibos verificados.")
        item = confirm_allocation(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user),
            payroll_line_id=line_id, allocations=rows, reason=str(form.get("reason") or ""),
            actor=user.email, receipt_fingerprint=fingerprint)
        month = json.loads(item.snapshot_json)["month"]
        evidence = f" Recibos verificados: {fingerprint}." if fingerprint else " Distribución documental manual."
        core.write_audit(db, user, "conciliar_nomina_vinculos", "funcionario", str(employee_id),
            f"Conciliación #{item.id}; línea #{line_id}; mes {month}. Sin modificar importes." + evidence)
        db.commit()
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "La conciliación ya existe o los datos cambiaron.") from exc
    return RedirectResponse(f"/app/employees/{employee_id}/period-review?month={month}#payroll-reconciliation", status_code=303)


@router.post("/app/employees/{employee_id}/period-review/{period_id}/seniority")
def confirm_period_seniority(employee_id: int, period_id: int,
    seniority_from: date = Form(...), reason: str = Form(...),
    acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .employment_period_review import recognize_seniority
    if acknowledgment != "confirm":
        raise HTTPException(422, "Confirmá la determinación documental de antigüedad.")
    try:
        period = recognize_seniority(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user),
            period_id=period_id, seniority_from=seniority_from, reason=reason)
        core.write_audit(db, user, "reconocer_antiguedad_periodo", "funcionario", str(employee_id),
            f"Vínculo #{period.id}; fecha reconocida {seniority_from.isoformat()}; fundamento: {reason.strip()}. Sin activación ni recálculo.")
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/app/employees/{employee_id}/period-review", status_code=303)


@router.post("/app/employees/{employee_id}/period-review/vacations/{vacation_id}/confirm")
def confirm_period_vacation(employee_id: int, vacation_id: int,
    period_id: int = Form(...), reason: str = Form(...),
    acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .employment_period_review import confirm_vacation_link
    from sqlalchemy.exc import IntegrityError
    if acknowledgment != "confirm":
        raise HTTPException(422, "Confirmá la atribución documental del movimiento.")
    try:
        link = confirm_vacation_link(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user),
            vacation_id=vacation_id, period_id=period_id, reason=reason, actor=user.email)
        core.write_audit(db, user, "atribuir_vacaciones_periodo", "funcionario", str(employee_id),
            f"Atribución #{link.id}; movimiento #{vacation_id}; vínculo #{period_id}. Sin modificar saldo ni pago.")
        db.commit()
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "La atribución ya existe o los registros cambiaron.") from exc
    return RedirectResponse(f"/app/employees/{employee_id}/period-review#vacation-attribution", status_code=303)


def _rehire_patronales(db, employee):
    from .compliance_service import _branch_context, _patronal_for_branch
    _, profiles = _branch_context(db, employee.company_id)
    return {authority: _patronal_for_branch(employee.company, authority, employee.branch_id, profiles)
            for authority in ("REOP", "REI") if authority == "REOP" or employee.ips_contributor}


@router.get("/app/employees/{employee_id}/rehire")
def rehire_form(employee_id: int, request: Request,
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    employee = _allowed_employee(db, user, employee_id)
    if employee.status != "Desvinculado" or employee.company.status == "Archivada":
        raise HTTPException(409, "Solo se puede revisar el reingreso de un legajo desvinculado en una empresa activa.")
    return core.render(request, "employee_rehire.html", db, user, employee=employee,
        proposal=None, error="", new_admission="", initial_salary="", prepared_periods=_prepared_rehire_rows(db, employee), patronales=_rehire_patronales(db, employee))


@router.post("/app/employees/{employee_id}/rehire/register")
def register_rehire(employee_id: int, request: Request,
    new_admission: date = Form(...), initial_salary: int = Form(...),
    position: str = Form(...), expected_admission: date = Form(...),
    expected_termination: date = Form(...), seniority_from: date = Form(...),
    reason: str = Form(...), period_id: int = Form(0), acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    """One explicit action, same period and activation safeguards, no partial writes."""
    from sqlalchemy.exc import IntegrityError
    from .employment_period_service import prepare_rehire, periods_for_employee, period_salary_on
    from .employment_period_review import recognize_seniority
    from .rehire_activation import activate_verified_rehire
    employee = _allowed_employee(db, user, employee_id)
    allowed = core.company_ids_for_user(db, user)
    today = current_paraguay_date()
    error = ""
    try:
        if acknowledgment != "activate":
            raise ValueError("Confirmá los datos del nuevo vínculo y su antigüedad.")
        if not 12 <= len(reason.strip()) <= 500:
            raise ValueError("Documentá el fundamento del reingreso (12 a 500 caracteres).")
        # A single transaction covers creation, recognition and activation.
        # A previously saved proposal is preserved if activation fails.
        with db.begin_nested():
            if period_id:
                period = next((p for p in periods_for_employee(db, employee_id)
                               if p.id == period_id and p.status == "Preparado"), None)
                if (period is None or period.admission_date != new_admission
                        or period.position != position.strip()
                        or period_salary_on(db, period, new_admission) != initial_salary):
                    raise ValueError("La propuesta guardada cambió. Revisá sus datos.")
            else:
                period = prepare_rehire(db, employee_id=employee_id,
                    allowed_company_ids=allowed, new_admission=new_admission,
                    initial_salary=initial_salary, position=position, today=today, actor=user.email,
                    expected_admission=expected_admission, expected_termination=expected_termination)
                core.write_audit(db,user,"preparar_reingreso","funcionario",str(employee_id),
                    f"Vínculo #{period.id}; preparación en registro directo.")
            if period.seniority_from is None:
                recognize_seniority(db, employee_id=employee_id, allowed_company_ids=allowed,
                    period_id=period.id, seniority_from=seniority_from, reason=reason)
                core.write_audit(db,user,"reconocer_antiguedad_periodo","funcionario",str(employee_id),
                    f"Vínculo #{period.id}; fecha {seniority_from}; fundamento: {reason.strip()}.")
            elif period.seniority_from != seniority_from:
                raise ValueError("La antigüedad ya reconocida no se puede sustituir desde esta pantalla.")
            result = activate_verified_rehire(db, employee_id=employee_id, allowed_company_ids=allowed,
                period_id=period.id, today=today, actor=user.email,
                expected_admission=expected_admission, expected_termination=expected_termination, reason=reason)
            core.write_audit(db,user,"activar_reingreso","funcionario",str(employee_id),
                f"Vínculo #{period.id}; borradores {result['draft_ids']}; fundamento: {reason.strip()}. Sin presentación oficial.")
        db.commit()
        return RedirectResponse(f"/app/employees/{employee_id}?rehire_activated=1",status_code=303)
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        error = str(exc) if isinstance(exc,ValueError) else "Los datos cambiaron o el alta ya existe. Revisá el expediente."
    employee = _allowed_employee(db, user, employee_id)
    response = core.render(request, "employee_rehire.html", db, user, employee=employee,
        proposal=None, error=error, new_admission=new_admission.isoformat(), initial_salary=initial_salary,
        prepared_periods=_prepared_rehire_rows(db, employee), patronales=_rehire_patronales(db, employee), direct_position=position,
        direct_seniority=seniority_from.isoformat(), direct_reason=reason)
    response.status_code = 409
    return response


@router.post("/app/employees/{employee_id}/rehire/preview")
def rehire_preview(employee_id: int, request: Request,
    new_admission: str = Form(""), initial_salary: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .employee_rehire import propose_rehire
    from .models import SalaryHistory
    employee = _allowed_employee(db, user, employee_id)
    record = latest_exit(db, employee.id)
    settlement = db.scalar(select(FinalSettlement).where(
        FinalSettlement.employee_exit_id == record.id,
        FinalSettlement.employee_id == employee.id,
        FinalSettlement.company_id == employee.company_id,
    )) if record else None
    proposal = None
    error = ""
    try:
        if record and record.company_id != employee.company_id:
            raise ValueError("El egreso no corresponde a la empresa del legajo.")
        try:
            admission = date.fromisoformat(new_admission)
            amount = int(initial_salary)
        except ValueError:
            raise ValueError("Ingresá una fecha válida y un salario entero en guaraníes.") from None
        later_salary = bool(employee.termination_date and db.scalar(select(SalaryHistory.id).where(
            SalaryHistory.employee_id == employee.id,
            SalaryHistory.effective_from > employee.termination_date,
        ).limit(1)))
        proposal = propose_rehire(
            employee_status=employee.status, company_status=employee.company.status,
            former_admission=employee.admission_date, former_termination=employee.termination_date,
            new_admission=admission, initial_salary=amount,
            prior_salary=salary_at(db, employee, employee.termination_date) if employee.termination_date else 0,
            today=current_paraguay_date(), exit_status=record.status if record else None,
            exit_date=record.effective_date if record else None, exit_reason=record.reason if record else None,
            settlement_status=settlement.status if settlement else None, later_salary_exists=later_salary,
        )
    except ValueError as exc:
        error = str(exc)
    response = core.render(request, "employee_rehire.html", db, user, employee=employee,
        proposal=proposal, error=error, new_admission=new_admission, initial_salary=initial_salary, prepared_periods=_prepared_rehire_rows(db, employee))
    if error:
        response.status_code = 422
    return response


@router.post("/app/employees/{employee_id}/rehire/prepare")
def persist_rehire_proposal(employee_id: int, new_admission: date = Form(...),
    initial_salary: int = Form(...), position: str = Form(...),
    expected_admission: date = Form(...), expected_termination: date = Form(...),
    acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .employment_period_service import prepare_rehire
    if acknowledgment != "prepare":
        raise HTTPException(422, "Confirmá que se guardará solamente una propuesta, sin alta definitiva.")
    try:
        period = prepare_rehire(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user),
            new_admission=new_admission, initial_salary=initial_salary, position=position,
            today=current_paraguay_date(), actor=user.email,
            expected_admission=expected_admission, expected_termination=expected_termination)
        core.write_audit(db, user, "preparar_reingreso", "funcionario", str(employee_id),
            f"Período #{period.id}; ingreso propuesto {new_admission}; salario Gs. {initial_salary}. Sin activación.")
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/app/employees/{employee_id}/rehire?prepared=1", status_code=303)


@router.post("/app/employees/{employee_id}/rehire/{period_id}/activate")
def activate_rehire_proposal(employee_id: int, period_id: int,
    expected_admission: date = Form(...), expected_termination: date = Form(...),
    reason: str = Form(...), acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from sqlalchemy.exc import IntegrityError
    from .rehire_activation import activate_verified_rehire
    if acknowledgment != "activate":
        raise HTTPException(422,"Confirmá el alta del nuevo vínculo y los datos contractuales.")
    try:
        result=activate_verified_rehire(db,employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db,user),period_id=period_id,
            today=current_paraguay_date(),actor=user.email,
            expected_admission=expected_admission,expected_termination=expected_termination,reason=reason)
        core.write_audit(db,user,"activar_reingreso","funcionario",str(employee_id),
            f"Vínculo #{period_id}; borradores {result['draft_ids']}; fundamento: {reason.strip()}. Sin presentación oficial.")
        db.commit()
    except (ValueError,IntegrityError) as exc:
        db.rollback()
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else
            "Los datos cambiaron o el alta ya existe; revisá el expediente.") from exc
    return RedirectResponse(f"/app/employees/{employee_id}/period-review?activated=1",status_code=303)


@router.post("/app/employees/{employee_id}/rehire/{period_id}/cancel")
def cancel_rehire_proposal(employee_id: int, period_id: int,
    acknowledgment: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .employment_period_service import cancel_prepared_rehire
    if acknowledgment != "cancel":
        raise HTTPException(422, "Confirmá la cancelación de la propuesta.")
    try:
        cancel_prepared_rehire(db, employee_id=employee_id,
            allowed_company_ids=core.company_ids_for_user(db, user), period_id=period_id)
        core.write_audit(db, user, "cancelar_propuesta_reingreso", "funcionario", str(employee_id),
            f"Propuesta #{period_id} cancelada; vínculo cerrado conservado.")
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/app/employees/{employee_id}/rehire?cancelled=1", status_code=303)


@router.post("/app/employees/{employee_id}/reactivate")
def reactivate_employee(
    employee_id: int,
    expected_termination_date: str = Form(""),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    employee = _allowed_employee(db, user, employee_id, lock=True)
    issue = reactivation_issue(
        employee, company=employee.company,
        has_settlement=latest_settlement(db, employee.id) is not None,
        has_exit=latest_exit(db, employee.id) is not None,
    )
    if issue:
        raise HTTPException(409, issue)
    former_date = employee.termination_date.isoformat() if employee.termination_date else ""
    if expected_termination_date != former_date:
        raise HTTPException(409, "La fecha de salida cambió. Volvé a abrir el expediente y revisá el legajo.")

    employee.status = "Activo"
    employee.termination_date = None
    employee.updated_at = datetime.now(UTC)
    employee.updated_by = user.email
    detail = (
        "Se confirmó la continuidad del vínculo laboral. Estado anterior Desvinculado. "
        f"Fecha de salida anterior: {former_date or 'sin fecha'}."
    )
    core.add_employee_event(
        db, employee, user, "Corrección administrativa", "Legajo reactivado", detail, current_paraguay_date(),
    )
    core.write_audit(db, user, "reactivar_legajo", "funcionario", str(employee.id), detail)
    db.commit()
    return RedirectResponse(f"/app/employees/{employee.id}?reactivated=1", status_code=303)

@router.post("/app/employees/{employee_id}/archive")
def archive_employee(
    employee_id: int, user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    employee = _allowed_employee(db, user, employee_id, lock=True)
    if employee.status == "Archivado":
        return RedirectResponse(f"/app/employees/{employee.id}", status_code=303)
    state = {"status": employee.status, "termination_date": employee.termination_date.isoformat() if employee.termination_date else None}
    employee.status = "Archivado"
    employee.updated_by = user.email
    employee.updated_at = datetime.now(UTC)
    core.add_employee_event(db, employee, user, "Archivo", "Legajo archivado",
                            ARCHIVE_MARKER + json.dumps(state, ensure_ascii=False, separators=(",", ":")))
    core.write_audit(db, user, "archivar", "funcionario", str(employee.id), "Archivo lógico; se preservan relaciones.")
    db.commit()
    return RedirectResponse("/app/employees?show_archived=true&archived=1", status_code=303)

@router.post("/app/employees/{employee_id}/restore")
def restore_employee(
    employee_id: int, user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    employee = _allowed_employee(db, user, employee_id, lock=True)
    if employee.status != "Archivado":
        raise HTTPException(409, "El legajo no está archivado.")
    archived = db.scalar(
        select(EmployeeEvent).where(
            EmployeeEvent.employee_id == employee.id,
            EmployeeEvent.event_type == "Archivo",
        ).order_by(EmployeeEvent.id.desc()).limit(1)
    )
    previous = {}
    if archived and archived.detail and archived.detail.startswith(ARCHIVE_MARKER):
        try:
            previous = json.loads(archived.detail[len(ARCHIVE_MARKER):])
        except (ValueError, TypeError):
            previous = {}
    previous_status = previous.get("status", "")
    if previous_status not in {"Activo", "Inactivo", "Desvinculado"}:
        previous_status = "Desvinculado" if employee.termination_date and employee.termination_date <= current_paraguay_date() else "Activo"
    exit_record = latest_exit(db, employee.id)
    if exit_record and exit_record.effective_date <= current_paraguay_date():
        _make_exit_effective(db, exit_record, employee, user)
        previous_status = "Desvinculado"
    employee.status = previous_status
    if exit_record:
        employee.termination_date = exit_record.effective_date
    elif previous.get("termination_date"):
        employee.termination_date = date.fromisoformat(previous["termination_date"])
    employee.updated_by = user.email
    employee.updated_at = datetime.now(UTC)
    core.add_employee_event(db, employee, user, "Archivo", "Legajo restaurado",
                            f"Estado anterior recuperado: {employee.status}. Sin borrado de documentos o liquidaciones.")
    core.write_audit(db, user, "restaurar", "funcionario", str(employee.id), employee.status)
    db.commit()
    return RedirectResponse(f"/app/employees/{employee.id}", status_code=303)

@router.get("/app/final-settlements/{settlement_id}")
def final_settlement_detail(
    settlement_id: int, request: Request,
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar", "empresa", "abogado")),
    db: Session = Depends(core.get_db),
):
    settlement, exit_record, employee = _allowed_settlement(db, user, settlement_id)
    calc = db.get(CalculationRecord, settlement.calculation_record_id) if settlement.calculation_record_id else None
    from .models import EmploymentPeriod
    from .employment_period_service import period_salary_on, periods_for_employee
    from .settlement_vacation_balance import proposal as vacation_proposal
    periods = periods_for_employee(db, employee.id)
    link = next((p for p in periods if p.employee_exit_id == exit_record.id), None)
    vacation_review = None
    review_error = ""
    if link and link.status == "Cerrado":
        try:
            vacation_review = vacation_proposal(db, employee, exit_record.effective_date,
                exit_record.reason, review_period_id=link.id)
        except ValueError as exc:
            review_error = str(exc)
    docs = list(db.scalars(select(Document).where(
        Document.employee_id == employee.id, Document.company_id == employee.company_id,
        Document.category.in_(("Respaldo de egreso", "Comprobante de liquidación final")),
    ).order_by(Document.created_at.desc())))
    # For multiple links only show documents with explicit workflow evidence.
    # Ambiguous legacy documents stay in the general archive.
    if len(periods) > 1:
        docs = [doc for doc in docs if doc.id == settlement.receipt_document_id or
            (doc.category == "Respaldo de egreso" and doc.title.startswith(f"Respaldo de egreso #{exit_record.id} ·"))]
    return core.render(
        request, "final_settlement.html", db, user, settlement=settlement,
        employment_link=link, link_salary=period_salary_on(db, link, exit_record.effective_date) if link else None,
        vacation_review=vacation_review, review_error=review_error,
        exit_record=exit_record, employee=employee, calculation=calc,
        reason_label=EXIT_REASONS.get(exit_record.reason, exit_record.reason),
        documents=docs,
    )

@router.post("/app/final-settlements/{settlement_id}/review")
def settle_review(
    settlement_id: int,
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    settlement, exit_record, employee = _allowed_settlement(db, user, settlement_id,lock=True)
    if settlement.status != "En Revisión" or not settlement.calculation_record_id:
        raise HTTPException(409, "La liquidación debe encontrarse calculada y en revisión.")
    calc = db.get(CalculationRecord, settlement.calculation_record_id)
    if not calc or calc.calculation_type != "suite_settlement" or calc.employee_id != employee.id or calc.company_id != employee.company_id:
        raise HTTPException(409, "El cálculo asociado no corresponde a este egreso.")
    try:
        inputs = json.loads(calc.input_json or "{}")
    except (TypeError, ValueError):
        raise HTTPException(409, "Las entradas asociadas al cálculo no son válidas.") from None
    if not isinstance(inputs, dict) or (
        inputs.get("kind") != "settlement"
        or inputs.get("start_date") != employee.admission_date.isoformat()
        or inputs.get("end_date") != exit_record.effective_date.isoformat()
        or inputs.get("reason") != exit_record.reason
    ):
        raise HTTPException(409, "El cálculo no conserva la fecha y la causal del egreso; debe rehacerse.")
    # Revalidate persisted calculations against the current professional engine.
    core._revalidate_calculation_before_approval(calc, db)
    from .final_settlement_snapshot import validate_snapshot
    try:
        validate_snapshot(calc,json.loads(calc.result_json))
    except (TypeError,ValueError) as exc:
        raise HTTPException(409,str(exc)) from exc
    if int(calc.amount) < 0:
        raise HTTPException(409, "El cálculo tiene un importe neto inválido.")
    calc.status = "Aprobado"
    settlement.approved_amount = int(calc.amount)
    settlement.calculated_amount = int(calc.amount)
    settlement.approved_by = user.email
    settlement.approved_at = datetime.now(UTC)
    settlement.status = "Aprobada"
    core.add_employee_event(db, employee, user, "Liquidación", "Liquidación final aprobada",
                            f"Procedimiento #{exit_record.id}; liquidación #{settlement.id}; cálculo #{calc.id}.",
                            current_paraguay_date(), int(calc.amount))
    core.write_audit(db, user, "aprobar_liquidacion_final", "liquidacion_final", str(settlement.id), f"Cálculo #{calc.id}; Gs. {calc.amount}")
    db.commit()
    return RedirectResponse(f"/app/final-settlements/{settlement.id}", status_code=303)

@router.post("/app/final-settlements/{settlement_id}/payment")
async def settle_payment(
    settlement_id: int,
    payment_date: date = Form(...),
    payment_amount: int = Form(...),
    payment_method: str = Form(...),
    payment_reference: str = Form(""),
    receipt: UploadFile = File(...),
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    settlement, exit_record, employee = _allowed_settlement(db, user, settlement_id,lock=True)
    if settlement.status != "Aprobada" or settlement.approved_amount is None:
        raise HTTPException(409, "Solo una liquidación aprobada puede registrarse como pagada.")
    from .final_settlement_snapshot import settlement_document
    calc=db.get(CalculationRecord,settlement.calculation_record_id)
    if not calc or calc.company_id!=settlement.company_id or calc.employee_id!=settlement.employee_id:
        raise HTTPException(409,"No existe un cálculo aprobado correspondiente.")
    try:
        settlement_document(db,calc)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    if payment_amount != settlement.approved_amount or payment_amount < 0:
        raise HTTPException(422, "El pago total debe coincidir con el importe aprobado. No se permiten pagos parciales en este flujo.")
    if payment_date > current_paraguay_date():
        raise HTTPException(422, "No se puede registrar un pago de fecha futura.")
    if not payment_method.strip() or len(payment_method) > 80 or len(payment_reference) > 180:
        raise HTTPException(422, "Indicá un medio de pago válido y una referencia de hasta 180 caracteres.")
    document = await _attach_document(
        db, employee, user, receipt, "Comprobante de liquidación final",
        f"Pago liquidación #{settlement.id} · {payment_date.isoformat()}",
    )
    db.flush()
    settlement.receipt_document_id = document.id
    settlement.payment_date = payment_date
    settlement.payment_amount = payment_amount
    settlement.payment_method = payment_method.strip()
    settlement.payment_reference = payment_reference.strip()
    settlement.paid_by = user.email
    settlement.paid_at = datetime.now(UTC)
    settlement.status = "Pagada"
    core.add_employee_event(db, employee, user, "Liquidación", "Liquidación final pagada",
                            f"Liquidación #{settlement.id}; comprobante documento #{document.id}; medio: {payment_method.strip()}.",
                            payment_date, payment_amount)
    core.write_audit(db, user, "registrar_pago_liquidacion", "liquidacion_final", str(settlement.id), f"Gs. {payment_amount}; comprobante #{document.id}")
    db.commit()
    return RedirectResponse(f"/app/final-settlements/{settlement.id}", status_code=303)


@router.get("/app/reports/liquidaciones-salarios/{record_id}/external-rectifications")
def external_rectifications_page(record_id: int, request: Request,
    user: User = Depends(core.require_roles("administrador","contador")),
    db: Session = Depends(core.get_db)):
    from .models import IntegrationBatch, ExternalSalaryRectification
    from .external_salary_rectification import eligible_case_batch, original_snapshot
    item, company, employee = core._salary_report_record(db,user,record_id)
    cases = list(db.scalars(select(ExternalSalaryRectification).where(
        ExternalSalaryRectification.company_id==company.id,
        ExternalSalaryRectification.calculation_record_id==item.id).order_by(ExternalSalaryRectification.id.desc())))
    used = {case.original_batch_id for case in cases}
    batches = [b for b in db.scalars(select(IntegrationBatch).where(
        IntegrationBatch.company_id==company.id,
        IntegrationBatch.period==item.reference_period,
        IntegrationBatch.status.in_(("Presentado","Aceptado")),
        IntegrationBatch.authority.in_(("REOP","REI"))))
        if b.id not in used and eligible_case_batch(db,b,item)]
    try:
        original=original_snapshot(item)
    except ValueError:
        original=None
    from .salary_data import APPROVED
    return core.render(request,"external_salary_rectifications.html",db,user,
        item=item,company=company,employee=employee,batches=batches,
        cases=[dict(case=x,original=json.loads(x.original_json),proposed=json.loads(x.proposed_json)) for x in cases],
        original=original if item.status in APPROVED else None,
        today=current_paraguay_date())


@router.post("/app/reports/liquidaciones-salarios/{record_id}/external-rectifications")
def create_external_rectification(record_id: int, batch_id: int=Form(...),
    gross: int=Form(...), ips_base: int=Form(...), ips_employee: int=Form(...), net: int=Form(...),
    reason: str=Form(...), acknowledgment: str=Form(...),
    user: User=Depends(core.require_roles("administrador","contador")),
    db: Session=Depends(core.get_db)):
    from .external_salary_rectification import create_case
    from sqlalchemy.exc import IntegrityError
    core._salary_report_record(db,user,record_id)
    if acknowledgment!="confirm":
        raise HTTPException(422,"Confirmá la propuesta documental.")
    try:
        case=create_case(db,item_id=record_id,batch_id=batch_id,
            allowed_company_ids=core.company_ids_for_user(db,user),
            proposed=dict(gross=gross,ips_base=ips_base,ips_employee=ips_employee,net=net),
            reason=reason,actor=user.email)
        core.write_audit(db,user,"crear_rectificacion_externa","liquidacion_salario",str(record_id),
            f"Expediente #{case.id}; {case.authority}; lote #{case.original_batch_id}. No se presenta ni sustituye el original.")
        db.commit()
    except (ValueError,IntegrityError) as exc:
        db.rollback()
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "El expediente ya existe.") from exc
    return RedirectResponse(f"/app/reports/liquidaciones-salarios/{record_id}/external-rectifications",status_code=303)


@router.post("/app/reports/liquidaciones-salarios/{record_id}/external-rectifications/{case_id}/outcome")
async def external_rectification_outcome(record_id: int, case_id: int,
    outcome: str=Form(...), reference: str=Form(...), official_date: date=Form(...),
    acknowledgment: str=Form(...), receipt: UploadFile=File(...),
    user: User=Depends(core.require_roles("administrador","contador")),
    db: Session=Depends(core.get_db)):
    from .external_salary_rectification import record_outcome
    core._salary_report_record(db,user,record_id)
    if acknowledgment!="confirm":
        raise HTTPException(422,"Confirmá la revisión del resultado externo.")
    evidence=await receipt.read(5*1024*1024+1)
    try:
        case=record_outcome(db,case_id=case_id,item_id=record_id,
            allowed_company_ids=core.company_ids_for_user(db,user),
            outcome=outcome,reference=reference,official_date=official_date,
            evidence=evidence,actor=user.email,today=current_paraguay_date())
        core.write_audit(db,user,"registrar_resultado_rectificacion_externa","liquidacion_salario",str(record_id),
            f"Expediente #{case.id}; resultado informado {case.status}; SHA256 {case.receipt_sha256}. Sin sustituir recibo original.")
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409,str(exc)) from exc
    return RedirectResponse(f"/app/reports/liquidaciones-salarios/{record_id}/external-rectifications",status_code=303)


@router.get("/app/reports/liquidaciones-salarios/{record_id}/external-rectifications/{case_id}/receipt")
def external_rectification_receipt(record_id: int, case_id: int,
    user: User=Depends(core.require_roles("administrador","contador")),
    db: Session=Depends(core.get_db)):
    from .models import ExternalSalaryRectification
    item, company, _ = core._salary_report_record(db,user,record_id)
    case=db.scalar(select(ExternalSalaryRectification).where(
        ExternalSalaryRectification.id==case_id,
        ExternalSalaryRectification.company_id==company.id,
        ExternalSalaryRectification.calculation_record_id==item.id))
    if not case or not case.receipt_bytes:
        raise HTTPException(404,"Comprobante no encontrado.")
    return StreamingResponse(io.BytesIO(case.receipt_bytes),media_type="application/pdf",
        headers={"Content-Disposition":f'attachment; filename="rectificacion-{case.id}.pdf"',
                 "X-Content-Type-Options":"nosniff","Cache-Control":"no-store"})
