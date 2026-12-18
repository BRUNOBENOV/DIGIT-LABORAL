"""Calendar proposals for standard full-month salaried workers, not attendance evidence."""
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256
import json
import re

from sqlalchemy import select
from .models import EmployeeComplianceProfile
from .national_holidays import national_holidays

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
    holidays_for_year = HOLIDAYS_2026 if start.year == 2026 else national_holidays(start.year)
    if not (1 <= daily <= 8 and 5 * daily <= weekly <= 6 * daily <= 48):
        raise ValueError("Distribución semanal no estándar; revisar horario.")
    days = hours = sundays = 0
    holidays = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if day.weekday() == 6:
            sundays += 1
        if day in holidays_for_year:
            holidays.append((day.isoformat(), holidays_for_year[day]))
            continue
        duration = daily if day.weekday() < 5 else weekly - 5 * daily if day.weekday() == 5 else 0
        if duration > 0:
            days += 1
            hours += duration
    return dict(start=start.isoformat(), end=end.isoformat(), days=days, paid=30,
                hours=hours, sundays=sundays, holidays=holidays, daily=daily, weekly=weekly,
                saturday=weekly - 5 * daily,
                calendar_notice=("Calendario base de Ley 7544/2025; sujeto a decretos de traslado o feriados adicionales." if start.year >= 2027 else ""))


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


def has_night_schedule(value):
    """A zero-filled unused night slot is not evidence of night work."""
    for match in re.finditer(r"(?:^|[·;])\s*noche\s*:\s*([^·;]*)", str(value or ""), re.IGNORECASE):
        slot = match.group(1).strip()
        zero = r"(?:0(?:[.,]0+)?|0{1,2}:00(?::00)?|—|-)"
        if (re.fullmatch(zero + r"\s*[–—-]\s*" + zero, slot) or re.fullmatch(zero, slot)
                or re.fullmatch(r":\s*[–—-]\s*:", slot)):
            continue
        if slot:
            return True
    return False


def daytime_shift(value):
    return unknown_profile_value(value) or str(value or "").strip().casefold() in {
        "diurno", "diurna", "día", "dia", "normal", "jornada diurna", "turno diurno"
    }


def recorded_daytime_hours(value):
    """Recover ordinary hours from explicit morning/afternoon intervals when usable."""
    intervals = []
    for match in re.finditer(r"(?:^|[·;])\s*(?:mañana|tarde)\s*:\s*([^·;]*)", str(value or ""), re.IGNORECASE):
        slot = match.group(1).strip()
        if not slot or slot in {"0", "-", "—"}:
            continue
        times = re.fullmatch(r"(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})", slot)
        if not times:
            return None
        a, b, c, d = map(int, times.groups())
        if not (0 <= a <= 23 and 0 <= c <= 23 and 0 <= b < 60 and 0 <= d < 60):
            return None
        start, end = a * 60 + b, c * 60 + d
        if start == end == 0:
            continue
        if not start < end:
            return None
        intervals.append((start, end))
    intervals.sort()
    if not intervals or any(a[1] > b[0] for a, b in zip(intervals, intervals[1:])):
        return None
    minutes = sum(end - start for start, end in intervals)
    return minutes // 60 if 60 <= minutes <= 480 and minutes % 60 == 0 else None


def normalize_schedule_choice(value):
    return str(value) if str(value) in {"40", "44", "48"} else "legajo"


def standard_schedule_proposal(period, profile, shift, schedule_choice):
    """Use recorded standard schedules; missing hours get a clearly provisional reference."""
    daily = profile.daily_hours if profile else 8
    weekly = profile.weekly_hours if profile else 48
    common = schedule_choice != "legajo" and (not profile or unknown_profile_value(shift))
    if common:
        return calendar_proposal(period, 8, int(schedule_choice)), True
    try:
        return calendar_proposal(period, daily, weekly), False
    except (ValueError, TypeError):
        # Recover explicit daytime intervals before falling back to a common reference.
        recorded = recorded_daytime_hours(getattr(profile, "work_schedule", "")) if profile and daytime_shift(shift) else None
        if recorded is not None:
            try:
                return calendar_proposal(period, recorded, weekly or recorded * 6), True
            except (ValueError, TypeError):
                pass
        # An explicit common schedule is a user-selected reference, never a legajo edit.
        if schedule_choice != "legajo":
            return calendar_proposal(period, 8, int(schedule_choice)), True
        # Imported zero/blank fields are missing evidence, not a confirmed zero-hour schedule.
        missing_daily = daily in (None, "", 0)
        missing_weekly = weekly in (None, "", 0)
        if not (missing_daily or missing_weekly):
            raise
        if missing_daily:
            daily = 8
        if missing_weekly:
            weekly = 6 * daily
        return calendar_proposal(period, daily, weekly), True


