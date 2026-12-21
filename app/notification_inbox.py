"""Filters and presentation for the authenticated notification center."""
from datetime import timedelta

from sqlalchemy import case, func, or_, select

from .labor_alerts import (
    AGENDA, COMPLIANCE, LEAVE, MANAGED, MILESTONES, REVIEW, TEAM, notification_scope,
)
from .labor_calculator import anniversary
from .models import Notification
from .pagination import Pagination, normalize_page_size

TOPICS = {
    "5": (MILESTONES[5], "5 años", "Abrir ficha"),
    "10": (MILESTONES[10], "10 años", "Abrir ficha"),
    "revision": (REVIEW, "Revisar antigüedad", "Ver períodos"),
    "agenda": (AGENDA, "Agenda", "Ver tarea"),
    "vacaciones": (LEAVE, "Vacaciones", "Ver vacaciones"),
    "comunicaciones": (COMPLIANCE, "REOP / REI", "Ver pendientes"),
}
LABELS = {kind: (label, action) for kind, label, action in TOPICS.values()}


def _timing(alert, today):
    if not alert.due:
        return ("Revisión pendiente", "review")
    if alert.kind in MILESTONES.values() and today == anniversary(alert.due, months=-6):
        return ("En 6 meses", "later")
    days = (alert.due - today).days
    if days < 0:
        return ("Venció ayer" if days == -1 else f"Venció hace {-days} días", "late")
    if days == 0:
        return ("Hoy", "now")
    return ("Mañana" if days == 1 else f"En {days} días", "soon" if days <= 7 else "later")


def inbox_context(db, user, alerts, today, *, filter_value, topic, q, page, page_size):
    scope = notification_scope(user)
    team = user.role in TEAM and user.studio_id is not None
    if not team or topic not in (*TOPICS, "otros"):
        topic = ""
    if filter_value not in {"all", "read", "unread"}:
        filter_value = "all"
    unread = Notification.read_at.is_(None)
    unread_count = db.scalar(select(func.count(Notification.id)).where(*scope, unread)) or 0
    if filter_value != "all":
        scope.append(unread if filter_value == "unread" else ~unread)
    q = q.strip()[:120]
    if q:
        scope.append(or_(Notification.title.icontains(q, autoescape=True),
                         Notification.body.icontains(q, autoescape=True)))
    counts = dict(db.execute(
        select(Notification.event_type, func.count()).where(*scope).group_by(Notification.event_type)
    ).all())
    totals = {"": sum(counts.values())}
    if team:
        totals.update({code: counts.get(kind, 0) for code, (kind, _, _) in TOPICS.items()})
        totals["otros"] = sum(n for kind, n in counts.items() if kind not in MANAGED)
    if topic == "otros":
        scope.append(Notification.event_type.notin_(MANAGED))
    elif topic:
        scope.append(Notification.event_type == TOPICS[topic][0])
    pager = Pagination("/app/notifications", totals[topic], page, normalize_page_size(page_size, 25),
                       dict(filter_value=filter_value, topic=topic, q=q))
    # Today's and imminent events first, then unresolved deadlines, other messages
    # and finally the long-range alerts. Read items remain available in their tab.
    key = Notification.dedupe_key
    urgent_end = today + timedelta(days=8)
    priority = case(
        (Notification.event_type.notin_(MANAGED), 3),
        (Notification.event_type == REVIEW, 3),
        (key.startswith(f"labor:{today}:"), 0),
        (key < f"labor:{today}:", 2),
        (key < f"labor:{urgent_end}:", 1),
        else_=4,
    )
    items = list(db.scalars(
        select(Notification).where(*scope)
        .order_by(unread.desc(), priority, case((Notification.event_type.in_(MANAGED), key), else_=""),
                  Notification.created_at.desc(), Notification.id.desc())
        .limit(pager.page_size).offset(pager.offset)
    ))
    detail = {}
    for item in items:
        alert = alerts.get(item.dedupe_key)
        if alert:
            label, action = LABELS[alert.kind]
            if alert.kind in MILESTONES.values():
                label += " de antigüedad"
            elif alert.kind == COMPLIANCE and not alert.due:
                label = "REOP / REI · Revisar fecha"
            elif alert.kind == COMPLIANCE:
                label = "REOP / REI · Fecha más próxima" if alert.due >= today else "REOP / REI · Primer vencimiento"
            when, tone = _timing(alert, today)
            detail[item.id] = dict(label=label, action=action, due=alert.due, when=when, tone=tone)
    return dict(items=items, detail=detail, filter_value=filter_value, unread_count=unread_count,
                topic=topic, topics=TOPICS if team else {}, totals=totals, q=q, pager=pager)
