"""Read-only assistance for the signed-in workspace. No synthetic alerts or external prompts."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import main as core
from .compliance_deadlines import projected
from .compliance_service import OFFICIAL_PORTALS, PENDING_COMPLIANCE_STATUSES
from .labor_alerts import MANAGED, MILESTONES, REVIEW, TEAM, anniversary_alerts, notification_scope
from .labor_operation_service import OPERATION_LABELS
from .models import (CalculationRecord, Company, CompanyRequest, ComplianceEvent, Document, Employee, EmployeeExit,
                     IntegrationBatch, LaborDeadline, LaborOperation, MedicalExam, Notification, Payroll,
                     RequestAttachment, RequestComment, RequestWorkflow,
                     User, Vacation)
from .monthly_dashboard import build_monthly_dashboard, period_bounds
from .period_coverage import TZ_PARAGUAY

ROLES = (*TEAM, "empresa", "abogado")
OPEN = ("Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada")
router = APIRouter(prefix="/app/victoria")
Reader = Annotated[User, Depends(core.require_user)]
Database = Annotated[Session, Depends(core.get_db)]


def enabled(user):
    return bool(user and user.id and user.active and user.role in ROLES and user.studio_id
                and (user.role != "empresa" or user.company_id))


core.templates.env.globals["victoria_enabled"] = enabled


def _url(path, **args):
    query = urlencode({key: val for key, val in args.items() if val is not None})
    return path + ("?" + query if query else "")


def _scope(db, user, company_id=None, employee_id=None):
    if not enabled(user):
        raise HTTPException(403, "Esta cuenta no tiene acceso a VICTORIA.")
    ids = core.company_ids_for_user(db, user)
    worker = None
    if employee_id is not None:
        if user.role not in TEAM:
            raise HTTPException(404)
        worker = db.execute(select(Employee.id, Employee.company_id, Employee.full_name, Employee.status)
                            .where(Employee.id == employee_id, Employee.company_id.in_(ids))).first()
        if not worker or (company_id is not None and company_id != worker.company_id):
            raise HTTPException(404)
        company_id = worker.company_id
    companies = {r.id: dict(id=r.id, name=r.legal_name, code=r.legacy_code or r.company_code)
                 for r in db.execute(select(Company.id, Company.legal_name, Company.legacy_code, Company.company_code)
                    .where(Company.studio_id == user.studio_id, Company.id.in_(ids), Company.status == "Activa")
                    .order_by(Company.legal_name, Company.id))}
    if company_id is not None and company_id not in companies:
        raise HTTPException(404)
    if user.role == "empresa":
        if user.company_id not in companies:
            raise HTTPException(403)
        company_id = user.company_id
    return companies, [company_id] if company_id else list(companies), company_id, worker


def _requests(user, ids):
    query = select(CompanyRequest.id.label("rid"), CompanyRequest.company_id.label("cid"),
                   CompanyRequest.status, CompanyRequest.request_type, CompanyRequest.priority,
                   CompanyRequest.created_at, CompanyRequest.resolved_at)
    if user.role != "empresa":
        query = query.add_columns(RequestWorkflow.due_date).outerjoin(
            RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
    if user.role == "abogado":
        query = query.where(RequestWorkflow.assigned_user_id == user.id)
    return query.where(CompanyRequest.company_id.in_(ids)).subquery()


def _activity(user, requests, today):
    """Select only recent visible activity identifiers. Never expose a body or file name."""
    def visible(model):
        stmt = select(model.request_id.label("rid"), model.id.label("item")).where(
            model.request_id.in_(select(requests.c.rid)),
            model.created_at >= _start(today - timedelta(days=6)), model.created_at < _start(today + timedelta(days=1)))
        if model is RequestComment and user.role == "empresa":
            stmt = stmt.where(RequestComment.visibility == "Empresa")
        return stmt
    return visible(RequestComment).union_all(visible(RequestAttachment)).subquery()


def _inbox(db, user, requests, single):
    # Do not surface a saved message, arbitrary target or out-of-scope request from the inbox.
    scope = [*notification_scope(user), Notification.read_at.is_(None), Notification.event_type.notin_(MANAGED)]
    if user.role == "empresa":
        scope.append(Notification.event_type != "nota_interna")
    related = Notification.related_request_id.in_(select(requests.c.rid))
    scope.append(related if single or user.role not in TEAM else
                 or_(Notification.related_request_id.is_(None), related))
    return db.execute(select(func.count(Notification.id), func.max(Notification.id)).where(*scope)).one()


def _response(user, today, **data):
    return JSONResponse(dict(owner=f"{user.studio_id}:{user.id}:{user.role}:{user.company_id or 0}",
                             today=today.isoformat(), **data),
                        headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})


def _start(day):
    return datetime.combine(day, time.min, TZ_PARAGUAY).astimezone(UTC).replace(tzinfo=None)


def _recent(stamp, today):
    if not stamp:
        return False
    if stamp.tzinfo:
        stamp = stamp.astimezone(UTC).replace(tzinfo=None)
    return _start(today - timedelta(days=6)) <= stamp < _start(today + timedelta(days=1))


def _vacations(ids, horizon, today):
    active_exit = select(EmployeeExit.id).where(EmployeeExit.employee_id == Employee.id,
        EmployeeExit.company_id == Employee.company_id, EmployeeExit.status != "Cancelado",
        EmployeeExit.effective_date <= Vacation.start_date).correlate(Employee, Vacation).exists()
    return (select(Vacation.id, Vacation.start_date, Vacation.status, Vacation.created_at, Employee.company_id, Employee.id.label("eid"),
                   Employee.full_name).join(Employee, Employee.id == Vacation.employee_id)
            .where(Employee.company_id.in_(ids), Employee.status == "Activo", Employee.admission_date <= today,
                   Vacation.status.in_(("Pendiente", "Aprobada")), Vacation.start_date <= horizon,
                   Vacation.end_date >= today, Vacation.end_date >= Vacation.start_date, ~active_exit,
                   or_(Employee.termination_date.is_(None), Employee.termination_date >= Vacation.start_date)))


@router.get("/pulso")
def pulse(user: Reader, db: Database):
    """Cheap change detector, separate from the detailed monthly review and inbox synchronization."""
    companies, ids, _, _ = _scope(db, user)
    today = core.current_paraguay_date()
    rq = _requests(user, ids)
    inbox, newest = _inbox(db, user, rq, False)
    rows = db.execute(select(rq.c.status, func.count(), func.max(rq.c.rid))
                      .group_by(rq.c.status).order_by(rq.c.status)).all()
    needs = sum(n for status, n, _ in rows if status == "Falta información")
    stamp = [today, list(companies), inbox, newest, [tuple(r) for r in rows]]
    changes = _activity(user, rq, today)
    stamp.append(tuple(db.execute(select(func.count(changes.c.rid), func.max(changes.c.item))).one()))
    urgent = needs
    if user.role != "empresa":
        due = db.execute(select(func.count(), func.min(rq.c.due_date), func.max(rq.c.rid)).where(
            rq.c.status.in_(OPEN), rq.c.due_date <= today, rq.c.status != "Falta información")).one()
        urgent += due[0]
        stamp.append(tuple(due))
    if user.role != "abogado":
        d = LaborDeadline
        agenda = db.execute(select(func.count(), func.min(d.due_date), func.max(d.id)).where(
            d.company_id.in_(ids), d.status == "Pendiente", d.due_date <= today)).one()
        urgent += agenda[0]
        stamp.append(tuple(agenda))
        upcoming = db.execute(select(func.count(), func.min(d.due_date), func.max(d.id)).where(
            d.company_id.in_(ids), d.status == "Pendiente", d.due_date > today,
            d.due_date <= today + timedelta(days=7))).one()
        stamp.append(tuple(upcoming))
        stamp.append(db.scalar(select(func.max(Document.id)).where(Document.company_id.in_(ids))))
    if ids and user.role in TEAM:
        e = ComplianceEvent
        flags = db.execute(select(e.status, func.count(), func.max(e.id), func.min(e.due_date)).where(
            e.company_id.in_(ids), e.authority.in_(tuple(OFFICIAL_PORTALS)),
            e.status.in_(PENDING_COMPLIANCE_STATUSES)).group_by(e.status).order_by(e.status)).all()
        urgent += sum(n for status, n, _, _ in flags if status in ("Observado", "Rechazado"))
        stamp.append([tuple(r) for r in flags])
        # Keep the background poll off historical payrolls. Opening the panel always reads the selected month.
        first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        period = first.strftime("%Y-%m")
        for model, relevant in (
            (LaborOperation, or_(LaborOperation.effective_date >= first, LaborOperation.end_date >= first)),
            (CalculationRecord, CalculationRecord.reference_period >= period),
            (Payroll, Payroll.period >= period), (IntegrationBatch, IntegrationBatch.period >= period),
            (EmployeeExit, EmployeeExit.status == "Programado"),
        ):
            stamp.append([tuple(r) for r in db.execute(select(model.status, func.max(model.id), func.count())
                .where(model.company_id.in_(ids), relevant).group_by(model.status).order_by(model.status))])
        soon = _vacations(ids, today + timedelta(days=7), today).subquery()
        stamp.append([tuple(r) for r in db.execute(select(soon.c.status, func.count(), func.max(soon.c.id),
                     func.min(soon.c.start_date)).group_by(soon.c.status).order_by(soon.c.status))])
        stamp.append(db.scalar(select(func.max(Employee.updated_at)).where(Employee.company_id.in_(ids))))
        if user.role in ("administrador", "contador"):
            stamp.append(db.scalar(select(func.max(MedicalExam.updated_at)).where(MedicalExam.company_id.in_(ids))))
    revision = hashlib.sha256(json.dumps(stamp, default=str).encode()).hexdigest()[:24]
    return _response(user, today, revision=revision, attention=urgent, unread=inbox)


def _priority(due, today):
    return 0 if due and due <= today else 1 if due and due <= today + timedelta(days=7) else 2


def _common(db, user, ids, today, add, single):
    rq = _requests(user, ids)
    horizon = today + timedelta(days=7)
    inbox, _ = _inbox(db, user, rq, single)
    if inbox:
        add("avisos", None, "Mensajes sin leer", f"Tenés {inbox} en tu bandeja. Revisá las respuestas pendientes.",
            "/app/notifications?filter_value=unread", 1, recent=True, action="Abrir bandeja")
    activity = _activity(user, rq, today)
    changes = select(activity.c.rid).distinct().subquery()
    recent_response = changes.c.rid.is_not(None)
    query = (select(rq, recent_response.label("changed")).outerjoin(changes, changes.c.rid == rq.c.rid)
             .where(or_(rq.c.status.in_(OPEN), recent_response, rq.c.resolved_at >= _start(today - timedelta(days=6))))
             .order_by(rq.c.rid.desc()))
    for row in db.execute(query):
        opened = row.status in OPEN
        due = getattr(row, "due_date", None) if opened else None
        missing = row.status == "Falta información"
        text = ("Completá los datos pedidos por el estudio." if user.role == "empresa" else
                "Revisá qué información falta y la última respuesta.") if missing else (
                "Consultá la respuesta en el expediente." if not opened else
                "Revisá la conversación y los adjuntos del trámite.")
        if row.changed:
            text = "Hay comentarios o adjuntos recientes. " + text
        priority = 0 if missing else min(_priority(due, today), 1 if opened and row.priority in ("Alta", "Urgente") else 2)
        add("solicitudes", row.cid, f"{row.request_type} · #{row.rid}", f"{row.status}. {text}",
            f"/app/requests/{row.rid}", priority, due=due, recent=row.changed or _recent(row.resolved_at or row.created_at, today),
            action="Ver solicitud", pending=opened)
    if user.role == "abogado":
        return
    d = LaborDeadline
    for row in db.execute(select(d.id, d.company_id, d.title, d.due_date, d.created_at).where(
            d.company_id.in_(ids), d.status == "Pendiente", d.due_date <= horizon)):
        add("agenda", row.company_id, row.title, "Tarea pendiente en la agenda laboral.",
            f"/app/calendar?company_id={row.company_id}#vencimiento-{row.id}", _priority(row.due_date, today),
            due=row.due_date, recent=_recent(row.created_at, today), action="Ver tarea")
    for cid, count in db.execute(select(Document.company_id, func.count()).where(
            Document.company_id.in_(ids), Document.created_at >= _start(today - timedelta(days=6)),
            Document.created_at < _start(today + timedelta(days=1))).group_by(Document.company_id)):
        add("documentos", cid, "Archivo actualizado", f"Se incorporaron {count} documentos en los últimos 7 días." if count > 1 else
            "Se incorporó un documento en los últimos 7 días.",
            f"/app/documents?company_id={cid}", 2, recent=True, pending=False, action="Abrir archivo")


def _communications(db, ids, today, add):
    # Keep estimated dates distinct from explicit deadlines. A missing date never means overdue.
    e = ComplianceEvent
    groups = defaultdict(Counter)
    new_ids = set(db.scalars(select(e.id).where(e.company_id.in_(ids),
                  e.status.in_(PENDING_COMPLIANCE_STATUSES), e.created_at >= _start(today - timedelta(days=6)),
                  e.created_at < _start(today + timedelta(days=1)))))
    recent = set()
    for row, estimate in projected(db, e.company_id.in_(ids), e.authority.in_(tuple(OFFICIAL_PORTALS)),
                                   e.status.in_(PENDING_COMPLIANCE_STATUSES)):
        issue = row.status in ("Observado", "Rechazado")
        date_type = "manual" if row.due_date else "estimada" if estimate.due else "pendiente"
        key = (row.company_id, row.authority, issue, date_type, estimate.due)
        groups[key][row.event_type] += 1
        if row.id in new_ids:
            recent.add(key)
    for (cid, authority, issue, date_type, due), types in groups.items():
        total = sum(types.values())
        label = "con observaciones o rechazo" if issue else "por revisar"
        detail = ", ".join(f"{key} ({types[key]})" for key in sorted(types)[:3])
        if len(types) > 3:
            detail += " y otros movimientos"
        note = "Confirmá el plazo en el portal." if not due else (
            "Fecha estimada por Digit. Verificá el plazo." if date_type == "estimada" else "Fecha cargada en Digit.")
        add("cumplimiento", cid, f"{authority} · {total} {label}", f"{detail}. {note}",
            _url("/app/compliance", company_id=cid, authority=authority),
            0 if issue else _priority(due, today) if due else 1, due=due,
            action="Revisar " + authority, estimated=date_type == "estimada",
            recent=(cid, authority, issue, date_type, due) in recent)


def _people(db, user, ids, today, add):
    horizon = today + timedelta(days=7)
    for v in db.execute(_vacations(ids, horizon, today)):
        if v.status == "Aprobada" and v.start_date < today:
            continue
        pending = v.status == "Pendiente"
        add("vacaciones", v.company_id, v.full_name,
            "Vacaciones pendientes de aprobación. Revisá las fechas y la cobertura." if pending else
            "Inicio de vacaciones aprobadas. Verificá la imputación del pago.",
            _url("/app/vacations", company_id=v.company_id, employee_id=v.eid),
            _priority(v.start_date, today), due=v.start_date, action="Ver vacaciones", recent=_recent(v.created_at, today))
    # Reuse the inbox rules for rehires, seniority and scheduled exits.
    milestones = list(anniversary_alerts(db, user.studio_id, today, company_ids=ids))
    if milestones:
        employee_ids = [int(a.source) for a in milestones]
        owners = dict(db.execute(select(Employee.id, Employee.company_id).where(
            Employee.company_id.in_(ids), Employee.id.in_(employee_ids))).all())
        for alert in milestones:
            cid = owners.get(int(alert.source))
            if not cid:
                continue
            title = "Revisar antigüedad" if alert.kind == REVIEW else (
                "5 años de antigüedad" if alert.kind == MILESTONES[5] else "10 años de antigüedad")
            add("legajos", cid, title, alert.title + " · " + alert.body, alert.url,
                _priority(alert.due, today) if alert.due else 1, due=alert.due, action="Ver legajo")
    for cid, n in db.execute(select(Employee.company_id, func.count()).where(
            Employee.company_id.in_(ids), Employee.status == "Activo", Employee.admission_date <= today,
            or_(func.trim(Employee.document_number) == "", func.trim(Employee.full_name) == "",
                func.trim(Employee.position) == "")).group_by(Employee.company_id)):
        add("legajos", cid, "Fichas incompletas", f"Revisá {n} fichas con nombre, documento o cargo sin completar.",
            f"/app/employees?company_id={cid}", 2, action="Revisar fichas")
    for row in db.execute(select(EmployeeExit.id, EmployeeExit.company_id, EmployeeExit.effective_date, EmployeeExit.updated_at).where(
            EmployeeExit.company_id.in_(ids), EmployeeExit.status == "Programado", EmployeeExit.effective_date <= horizon)):
        add("egresos", row.company_id, f"Egreso programado #{row.id}", "Verificá la fecha y el estado del trámite.",
            f"/app/reports/liquidacion-haberes?company_id={row.company_id}", _priority(row.effective_date, today),
            due=row.effective_date, action="Ver egresos", recent=_recent(row.updated_at, today))
    if user.role in ("administrador", "contador"):
        # Only a count of latest expiry dates. Never return medical results, names or notes.
        last_exam = (select(MedicalExam.company_id.label("cid"), MedicalExam.employee_id,
                            func.max(MedicalExam.expires_on).label("expires"))
                     .join(Employee, (Employee.id == MedicalExam.employee_id) & (Employee.company_id == MedicalExam.company_id))
                     .where(MedicalExam.company_id.in_(ids), Employee.status == "Activo")
                     .group_by(MedicalExam.company_id, MedicalExam.employee_id).subquery())
        for cid, expires, count in db.execute(select(last_exam.c.cid, last_exam.c.expires, func.count())
                .where(last_exam.c.expires <= horizon).group_by(last_exam.c.cid, last_exam.c.expires)):
            add("examenes", cid, "Vigencia de exámenes", f"Fichas con esa fecha de vencimiento: {count}.",
                "/app/medical-exams?sort=expires_on", _priority(expires, today), due=expires, action="Ver vencimientos")


def _month(db, ids, period, today, add):
    # Use the dashboard's exact coverage and reconciliation rules, including multiple employment periods.
    work = build_monthly_dashboard(db, ids, period, today, ())
    for row in work["rows"]:
        cid = row["id"]
        salary = _url("/app/salarios/automatizar", company_id=cid, period=period)
        payroll = f"/app/payrolls/{row['payroll_id']}" if row["payroll_id"] else salary
        if row["issues"]:
            add("salarios", cid, "Diferencias de nómina",
                f'{period} · Hay {row["issues"]} diferencias entre los conceptos y los totales. Revisá antes de cerrar.',
                payroll, 0, action="Ver nómina")
        if row["missing"] or row["review"]:
            detail = (f'{row["complete"]} de {row["expected"]} con respaldo interno. '
                      f'Sin registro: {row["missing"]}. Por revisar: {row["review"]}.')
            if row["mixed_pending"]:
                detail += f' Varios vínculos por conciliar: {row["mixed_pending"]}.'
            add("salarios", cid, f"Salarios de {period}", detail, payroll, 1 if period < today.strftime("%Y-%m") else 2,
                action="Revisar nómina" if row["payroll_id"] else "Preparar salarios")
        elif row["payroll_status"] == "Borrador":
            add("salarios", cid, "Nómina en borrador", f"{period} · Controlá los importes antes de cerrar.",
                payroll, 1, action="Abrir nómina")
        if row["unpaid"]:
            add("egresos", cid, "Liquidaciones finales", f'{row["unpaid"]} sin pago registrado al corte de {period}.',
                f"/app/reports/liquidacion-haberes?company_id={cid}", 1, action="Revisar liquidaciones")
        if row["rejected"] or row["reop_progress"]["corrections"]:
            add("cumplimiento", cid, "Lotes REOP / REI por corregir",
                f'{period} · Rechazados: {row["rejected"]}. Con correcciones REOP: {row["reop_progress"]["corrections"]}.',
                f"/app/compliance?company_id={cid}&tab=batches", 0, action="Ver lotes")
    op = LaborOperation
    first, cutoff = period_bounds(period, today)
    for cid, kind, count, created in db.execute(select(op.company_id, op.operation_type, func.count(), func.max(op.created_at)).where(
            op.company_id.in_(ids), op.effective_date <= cutoff,
            or_(op.effective_date >= first, op.end_date >= first), op.status.in_(("Registrado", "Pendiente", "Borrador")),
            op.operation_type.in_(tuple(OPERATION_LABELS))).group_by(op.company_id, op.operation_type)):
        add("movimientos", cid, OPERATION_LABELS[kind], f"{period} · Hay {count} registros pendientes de revisión.",
            _url("/app/calculation-operations", company_id=cid, tipo=kind), 1, action="Ver movimientos", recent=_recent(created, today))
    return {key: work["totals"][key] for key in ("missing", "review", "complete", "expected")}


@router.get("/resumen")
def summary(user: Reader, db: Database, company_id: int | None = None, employee_id: int | None = None,
            period: str = ""):
    companies, ids, company_id, worker = _scope(db, user, company_id, employee_id)
    today = core.current_paraguay_date()
    period = period or today.strftime("%Y-%m")
    try:
        period_bounds(period, today)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    cards = []

    def add(topic, cid, title, reason, href, priority, *, action, due=None, recent=False,
            pending=True, estimated=False):
        cards.append(dict(topic=topic, company=cid, title=title, reason=reason, href=href,
                          priority=priority, due=due.isoformat() if due else None,
                          days=(due-today).days if due else None, action=action, recent=recent,
                          pending=pending, estimated=estimated))

    _common(db, user, ids, today, add, bool(company_id))
    coverage = None
    if user.role in TEAM and ids:
        _communications(db, ids, today, add)
        _people(db, user, ids, today, add)
        coverage = _month(db, ids, period, today, add)
    cards.sort(key=lambda r: (r["priority"], r["due"] or "9999", not r["recent"], r["title"], r["href"]))
    # Bound each topic independently so a large backlog cannot hide another module.
    sizes = Counter()
    visible = []
    for card in cards:
        sizes[card["topic"]] += 1
        if sizes[card["topic"]] <= 120:
            visible.append(card)
    return _response(user, today, companies=list(companies.values()), company=company_id, period=period,
                     employee=dict(id=worker.id, name=worker.full_name) if worker else None,
                     cards=visible, total=len(cards), critical=sum(r["priority"] == 0 for r in cards),
                     limited=len(cards) > len(visible), coverage=coverage)


core.app.include_router(router)
