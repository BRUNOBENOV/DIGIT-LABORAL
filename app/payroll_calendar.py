"""Calendar proposals for standard full-month salaried workers, not attendance evidence."""
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256
import json

from sqlalchemy import select
from .models import EmployeeComplianceProfile

HOLIDAYS_2026 = {
    date(2026, 1, 1): "Año Nuevo",
    date(2026, 3, 2): "Héroes de la Patria (Decreto 5508)",
    date(2026, 4, 2): "Jueves Santo",
    date(2026, 4, 3): "Viernes Santo",
    date(2026, 5, 1): "Día del Trabajador",
    date(2026, 5, 14): "Independencia",
    date(2026, 5, 15): "Independencia",
    date(2026, 6, 12): "Paz del Chaco",
    date(2026, 6, 22): "Constitución (Decreto 6215)",
    date(2026, 6, 30): "Feriado nacional (Decreto 6280)",
    date(2026, 8, 15): "Fundación de Asunción",
    date(2026, 9, 28): "Boquerón (Decreto 6601)",
    date(2026, 12, 7): "Feriado nacional (Decreto 7285)",
    date(2026, 12, 8): "Caacupé",
    date(2026, 12, 25): "Navidad",
}


def calendar_proposal(period, daily=8, weekly=48):
    start = date.fromisoformat(period + "-01")
    end = date(start.year, start.month, monthrange(start.year, start.month)[1])
    if start.year != 2026:
        raise ValueError("Calendario anual aún no verificado.")
    if not (1 <= daily <= 8 and 5 * daily <= weekly <= 6 * daily <= 48):
        raise ValueError("Distribución semanal no estándar; revisar horario.")
    days = hours = sundays = 0
    holidays = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if day.weekday() == 6:
            sundays += 1
        if day in HOLIDAYS_2026:
            holidays.append((day.isoformat(), HOLIDAYS_2026[day]))
            continue
        duration = daily if day.weekday() < 5 else weekly - 5 * daily if day.weekday() == 5 else 0
        if duration > 0:
            days += 1
            hours += duration
    return dict(start=start.isoformat(), end=end.isoformat(), days=days, paid=30,
                hours=hours, sundays=sundays, holidays=holidays, daily=daily, weekly=weekly,
                saturday=weekly - 5 * daily)


def monthly_salary_type(value):
    return str(value or "").strip().casefold() in {"mensual", "mensualero", "mensualizado", "sueldo mensual"}


def unknown_profile_value(value):
    return str(value or "").strip().casefold() in {"", "no especificado", "no especificada", "no informado", "no informada", "sin dato", "sin especificar", "-"}


def monthly_profile_candidate(worker, profile):
    # Unknown DOS values may be proposed, never silently classified as verified.
    values = [worker.payment_frequency]
    if profile:
        values.append(profile.salary_type)
    return all(monthly_salary_type(value) or unknown_profile_value(value) for value in values)


def proposals_for_payroll(db, payroll, lines, details, review, reasons=None):
    if payroll.status == "Cerrada" or not lines:
        return {}
    try:
        start = date.fromisoformat(payroll.period + "-01")
        end = date(start.year, start.month, monthrange(start.year, start.month)[1])
    except ValueError:
        return {}
    profiles = {p.employee_id: p for p in db.scalars(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id.in_([line.employee_id for line in lines])))}
    proposals = {}
    if reasons is None:
        reasons = {}
    for line in lines:
        worker = line.employee
        if line.id in details:
            reasons[line.id] = "Ya tiene datos guardados; no se sobrescriben."
            continue
        if (line.id in review["sources"] or line.id in review["conflicts"] or line.id in review.get("mixed_links", {})
                or worker.company_id != payroll.company_id):
            reasons[line.id] = "Recibo aprobado o vínculo que requiere conciliación."
            continue
        if worker.admission_date > start or (worker.termination_date and worker.termination_date < end):
            reasons[line.id] = "Ingreso o egreso dentro del mes; revisar tramo."
            continue
        if line.absences_discount or line.overtime or line.other_discount or set(review["issues"].get(line.id, [])) - {"Sin datos complementarios de asistencia y pago registrados."}:
            reasons[line.id] = "Novedades o descuentos que requieren revisar asistencia."
            continue
        profile = profiles.get(worker.id)
        if not monthly_profile_candidate(worker, profile) or "parcial" in str(worker.contract_type or "").casefold():
            reasons[line.id] = "Modalidad no mensual o contrato parcial."
            continue
        shift = str(profile.shift or "").strip().casefold() if profile else ""
        if (not unknown_profile_value(shift) and shift not in {"diurno", "diurna"}) or (profile and "noche:" in str(profile.work_schedule or "").casefold()):
            reasons[line.id] = "Turno especial o nocturno; revisar horario."
            continue
        try:
            proposal = calendar_proposal(payroll.period, profile.daily_hours if profile else 8,
                                         profile.weekly_hours if profile else 48)
        except (ValueError, TypeError):
            reasons[line.id] = "Horario o calendario fuera de la cobertura automática."
            continue
        assumed = (not profile or unknown_profile_value(worker.payment_frequency)
                   or unknown_profile_value(profile.salary_type) or unknown_profile_value(shift))
        proposal["assumed_profile"] = assumed
        proposal["schedule_source"] = "Referencia provisional: confirmar modalidad mensual y horario" if assumed else "Legajo: jornada diurna"
        proposals[line.id] = proposal
    return proposals


def proposal_digest(proposals):
    return sha256(json.dumps(proposals, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
