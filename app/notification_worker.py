from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import select

from .database import SessionLocal, apply_session_tenant_context
from .labor_alerts import TEAM, labor_alerts, sync_labor_alerts
from .period_coverage import current_paraguay_date
from .models import Company, CompanyRequest, OfficialCertificateRecord, RequestWorkflow, Studio, User
from .official_certificates import OFFICIAL_CERTIFICATE_TYPES, official_certificate_state
from .notification_service import create_notification, dispatch_notification_outbox

logger = logging.getLogger("digit.notification_worker")
CLOSED_STATUSES = {"Resuelta", "Rechazada", "Aplicada"}


def sync_studio_reminders(today: date | None = None) -> int:
    """Refresh team inboxes without enqueueing messages for external delivery."""
    today = today or current_paraguay_date()
    # RLS permits only the trusted scheduler to enumerate active studio IDs.
    with SessionLocal() as registry:
        registry.info["is_superadmin"] = True
        apply_session_tenant_context(registry)
        studio_ids = list(registry.scalars(select(Studio.id).where(
            Studio.active.is_(True), Studio.payment_status == "Activo"
        ).order_by(Studio.id)))
    total = 0
    for studio_id in studio_ids:
        with SessionLocal() as db:
            # Scoped administrator access is required to enumerate this team's users.
            db.info.update(studio_id=studio_id, is_superadmin=False, user_role="administrador")
            apply_session_tenant_context(db)
            team = list(db.scalars(select(User).where(
                User.studio_id == studio_id, User.active.is_(True), User.role.in_(TEAM)
            ).order_by(User.id)))
            if not team:
                continue
            alerts = list(labor_alerts(db, studio_id, today))
            for user in team:
                sync_labor_alerts(db, user, today, alerts=alerts)
            db.commit()
            total += len(alerts)
    logger.info("Labor reminder sweep completed: studios=%s active_events=%s", len(studio_ids), total)
    return total


def create_due_request_notifications(today: date | None = None) -> int:
    """Create one persistent notice per recipient and request deadline across studios."""
    today = today or date.today()
    horizon = today + timedelta(days=3)
    created = 0
    with SessionLocal() as db:
        studio_ids = list(db.scalars(select(Studio.id).order_by(Studio.id)))
        for studio_id in studio_ids:
            db.info["studio_id"] = studio_id
            db.info["is_superadmin"] = False
            apply_session_tenant_context(db)
            requests = list(db.scalars(
                select(CompanyRequest)
                .join(RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
                .where(
                    RequestWorkflow.due_date.is_not(None),
                    RequestWorkflow.due_date <= horizon,
                    CompanyRequest.status.notin_(tuple(CLOSED_STATUSES)),
                )
                .order_by(RequestWorkflow.due_date, CompanyRequest.id)
            ))
            for item in requests:
                workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
                company = db.get(Company, item.company_id)
                if not workflow or not company:
                    continue
                if workflow.assigned_user_id:
                    recipients = [db.get(User, workflow.assigned_user_id)]
                else:
                    recipients = list(db.scalars(select(User).where(
                        User.studio_id == company.studio_id,
                        User.active.is_(True),
                        User.role.in_(("administrador", "contador", "auxiliar")),
                    )))
                for recipient in recipients:
                    if not recipient or not recipient.active:
                        continue
                    due_date = workflow.due_date
                    title = f"{'Plazo vencido' if due_date < today else 'Solicitud próxima a vencer'} · #{item.id}"
                    body = (
                        f"El trámite «{item.subject or item.request_type}» "
                        f"{'venció' if due_date < today else 'vence'} el {due_date.strftime('%d/%m/%Y')}."
                    )
                    _, _, was_created = create_notification(
                        db,
                        recipient=recipient,
                        event_type="solicitud_vencimiento",
                        title=title,
                        body=body,
                        target_url=f"/app/requests/{item.id}",
                        request_id=item.id,
                        dedupe_key=f"request-deadline:{item.id}:{due_date.isoformat()}:{recipient.id}",
                    )
                    created += int(was_created)
        db.commit()
    return created



def create_due_official_certificate_notifications(today: date | None = None) -> int:
    """Create idempotent reminders for official certificates nearing expiry."""
    today = today or date.today()
    horizon = today + timedelta(days=15)
    created = 0
    with SessionLocal() as db:
        studio_ids = list(db.scalars(select(Studio.id).order_by(Studio.id)))
        for studio_id in studio_ids:
            db.info["studio_id"] = studio_id
            db.info["is_superadmin"] = False
            apply_session_tenant_context(db)
            records = list(db.scalars(
                select(OfficialCertificateRecord)
                .join(Company, Company.id == OfficialCertificateRecord.company_id)
                .where(
                    Company.studio_id == studio_id,
                    OfficialCertificateRecord.status == "Emitido",
                    OfficialCertificateRecord.expiry_date.is_not(None),
                    OfficialCertificateRecord.expiry_date <= horizon,
                )
                .order_by(OfficialCertificateRecord.expiry_date, OfficialCertificateRecord.id)
            ))
            recipients = list(db.scalars(select(User).where(
                User.studio_id == studio_id,
                User.active.is_(True),
                User.role.in_(("administrador", "contador", "auxiliar")),
            ).order_by(User.id)))
            for item in records:
                state = official_certificate_state(item.status, item.expiry_date, today)
                if state not in {"Vencido", "Por vencer"}:
                    continue
                company = db.get(Company, item.company_id)
                if not company or not item.expiry_date:
                    continue
                info = OFFICIAL_CERTIFICATE_TYPES.get(item.certificate_type, {})
                label = info.get("label", "Certificado oficial")
                due_text = item.expiry_date.strftime("%d/%m/%Y")
                overdue = item.expiry_date < today
                for recipient in recipients:
                    _, _, was_created = create_notification(
                        db,
                        recipient=recipient,
                        event_type="certificado_oficial_vencimiento",
                        title=f"{'Certificado oficial vencido' if overdue else 'Certificado oficial por vencer'} · {label}",
                        body=f"{label} de {company.legal_name} {'venció' if overdue else 'vence'} el {due_text}. Revisá el original y gestioná la renovación en el portal oficial.",
                        target_url="/app/certificates/official",
                        dedupe_key=f"official-certificate:{item.id}:{item.expiry_date.isoformat()}:{recipient.id}",
                    )
                    created += int(was_created)
        db.commit()
    return created

def main() -> None:
    logging.basicConfig(level=logging.INFO)
    created = create_due_request_notifications()
    certificate_created = create_due_official_certificate_notifications()
    sync_studio_reminders()
    delivered = dispatch_notification_outbox()
    logger.info(
        "Notification sweep done: requests=%s official_certificates=%s deliveries=%s",
        created, certificate_created, delivered,
    )


if __name__ == "__main__":
    main()