def proposals_for_payroll(db, payroll, lines, details, review, reasons=None, schedule_choice="legajo", *, allow_closed=False):
    if (payroll.status == "Cerrada" and not allow_closed) or not lines:
        return {}
    try:
        start = date.fromisoformat(payroll.period + "-01")
        end = date(start.year, start.month, monthrange(start.year, start.month)[1])
    except ValueError:
        return {}
    schedule_choice = normalize_schedule_choice(schedule_choice)
    profiles = {p.employee_id: p for p in db.scalars(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id.in_([line.employee_id for line in lines])))}
    proposals = {}
    if reasons is None:
        reasons = {}
    for line in lines:
        worker = line.employee
        if line.id in details:
            continue
        if (line.id in review["sources"] or line.id in review["conflicts"] or line.id in review.get("mixed_links", {})
                or worker.company_id != payroll.company_id):
            reasons[line.id] = "Recibo aprobado o vínculo que requiere conciliación."
            continue
        if getattr(worker, "status", "") == "Desvinculado" and not worker.termination_date:
            reasons[line.id] = "Egreso sin fecha documentada; no se proyecta asistencia."
            continue
        if worker.admission_date > start or (worker.termination_date and worker.termination_date < end):
            reasons[line.id] = "Ingreso o egreso dentro del mes; revisar tramo."
            continue
        messages = set(review["issues"].get(line.id, [])) - {"Sin datos complementarios de asistencia y pago registrados."}
        # Advances alone do not change ordinary attendance. Keep the financial
        # review warning and all closing controls; only decouple its calendar.
        if "attendance_review" in review and worker.id not in review["attendance_review"]:
            messages.discard("Hay novedades, anticipos o vacaciones del período. Revisar las fuentes antes del cierre.")
        if line.absences_discount or line.other_discount or messages:
            reasons[line.id] = "Novedades o descuentos que requieren revisar asistencia."
            continue
        profile = profiles.get(worker.id)
        if not monthly_profile_candidate(worker, profile) or "parcial" in str(worker.contract_type or "").casefold():
            reasons[line.id] = "Modalidad no mensual o contrato parcial."
            continue
        shift = str(profile.shift or "").strip().casefold() if profile else ""
        if not daytime_shift(shift) or (profile and has_night_schedule(profile.work_schedule)):
            reasons[line.id] = "Turno especial o nocturno; revisar horario."
            continue
        assumed = (not profile or unknown_profile_value(worker.payment_frequency)
                   or unknown_profile_value(profile.salary_type) or unknown_profile_value(shift))
        try:
            proposal, common = standard_schedule_proposal(payroll.period, profile, shift, schedule_choice)
        except (ValueError, TypeError):
            reasons[line.id] = ("Horario o calendario fuera de la cobertura automática. "
                                "Podés seleccionar una jornada de referencia si faltan horas válidas.")
            continue
        proposal["assumed_profile"] = assumed or common
        proposal["schedule_source"] = (("Referencia común seleccionada: confirmar horario y modalidad" if schedule_choice != "legajo" else "Horario incompleto: referencia provisional, confirmar horario y modalidad") if common else
            "Referencia provisional: confirmar modalidad mensual y horario" if assumed else "Legajo: jornada diurna")
        proposals[line.id] = proposal
    return proposals


