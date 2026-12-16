"""Read-only salary form defaults for the selected effective employment interval."""
from calendar import monthrange
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo
from sqlalchemy import select
from .models import EmployeeComplianceProfile
from .employment_period_service import periods_for_employee, payroll_scope, period_salary_on
from .same_month_rehire import mixed_month_context
from .salary_history import salary_for_period
from .payroll_calendar import monthly_profile_candidate, daytime_shift, has_night_schedule, standard_schedule_proposal


def current_date():
    return datetime.now(ZoneInfo("America/Asuncion")).date()


def salary_month_defaults(db, employee, month):
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    links = periods_for_employee(db, employee.id)
    effective = [p for p in links if p.status in {"Vigente", "Cerrado"}]
    selected = None
    if len(effective) > 1:
        if mixed_month_context(links, first, last):
            selected = next((p for p in effective if p.admission_date == employee.admission_date and p.termination_date == employee.termination_date), None)
            if not selected:
                raise ValueError("Mes mixto sin vínculo actual identificado.")
        else:
            selected = payroll_scope(db, employee, first, last, periods=links, ordinary_salary=True)
    start = max(first, selected.admission_date if selected else employee.admission_date)
    end = min(last, (selected.termination_date if selected else employee.termination_date) or last)
    if start > end:
        raise ValueError("El funcionario no tiene vínculo efectivo en este mes.")
    if selected:
        salary = period_salary_on(db, selected, start)
    else:
        salary, _ = salary_for_period(db, employee, first, last)
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee.id))
    monthly = monthly_profile_candidate(employee, profile) and "parcial" not in str(employee.contract_type or "").casefold()
    partial = start != first or end != last
    # Same commercial-month bound as verify_partial_salary. It is a suggestion,
    # not evidence of remuneration or attendance; the user reviews the value.
    paid = min(30, (end-start).days+1+max(0,30-last.day)) if partial else 30
    values = dict(salary=str(salary or 0), period_start=start.isoformat(), period_end=end.isoformat(),
                  days_paid=str(paid) if monthly else "", partial=partial,
                  employment_period_id=selected.id if selected else None,
                  seniority_pending=bool(selected and selected.seniority_from is None),
                  expected_days=None, expected_hours=None,
                  period_finished=last < current_date())
    if partial:
        source = f"Vínculo laboral #{selected.id}" if selected else "Fechas registradas en el legajo"
        values["partial_link_evidence"] = (
            f"{source}: tramo del {start:%d/%m/%Y} al {end:%d/%m/%Y}. "
            + (f"Propuesta de {paid} días remunerados (divisor 30). " if monthly else "")
            + "Asistencia real y ajustes sujetos a revisión del operador."
        )
    shift = profile.shift if profile else ""
    if monthly and daytime_shift(shift) and not (profile and has_night_schedule(profile.work_schedule)):
        try:
            proposal, _ = standard_schedule_proposal(month, profile, shift, "legajo")
            holidays = {d for d, _ in proposal["holidays"]}
            days = hours = 0
            cursor = start
            while cursor <= end:
                duration = proposal["daily"] if cursor.weekday() < 5 else proposal["saturday"] if cursor.weekday() == 5 else 0
                if duration and cursor.isoformat() not in holidays:
                    days += 1
                    hours += duration
                cursor += timedelta(days=1)
            from .vacation_attendance import adjust_vacation_calendar
            leave_days,leave_hours=adjust_vacation_calendar(db,employee.id,proposal,start,end)
            values.update(expected_days=days-leave_days, expected_hours=hours-leave_hours,
                          vacation_days_in_schedule=leave_days,vacation_hours_in_schedule=leave_hours)
            from .vacation_attendance import reposo_calendar_adjustment
            repo_days, repo_journeys, repo_hours = reposo_calendar_adjustment(db,employee.id,proposal,start,end)
            if repo_days:
                values.update(expected_days=days-leave_days-repo_journeys,
                    expected_hours=hours-leave_hours-repo_hours, reposo_calendar_days=repo_days,
                    reposo_days_in_schedule=repo_journeys, reposo_hours_in_schedule=repo_hours)
            from .vacation_attendance import approved_absence_calendar_adjustment
            absence_days, absence_hours = approved_absence_calendar_adjustment(db,employee.id,proposal,start,end)
            if absence_days:
                values.update(expected_days=days-leave_days-repo_journeys-absence_days,
                    expected_hours=hours-leave_hours-repo_hours-absence_hours,
                    approved_absence_days_in_schedule=absence_days, approved_absence_hours_in_schedule=absence_hours)

        except (ValueError, TypeError):
            pass
    # Prepare the separate salary draft directly from the verified ordinary
    # vacation projection. Keep calendar attendance and paid leave distinct.
    # Confirmed allocations retain the existing full-month reconciliation
    # path until separate-receipt approval is fully supported.
    if (monthly and not partial and values.get("vacation_days_in_schedule", 0) > 0
            and not mixed_month_context(links, first, last)):
        from .salary_data import approved_salary
        from .vacation_payment_offset import (salary_offsets, planned_salary_offsets,
            suggested_separate_salary_days)
        if not approved_salary(db, employee.company_id, employee.id, month):
            try:
                confirmed = salary_offsets(db, employee, month)
                planned = planned_salary_offsets(db, employee, month, confirmed) if not confirmed else []
                ordinary = sum(row["amount"] for row in planned)
                remaining = suggested_separate_salary_days(salary or 0, ordinary)
                if remaining is not None:
                    from .salary_novelties import salary_novelties
                    from .models import Payroll, PayrollLine
                    novelties = salary_novelties(db, employee.company_id, employee.id, month, "monthly")
                    closed = db.scalar(select(PayrollLine.id).join(Payroll).where(
                        Payroll.company_id == employee.company_id, Payroll.period == month,
                        Payroll.status == "Cerrada", PayrollLine.employee_id == employee.id))
                    if not closed and not novelties["unpaid_days"] and not novelties["requires_review"]:
                        values.update(days_paid=str(remaining), vacation_salary_days=30-remaining,
                            vacation_salary_draft=True)
            except (ValueError, TypeError, ArithmeticError):
                # Ordinary defaults remain available; reconciliation reports
                # the detailed problem without blanking the entire form.
                pass
    return values
