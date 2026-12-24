"""Read-only vacation planning and REOP draft data (CT 218–226, Res. 1290/2024).

The proposal does not certify payment, attendance, entitlement reconciliation,
or submission to the authority.
"""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select

from .models import EmployeeComplianceProfile, ComplianceEvent
from .payroll_calendar import HOLIDAYS_2026, daytime_shift, has_night_schedule, monthly_profile_candidate
from .national_holidays import national_holidays
from .vacation_control import employee_control
from .labor_calculator import anniversary
from .salary_history import salary_at
from .employment_period_service import periods_for_employee, period_salary_on
from .labor_wage_rules import minimum_wage_for_period


def holidays(year):
    return HOLIDAYS_2026 if year == 2026 else national_holidays(year)


def business_day(day):
    return day.weekday() != 6 and day not in holidays(day.year)


def adjacent_workday(day, step):
    """Planning reference for the default Mon–Sat schedule only."""
    if not day or step not in (-1, 1):
        return None
    for _ in range(14):
        if day in (date.min, date.max):
            return None
        day += timedelta(days=step)
        if business_day(day):
            return day
    return None


def document_dates(start, end):
    back = adjacent_workday(end, 1)
    planned = adjacent_workday(start, -1)
    return {"return_date": back.isoformat() if back else None,
            "planned_payment_date": planned.isoformat() if planned else None}


def calendar_range(start, end=None, quantity=None):
    """Reference Mon–Sat excluding national holidays; special schedules need review."""
    if start is None:
        return {"days": None, "end": None, "start_valid": None}
    if end is not None and not 0 <= (end-start).days <= 730:
        raise ValueError("Revisá el intervalo de vacaciones.")
    if end is None and not 1 <= (quantity or 0) <= 365:
        raise ValueError("Indicá los días a conceder.")
    monday = start - timedelta(days=start.weekday())
    while not business_day(monday):
        monday += timedelta(days=1)
    cursor, days, last = start, 0, start
    while (cursor <= end if end is not None else days < quantity):
        if business_day(cursor):
            days += 1
        last = cursor
        cursor += timedelta(days=1)
    return {"days": days, "end": last.isoformat(), "start_valid": start == monday}


def proposal(db, employee, year, today, *, start=None, end=None, quantity=None,
             category="general_day", minimum_manual=0, daily_rate=0):
    control = employee_control(db, employee, today)
    period = next((p for p in control["periods"] if p["year"] == year), None)
    warnings = []
    if control.get("period_error"):
        warnings.append(control["period_error"])
    if control["historical_count"]:
        warnings.append("Existen antecedentes históricos; verificar saldo antes de una nueva concesión.")
    legal = period["legal_days"] if period else 0
    acquired_years = year - employee.admission_date.year if period and period['acquired'] else None
    # The legal reference is not a certified balance of unreconciled history.
    available = max(0, max(legal, period["granted"])-period["used"]-period["scheduled"]) if period and not control.get("period_error") else 0
    if not legal:
        warnings.append("Período sin derecho anual adquirido verificado.")
    reference = dict(days=None,end=None,start_valid=None)
    if start and (end or quantity or available):
        reference = calendar_range(start, end, quantity or available)
    days = reference["days"]
    if reference["start_valid"] is False:
        warnings.append("El inicio no coincide con lunes o siguiente día hábil por feriado (art. 218).")
    if days is not None and days > available:
        warnings.append("Los días del intervalo superan el saldo de referencia; revisar concesión y antecedentes.")
    if days is not None and 0 < days < legal and days < 6:
        warnings.append("Fracción inferior al mínimo de seis días hábiles; requiere revisión.")
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==employee.id))
    monthly = monthly_profile_candidate(employee, profile)
    if not profile or not daytime_shift(profile.shift) or has_night_schedule(profile.work_schedule) or profile.weekly_hours != 48:
        warnings.append("Calendario de referencia lunes a sábado; verificar régimen efectivo del funcionario.")
    amount = base = salary = None
    factor = 1
    if start and period and period["deadline"] and start > period["deadline"]:
        factor = 2
        warnings.append("Goce posterior al plazo de seis meses: referencia de remuneración doble (art. 223); verificar excepciones documentadas.")
    if start and days is not None and days > 0:
        links = [p for p in periods_for_employee(db, employee.id) if p.status in {"Vigente","Cerrado"}]
        matching = [p for p in links if p.admission_date <= start and (p.termination_date is None or p.termination_date >= date.fromisoformat(reference["end"]))]
        if links and len(matching) != 1:
            warnings.append("El goce no pertenece a un único vínculo; revisar salario.")
            salary = 0
        else:
            salary = period_salary_on(db, matching[0], start) if matching else salary_at(db,employee,start)
        minimum = minimum_wage_for_period(start.strftime("%Y-%m"), category, minimum_manual)["amount"]
        if monthly and salary and minimum:
            base = Decimal(max(salary,minimum))/30
        elif not monthly and daily_rate and minimum:
            base = max(Decimal(str(daily_rate)),Decimal(minimum)/26)
        else:
            warnings.append("Falta salario, jornal pactado o mínimo aplicable para calcular la remuneración.")
        if base is not None:
            amount = int((base*days*factor).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
    dates = document_dates(start, date.fromisoformat(reference["end"]) if reference["end"] else None)
    return dict(year=year, legal_days=legal, available=available, **dates,
                monthly_salary=int(salary) if monthly and salary and salary > 0 else None,
                admission=employee.admission_date.isoformat(), acquired_years=acquired_years,
                entitlement_pending=bool(control.get('period_error')),
                historical_count=control['historical_count'],
                period_from=(anniversary(period["acquired"],years=-1).isoformat() if period and period["acquired"] else None),
                acquired=period["acquired"].isoformat() if period and period["acquired"] else None,
                deadline=period["deadline"].isoformat() if period and period["deadline"] else None,
                days=days,end=reference["end"], factor=factor, amount=amount,
                completed_days=(days if reference["end"] and date.fromisoformat(reference["end"]) <= today else None),
                daily_base=str(base.quantize(Decimal("0.01"))) if base is not None else None,
                warnings=warnings)


def document_snapshot(db, employee, item, today, *, return_date=None, planned_payment_date=None,
                      category="general_day", minimum_manual=0, daily_rate=0):
    """Keep calculation inputs at scheduling time. Never reconstruct payment from a plan."""
    data = {}
    if item.start_date and item.end_date:
        try:
            data = proposal(db, employee, item.period_year, today, start=item.start_date,
                            end=item.end_date, category=category, minimum_manual=minimum_manual,
                            daily_rate=daily_rate)
        except (ValueError, TypeError, OverflowError):
            # A manual movement can exist without a calculable proposal.
            pass
    return {
        "vacation_document": {
            "return_date": return_date.isoformat() if return_date else data.get("return_date"),
            "planned_payment_date": planned_payment_date.isoformat() if planned_payment_date else data.get("planned_payment_date"),
            "annual_days": data.get("legal_days") if not data.get("entitlement_pending") else None,
            "monthly_salary": data.get("monthly_salary"),
        },
        "planned_days": data.get("days"), "proposed_amount": data.get("amount"),
        "proposed_factor": data.get("factor"), "proposed_daily_base": data.get("daily_base"),
    }


def event_for_vacation(db, item):
    return db.scalar(select(ComplianceEvent).where(
        ComplianceEvent.company_id==item.employee.company_id,
        ComplianceEvent.employee_id==item.employee_id,
        ComplianceEvent.authority=="REOP",
        ComplianceEvent.source_key==f"vacation:{item.id}:reop"))