def proposal_digest(proposals):
    return sha256(json.dumps(proposals, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def calendar_reference_fields(db, payroll, lines, details, review, proposals, schedule_choice="legajo", *, allow_closed=False):
    """Independent, editable date/schedule references for rows not bulk-eligible.

    Never fills protected, approved, mixed or already saved attendance. A partial
    reference is not a proposal for automatic confirmation or official export.
    """
    if payroll.status == "Cerrada" and not allow_closed:
        return {}
    try:
        first = date.fromisoformat(payroll.period + "-01")
        last = date(first.year, first.month, monthrange(first.year, first.month)[1])
    except ValueError:
        return {}
    schedule_choice = normalize_schedule_choice(schedule_choice)
    profiles = {p.employee_id: p for p in db.scalars(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id.in_([line.employee_id for line in lines])))}
    references = {}
    for line in lines:
        worker = line.employee
        if (line.id in proposals or line.id in details or line.id in review["sources"]
                or line.id in review["conflicts"] or line.id in review.get("mixed_links", {})
                or worker.company_id != payroll.company_id):
            continue
        if getattr(worker, "status", "") == "Desvinculado" and not worker.termination_date:
            continue
        start = max(first, worker.admission_date)
        end = min(last, worker.termination_date or last)
        if start > end:
            continue
        ref = dict(start=start.isoformat(), end=end.isoformat(), paid="", days="", hours="")
        profile = profiles.get(worker.id)
        full_month = start == first and end == last
        monthly = monthly_profile_candidate(worker, profile) and "parcial" not in str(worker.contract_type or "").casefold()
        shift = str(profile.shift or "").strip().casefold() if profile else ""
        vacation_only = worker.id in review.get("vacation_only",set())
        if full_month and monthly and not line.absences_discount and (not line.other_discount or vacation_only) and (worker.id not in review.get("attendance_review", set()) or vacation_only):
            ref["paid"] = 30
            ordinary = daytime_shift(shift) and not (profile and has_night_schedule(profile.work_schedule))
            try:
                if ordinary:
                    p, _ = standard_schedule_proposal(payroll.period, profile, shift, schedule_choice)
                    source = "Horario del legajo o referencia común"
                elif schedule_choice != "legajo":
                    # The user explicitly chose a calendar reference; this is not a
                    # claim about the special shift or a change to its employee record.
                    p = calendar_proposal(payroll.period, 8, int(schedule_choice))
                    source = "Referencia común seleccionada; verificar turno"
                else:
                    try:
                        p = calendar_proposal(payroll.period, profile.daily_hours, profile.weekly_hours)
                        source = "Horas del legajo; verificar distribución del turno"
                    except (ValueError, TypeError, AttributeError):
                        # Missing/incompatible legacy hours must not leave a full-month
                        # monthly worker with an empty calendar. Show an editable
                        # standard reference, never an automatically confirmed shift.
                        p = calendar_proposal(payroll.period, 8, 48)
                        source = "Referencia provisional: 8 h lunes a sábado; verificar turno"
                if vacation_only:
                    from .vacation_attendance import adjust_vacation_calendar
                    days,hours=adjust_vacation_calendar(db,worker.id,p,start,end)
                    p["days"]-=days
                    p["hours"]-=hours
                    source += f" · {days} jornadas / {hours} h de vacaciones excluidas"
                ref.update(days=p["days"], hours=p["hours"], schedule_source=source)
            except (ValueError, TypeError):
                pass
        references[line.id] = ref
    return references


def receipt_calendar_previews(db, payroll, lines, details):
    """Fill draft receipts from the same calendar used by the editor.

    This is a read-only projection, never a PayrollComplianceDetail or evidence
    for official exports. Saved attendance, approved receipts and conflicts win.
    """
    from types import SimpleNamespace
    if payroll.status != "Borrador" or not any(line.id not in details for line in lines):
        return {}
    from .payroll_review import review_payroll
    review = review_payroll(db, payroll, lines, details)
    proposals = proposals_for_payroll(db, payroll, lines, details, review)
    references = calendar_reference_fields(db, payroll, lines, details, review, proposals)
    previews = {}
    for line in lines:
        if line.id in details or line.id in review["conflicts"] or line.id in review["sources"] or line.id in review.get("mixed_links", {}):
            continue
        p = proposals.get(line.id)
        if p is None:
            # Vacation-only rows can use the existing adjusted reference. Other
            # exceptions, including absences, partial links and special shifts,
            # remain for review instead of inventing attendance.
            if line.employee_id not in review.get("vacation_only", set()):
                continue
            p = references.get(line.id)
        if not p or p.get("days") in (None, "") or p.get("hours") in (None, ""):
            continue
        previews[line.id] = SimpleNamespace(
            period_start=date.fromisoformat(p["start"]), period_end=date.fromisoformat(p["end"]),
            days_worked=p["days"], days_paid=p["paid"] if p.get("paid") not in ("", None) else None,
            hours_worked=p["hours"], payment_method="Efectivo", pieces_or_tasks=0,
            calendar_preview=True,
        )
    return previews
