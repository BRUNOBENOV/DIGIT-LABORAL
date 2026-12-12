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
