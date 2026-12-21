"""Dated, internal reminders. No email, changes to payroll or official filings."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .compliance_deadlines import projected
from .compliance_service import OFFICIAL_PORTALS, PENDING_COMPLIANCE_STATUSES
from .labor_calculator import anniversary
from .models import (
    Company, ComplianceEvent, Employee, EmployeeExit, EmploymentPeriod,
    LaborDeadline, Notification, User, Vacation,
)
from .period_coverage import TZ_PARAGUAY

TEAM = ("administrador", "contador", "auxiliar")
MILESTONES = {5: "antiguedad_5", 10: "antiguedad_10"}
REVIEW = "antiguedad_revisar"
AGENDA = "agenda_laboral"
LEAVE = "vacaciones_inicio"
COMPLIANCE = "comunicaciones_pendientes"
MANAGED = (*MILESTONES.values(), REVIEW, AGENDA, LEAVE, COMPLIANCE)


def local_day(stamp: datetime) -> date:
    # Notification timestamps are stored in UTC, including naive SQLite values.
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(TZ_PARAGUAY).date()


@dataclass(frozen=True)
class Alert:
    kind: str
    source: str
    due: date | None
    title: str
    body: str
    url: str

    def key(self, user: User) -> str:
        # The date prefix also orders active alerts chronologically in the inbox.
        return f"labor:{self.due or date.max}:{user.studio_id}:{user.id}:{self.kind}:{self.source}"

    def remind_again(self, read_at: datetime, today: date) -> bool:
        if not self.due:
            return False
        last_read = local_day(read_at)
        # A missed sweep catches up once, never once per missed warning.
        offsets = (30, 7, 0) if self.kind in MILESTONES.values() else (0, -1)
        return any(last_read < self.due - timedelta(days=n) <= today for n in offsets)


def _period_start(admission, periods):
    if not periods:
        return admission
    current = [p for p in periods if p.status == "Vigente"]
    if len(current) != 1 or current[0].admission_date != admission:
        return None
    if any(p.status == "Cerrado" and p.termination_date >= admission for p in periods):
        return None
    # Do not restart or accumulate seniority on an unreviewed rehire.
    return current[0].seniority_from


def _active_scope(studio_id):
    return (
        Company.studio_id == studio_id, Company.status == "Activa",
        Employee.status == "Activo",
    )


def _exits(studio_id):
    # Prior exits on the same legajo do not close the new relationship.
    return (
        select(EmployeeExit.employee_id, func.min(EmployeeExit.effective_date).label("ends"))
        .join(Employee, Employee.id == EmployeeExit.employee_id)
        .join(Company, Company.id == Employee.company_id)
        .where(*_active_scope(studio_id), EmployeeExit.company_id == Employee.company_id,
               EmployeeExit.status.in_(("Programado", "Efectivo")),
               EmployeeExit.effective_date >= Employee.admission_date)
        .group_by(EmployeeExit.employee_id).subquery()
    )


def _employed_through(ends, day):
    return (
        or_(Employee.termination_date.is_(None), Employee.termination_date >= day),
        or_(ends.is_(None), ends >= day),
    )


def anniversary_alerts(db: Session, studio_id: int, today: date, *, company_ids=None,
                       employee_id=None, calendar=False, extended=True):
    """One projection for both the six-month inbox and the 60-day general calendar."""
    scope = [*_active_scope(studio_id), Employee.admission_date <= today]
    if company_ids is not None:
        scope.append(Employee.company_id.in_(company_ids))
    if employee_id is not None:
        scope.append(Employee.id == employee_id)
    periods = defaultdict(list)
    if extended:
        for p in db.execute(
            select(EmploymentPeriod.employee_id, EmploymentPeriod.admission_date, EmploymentPeriod.status,
                   EmploymentPeriod.termination_date, EmploymentPeriod.seniority_from)
            .join(Employee, Employee.id == EmploymentPeriod.employee_id)
            .join(Company, Company.id == Employee.company_id).where(*scope)
        ):
            periods[p.employee_id].append(p)

    if not calendar:
        # Skip unrelated cohorts in SQL. Rehires may have an earlier recognized date.
        scope.append(or_(
            *(Employee.admission_date.between(date(today.year - years, 1, 1),
                                             date(today.year - years + 1, 12, 31))
              for years in MILESTONES),
            select(EmploymentPeriod.id).where(EmploymentPeriod.employee_id == Employee.id).exists(),
        ))
    exits = _exits(studio_id)
    workers = db.execute(
        select(Employee.id, Employee.full_name, Employee.employee_code, Employee.admission_date,
               Employee.termination_date, Company.legal_name, exits.c.ends)
        .join(Company, Company.id == Employee.company_id)
        .outerjoin(exits, exits.c.employee_id == Employee.id)
        .where(*scope, *_employed_through(exits.c.ends, today))
    )
    for row in workers:
        start = _period_start(row.admission_date, periods.get(row.id)) if extended else row.admission_date
        url = f"/app/employees/{row.id}"
        company = row.legal_name
        if row.employee_code is not None:
            company += f" · Legajo {row.employee_code}"
        if not start or start > row.admission_date:
            if not calendar:
                yield Alert(REVIEW, str(row.id), None, row.full_name,
                            f"{company} · Verificá los períodos y la fecha de antigüedad reconocida.",
                            url + "#employment-periods")
            continue
        years = max(1, today.year - start.year)
        due = anniversary(start, years)
        if due < today:
            years += 1
            due = anniversary(start, years)
        if any(end and end < due for end in (row.ends, row.termination_date)):
            continue
        if extended and years in MILESTONES:
            if today < anniversary(due, months=-6):
                continue
        elif not calendar or due > today + timedelta(days=60):
            continue

        basis = "Antigüedad reconocida desde el" if start != row.admission_date else "Ingreso el"
        body = f"{company} · {basis} {start:%d/%m/%Y}"
        if calendar:
            label = f"{years} años de antigüedad" if extended and years in MILESTONES else "Aniversario laboral"
            yield dict(date=due, type=label, title=row.full_name, detail=body, employee_id=row.id)
        else:
            yield Alert(MILESTONES[years], str(row.id), due, row.full_name, body, url)


def labor_alerts(db: Session, studio_id: int, today: date):
    yield from anniversary_alerts(db, studio_id, today)
    scope = (Company.studio_id == studio_id, Company.status == "Activa")
    horizon = today + timedelta(days=7)
    for row in db.execute(
        select(LaborDeadline.id, LaborDeadline.company_id, LaborDeadline.title, LaborDeadline.due_date,
               LaborDeadline.deadline_type, Company.legal_name)
        .join(Company, Company.id == LaborDeadline.company_id)
        .where(*scope, LaborDeadline.status == "Pendiente", LaborDeadline.due_date <= horizon)
    ):
        yield Alert(AGENDA, str(row.id), row.due_date, row.title, f"{row.legal_name} · {row.deadline_type}",
                    f"/app/calendar?company_id={row.company_id}#vencimiento-{row.id}")

    exits = _exits(studio_id)
    for row in db.execute(
        select(Vacation.id, Vacation.start_date, Vacation.end_date, Vacation.employee_id,
               Employee.full_name, Employee.company_id, Company.legal_name)
        .join(Employee, Employee.id == Vacation.employee_id)
        .join(Company, Company.id == Employee.company_id)
        .outerjoin(exits, exits.c.employee_id == Employee.id)
        .where(*_active_scope(studio_id), Employee.admission_date <= today, Vacation.status == "Aprobada",
               Vacation.start_date.between(today, horizon), Vacation.end_date >= Vacation.start_date,
               *_employed_through(exits.c.ends, Vacation.start_date))
    ):
        yield Alert(LEAVE, str(row.id), row.start_date, row.full_name,
                    f"{row.legal_name} · Vacaciones aprobadas hasta el {row.end_date:%d/%m/%Y}",
                    f"/app/vacations?company_id={row.company_id}&employee_id={row.employee_id}")

    # One alert per company and portal. Unknown deadlines get their own count
    # without treating a missing date as a legal delinquency.
    groups = {}
    for event, estimated in projected(
        db, *scope, ComplianceEvent.authority.in_(tuple(OFFICIAL_PORTALS)),
        ComplianceEvent.status.in_(PENDING_COMPLIANCE_STATUSES),
    ):
        due = estimated.due
        if due and due > horizon:
            continue
        key = (event.company_id, event.authority)
        group = groups.setdefault(key, dict(name=event.legal_name, first=None, late=0, soon=0, review=0))
        if due is None:
            group["review"] += 1
        else:
            group["first"] = min(group["first"] or due, due)
            group["late" if due < today else "soon"] += 1
    for (company_id, portal), group in groups.items():
        total = group["late"] + group["soon"] + group["review"]
        noun = "comunicación pendiente" if total == 1 else "comunicaciones pendientes"
        parts = [f"{portal} · {total} {noun}"]
        if group["late"]:
            parts.append(f"{group['late']} con fecha prevista superada")
        if group["soon"]:
            parts.append(f"{group['soon']} entre hoy y los próximos 7 días")
        if group["review"]:
            parts.append(f"{group['review']} con fecha por confirmar")
        yield Alert(COMPLIANCE, f"{company_id}:{portal}", group["first"], group["name"], " · ".join(parts),
                    f"/app/compliance?company_id={company_id}&authority={portal}&status=Alertas")


def notification_scope(user):
    conditions = [Notification.recipient_user_id == user.id, Notification.studio_id == user.studio_id]
    if user.role not in TEAM or not user.active or not user.studio_id:
        conditions.append(Notification.event_type.notin_(MANAGED))
    return conditions


def sync_labor_alerts(db: Session, user: User, today: date, *, alerts=None):
    """Reconcile only our current in-app reminders. Caller owns the transaction."""
    if user.role not in TEAM or not user.active or not user.studio_id:
        return {}
    if alerts is None:
        alerts = labor_alerts(db, user.studio_id, today)
    wanted = {alert.key(user): alert for alert in alerts}
    current = db.scalars(
        select(Notification).where(*notification_scope(user), Notification.event_type.in_(MANAGED),
                                   Notification.dedupe_key.startswith("labor:"))
        .order_by(Notification.id).with_for_update()
    )
    missing = dict(wanted)
    for item in current:
        alert = missing.pop(item.dedupe_key, None)
        if not alert:
            # Withdraw only generated reminders for resolved or corrected sources.
            db.delete(item)
            continue
        group_changed = alert.kind == COMPLIANCE and item.body != alert.body
        if item.read_at and (group_changed or alert.remind_again(item.read_at, today)):
            item.read_at = None
        item.title, item.body, item.target_url = alert.title, alert.body, alert.url

    if missing:
        # The web process and the hourly job may see the same new event at once.
        insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        statement = insert(Notification.__table__).on_conflict_do_nothing(index_elements=["dedupe_key"])
        db.execute(statement, [
            dict(studio_id=user.studio_id, recipient_user_id=user.id, dedupe_key=key,
                 event_type=a.kind, title=a.title, body=a.body, target_url=a.url)
            for key, a in missing.items()
        ])
    db.flush()
    return wanted
