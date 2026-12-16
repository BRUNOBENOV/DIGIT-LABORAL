"""Calendar adjustments for documented vacation intervals (forecast only)."""
from datetime import date, timedelta
from sqlalchemy import select
from .models import Vacation

def vacation_dates(db, employee_id, first, last):
    dates=set()
    for v in db.scalars(select(Vacation).where(Vacation.employee_id==employee_id,
        Vacation.status.in_(("Aprobada","Completada")),Vacation.start_date<=last,Vacation.end_date>=first)):
        start=max(first,v.start_date)
        end=min(last,v.end_date)
        dates.update(start+timedelta(days=i) for i in range((end-start).days+1))
    return dates

def adjust_vacation_calendar(db, employee_id, calendar, first=None,last=None):
    """Subtract scheduled work, never paid days; holidays and Sundays are already excluded."""
    first=first or date.fromisoformat(calendar["start"])
    last=last or date.fromisoformat(calendar["end"])
    dates=vacation_dates(db,employee_id,first,last)
    holidays={day for day,_ in calendar["holidays"]}
    durations=[calendar["daily"] if d.weekday()<5 else calendar["saturday"] if d.weekday()==5 else 0
               for d in dates if d.isoformat() not in holidays]
    return sum(h>0 for h in durations),sum(durations)


def reposo_dates(db, employee_id, first, last):
    """Registered leave dates are calendar evidence, not approved unpaid days."""
    import json
    from .models import LaborOperation
    dates = set()
    for op in db.scalars(select(LaborOperation).where(
            LaborOperation.employee_id == employee_id,
            LaborOperation.operation_type.in_(("reposo", "discipline")),
            LaborOperation.status.in_(("Registrado", "Aprobado")),
            LaborOperation.effective_date <= last, LaborOperation.end_date >= first)):
        if op.operation_type != "reposo":
            try:
                if json.loads(op.payload_json or "{}").get("subtype") != "Reposo":
                    continue
            except (ValueError, AttributeError, TypeError):
                continue
        start, end = max(first, op.effective_date), min(last, op.end_date)
        dates.update(start + timedelta(days=i) for i in range((end-start).days+1))
    return dates


def reposo_calendar_adjustment(db, employee_id, calendar, first, last):
    dates = reposo_dates(db, employee_id, first, last)
    separate = dates - vacation_dates(db, employee_id, first, last)
    holidays = {day for day, _ in calendar["holidays"]}
    hours = [calendar["daily"] if d.weekday()<5 else calendar["saturday"] if d.weekday()==5 else 0
             for d in separate if d.isoformat() not in holidays]
    return len(dates), sum(h>0 for h in hours), sum(hours)


def approved_absence_calendar_adjustment(db, employee_id, calendar, first, last):
    """Remove approved full-day absences from the forecast, never actual attendance.

    Only dated, explicitly paid/unpaid permissions, suspensions, absences and
    licenses qualify. Partial hours or ambiguous treatment remain for review.
    The union prevents overlap with vacation/repose from being counted twice.
    """
    import json
    from .models import LaborOperation
    dates = set()
    for op in db.scalars(select(LaborOperation).where(
            LaborOperation.employee_id == employee_id,
            LaborOperation.operation_type == "discipline",
            LaborOperation.status == "Aprobado",
            LaborOperation.effective_date <= last,
            ((LaborOperation.end_date >= first) |
             (LaborOperation.end_date.is_(None) & (LaborOperation.effective_date >= first))))):
        try:
            payload = json.loads(op.payload_json or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if (payload.get("subtype") not in {"Permiso", "Suspensión", "Ausencia", "Licencia"}
                or payload.get("pay_treatment") not in {"paid", "unpaid"}
                or payload.get("quantity") not in ("", None, 0, 0.0, "0")):
            continue
        start = max(first, op.effective_date)
        end = min(last, op.end_date or op.effective_date)
        dates.update(start + timedelta(days=i) for i in range((end-start).days+1))
    dates -= vacation_dates(db, employee_id, first, last) | reposo_dates(db, employee_id, first, last)
    holidays = {day for day, _ in calendar["holidays"]}
    hours = [calendar["daily"] if d.weekday() < 5 else calendar["saturday"] if d.weekday() == 5 else 0
             for d in dates if d.isoformat() not in holidays]
    return sum(h > 0 for h in hours), sum(hours)
