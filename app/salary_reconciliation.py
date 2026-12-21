"""Resolve exceptional salary days only with matching, dated evidence."""
import re
from datetime import date
from calendar import monthrange
from decimal import Decimal

from sqlalchemy import select

from .models import EmployeeComplianceProfile, SalaryHistory
from .payroll_calendar import monthly_profile_candidate, monthly_salary_type, unknown_profile_value
from .salary_month_defaults import salary_month_defaults


def verified_daily(worker, profile):
    modes = [worker.payment_frequency, getattr(profile, "salary_type", None)]
    known = {str(mode).strip().casefold() for mode in modes if not unknown_profile_value(mode)}
    return bool(known) and known <= {"jornal", "jornalero", "jornalera", "diario", "diaria", "a jornal", "por jornal"}


def month31_match(novelties, days):
    evidence = novelties.get("month31_reconciliation")
    return bool(evidence and novelties.get("reposo_present")
                and all(event["type"] in {"Reposo", "Horas"} for event in novelties["events"])
                and novelties["observed_worked_days"] <= days
                and 1 <= days <= 30 and days in evidence["candidate_paid_days"])


def check_daily_attendance(nov, inputs):
    if (not nov.get("daily_reposo_eligible") or inputs.get("novelties_attendance_confirmed") != "on"
            or inputs.get("novelties_fingerprint") != nov["fingerprint"]
            or str(inputs.get("days_paid")) != str(nov["observed_worked_days"])
            or str(inputs.get("days_worked")) != str(nov["observed_worked_days"])
            or Decimal(str(inputs.get("hours_worked") or 0)) != Decimal(nov["observed_ordinary_hours"])
            or not re.fullmatch(r"[1-9][0-9]{0,10}", str(inputs.get("daily_rate") or ""))):
        raise ValueError("Reposo a jornal pendiente. Confirmá la asistencia completa y el jornal pactado.")


def validate_exception(db, worker, inputs, saved, nov):
    """Called again at approval and when a payroll uses an approved salary."""
    proof = saved.get("rei_pdf_evidence") or {}
    exceptional = proof.get("reconciliation")
    if "salary_automation" in saved:
        from .salary_automation import verify_source
        verify_source(db, worker, inputs, saved, nov)
    if "rei_draft_replacement" in saved:
        from .rei_rectification import verify_replacement_origin
        verify_replacement_origin(db, worker, inputs, saved)
    daily = inputs.get("pay_basis") == "daily"
    if not exceptional and not (daily and nov.get("reposo_requires_review")):
        if nov.get("reposo_requires_review"):
            raise ValueError("El reposo requiere conciliación salarial antes de aprobar.")
        return
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == worker.id))
    if "parcial" in str(worker.contract_type or "").casefold():
        raise ValueError("Revisá el contrato parcial antes de conciliar el reposo.")
    if daily:
        if not verified_daily(worker, profile):
            raise ValueError("Confirmá la modalidad a jornal en el legajo.")
        check_daily_attendance(nov, inputs)
        if not exceptional:
            return
    if (not worker.ips_contributor or inputs.get("apply_ips") != "on"
            or not re.fullmatch(r"[0-9a-f]{64}", str(proof.get("sha256", "")))
            or not proof.get("plan_id") or proof.get("period") != nov["period"]
            or proof.get("novelties") != nov["fingerprint"]
            or proof.get("document") != re.sub(r"\D", "", worker.document_number)
            or proof.get("real") != saved.get("gross") or proof.get("imponible") != saved.get("gross")
            or str(proof.get("days_ips")) != str(inputs.get("days_paid"))
            or proof.get("movement") != ("REPOSO" if nov.get("reposo_present") else "NORMAL")):
        raise ValueError("Cambió la evidencia del REI o las novedades del trabajador. Volvé a conciliar.")
    from .official_salary_import import _patronal
    from .portal_reconciliation import rei_patronal_key as _rei_patronal_key
    if (not _rei_patronal_key(proof.get("patronal"))
            or _rei_patronal_key(_patronal(db, worker.company, worker, "REI")) != _rei_patronal_key(proof["patronal"])):
        raise ValueError("La patronal del legajo cambió desde la importación REI.")
    if daily and exceptional == "daily":
        return
    first = date.fromisoformat(nov["period"] + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    defaults = salary_month_defaults(db, worker, nov["period"])
    changed = db.scalar(select(SalaryHistory.id).where(
        SalaryHistory.employee_id == worker.id, SalaryHistory.effective_from > first, SalaryHistory.effective_from <= last))
    matches = False
    if exceptional == "month31":
        matches = month31_match(nov, int(proof["days_ips"]))
    elif exceptional == "reposo_rei_period":
        candidates = nov.get("rei_pending_reposos") or []
        days = int(proof["days_ips"])
        matches = (last.day == 30 and 1 <= days < 30
                   and bool(candidates) and all(op["status"] == "Aprobado" for op in candidates)
                   and nov.get("rei_pending_reposo_days") == 30 - days
                   and proof.get("reposo_days") == 30 - days
                   and proof.get("confirmed_period") == nov["period"]
                   and bool(proof.get("confirmed_by"))
                   and proof["real"] == int(Decimal(str(defaults["salary"])) * days / 30))
    elif exceptional in {"regime", "monthly_rectification"}:
        expected_days = nov["suggested_paid_days"] if nov["can_apply_paid_days"] else 30
        if exceptional == "monthly_rectification":
            mode_matches = (inputs.get("ips_regime") == "general" and inputs.get("pay_basis") == "monthly"
                            and proof["real"] == int(Decimal(defaults["salary"]) * expected_days / 30))
        else:
            mode_matches = inputs.get("ips_regime") not in (None, "general")
        matches = not nov["requires_review"] and proof["days_ips"] == expected_days and mode_matches
    if (daily or not matches or not monthly_profile_candidate(worker, profile)
            or not (monthly_salary_type(worker.payment_frequency) or monthly_salary_type(getattr(profile, "salary_type", None)))
            or changed or defaults["partial"] or defaults["salary"] != str(inputs.get("salary"))):
        raise ValueError("El respaldo del salario mensual cambió. Volvé a conciliar.")


def verify_export_evidence(db, item, worker, inputs, saved):
    """A previously approved exception may no longer have the same supporting records."""
    from .salary_novelties import salary_novelties
    from .salary_ips import verify_regime
    proof = saved.get("rei_pdf_evidence") or {}
    if not proof.get("reconciliation") and "salary_automation" not in saved:
        return
    if item.employee_id != worker.id or item.company_id != worker.company_id or item.reference_period != inputs["month"]:
        raise ValueError("La evidencia del REI corresponde a otro legajo o período.")
    nov = salary_novelties(db, worker.company_id, worker.id, item.reference_period, inputs["pay_basis"])
    validate_exception(db, worker, inputs, saved, nov)
    verify_regime(inputs["ips_regime"], Decimal(inputs["ips_rate"]), Decimal(inputs["employer_rate"]),
                  inputs.get("ips_reason"))


REI_NOTE = "Conciliación REI · recibo #"
AUTOMATION_NOTE = "Salario mensual · recibo #"
RECEIPT_NOTE = (REI_NOTE, AUTOMATION_NOTE)


def approved_rei_line(db, worker, item):
    """Reuse only an approved, simple REI salary in a new draft payroll.

    Payroll has no second field for a daily worker's paid days. The import path
    only accepts daily rows for which paid and documented worked days agree.
    Calendar forecasts never become confirmed payroll attendance here.
    """
    from .salary_data import object_json, APPROVED
    from .salary_novelties import salary_novelties
    from .salary_ips import REGIMES, verify_regime
    from .labor_calculator import amount

    if item and "salary_automation" in object_json(item.result_json):
        from .salary_automation import linked_line
        return linked_line(db, worker, item)
    if item and item.status == "Rectificado":
        # The monthly selector keeps superseded records ahead of drafts to avoid
        # reusing an earlier approval. Do not fall back to a full salary here.
        from .rei_rectification import check_pending_replacement
        check_pending_replacement(db, item)
    if not item or item.status not in APPROVED or item.source != "Centro laboral":
        return None
    saved = object_json(item.result_json)
    proof = saved.get("rei_pdf_evidence")
    if not proof:
        return None
    data = object_json(item.input_json)
    regime = data.get("ips_regime", "general")
    if not proof.get("reconciliation") and regime == "general":
        return None
    if (item.company_id != worker.company_id or item.employee_id != worker.id
            or not worker.ips_contributor or regime not in REGIMES
            or item.reference_period != data.get("month") or proof.get("period") != item.reference_period):
        raise ValueError("Revisá la titularidad y el período del salario REI.")
    nov = salary_novelties(db, worker.company_id, worker.id, item.reference_period, data["pay_basis"])
    validate_exception(db, worker, data, saved, nov)
    if nov["can_apply_paid_days"] and (data.get("novelties_fingerprint") != nov["fingerprint"]
            or str(nov["suggested_paid_days"]) != data["days_paid"]):
        raise ValueError("Cambiaron las ausencias posteriores al recibo.")
    personal, employer = Decimal(data["ips_rate"]), Decimal(data["employer_rate"])
    label = verify_regime(regime, personal, employer, data.get("ips_reason"))
    gross = saved["gross"]
    contribution = amount(Decimal(gross) * personal / 100)
    if (proof.get("real") != gross or proof.get("imponible") != gross or gross > 2147483647
            or saved["discounts"] != contribution or saved["net"] != gross - contribution
            or item.amount != saved["net"] or data.get("ips_base") or data.get("apply_ips") != "on"
            or saved["employer_contribution"] != amount(Decimal(gross) * employer / 100)):
        raise ValueError("El recibo REI tiene ajustes adicionales. Conciliá el desglose antes de trasladarlo a nómina.")
    values = dict(employee_id=worker.id, base_salary=gross, gross=gross, ips_base=gross,
                  ips_rate=personal, ips_employee=contribution, total_discounts=contribution, net=item.amount,
                  ips_basis_note=f"{REI_NOTE}{item.id} · {label} · {proof['days_ips']} días IPS")
    details = None
    if data["pay_basis"] == "daily":
        details = dict(period_start=date.fromisoformat(data["period_start"]), period_end=date.fromisoformat(data["period_end"]),
                       days_worked=int(data["days_worked"]), hours_worked=Decimal(data["hours_worked"]),
                       payment_method=data.get("payment_method", ""), employer_ips=saved["employer_contribution"])
    return values, details, employer


def verify_rei_line(db, line, item):
    """Recheck evidence and the exact approved amounts at closing, including employer IPS."""
    from .models import PayrollComplianceDetail
    from .salary_data import object_json
    source = approved_rei_line(db, line.employee, item)
    if not source or any(getattr(line, key) != value for key, value in source[0].items()):
        raise ValueError("La línea de nómina difiere del recibo REI aprobado o perdió su respaldo.")
    detail = db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id == line.id))
    saved = object_json(item.result_json)
    if not detail or detail.employer_ips != saved["employer_contribution"]:
        raise ValueError("Confirmá la asistencia y el aporte patronal del recibo REI.")
    if "salary_automation" in saved:
        if not source[1] or any(getattr(detail, k) != v for k, v in source[1].items()):
            raise ValueError("La asistencia o los conceptos no coinciden con el recibo mensual aprobado.")
        return
    paid = saved["rei_pdf_evidence"]["days_ips"]
    if source[1]:
        if (detail.days_paid not in (None, paid) or
                any(getattr(detail, key) != value for key, value in source[1].items() if key != "payment_method")):
            raise ValueError("La asistencia a jornal difiere del recibo aprobado.")
    elif (detail.days_paid != paid or not detail.period_start or not detail.period_end
          or detail.days_worked is None or not 0 <= detail.days_worked <= paid
          or detail.hours_worked is None or not 0 <= detail.hours_worked <= detail.days_worked * 24):
        raise ValueError("Conciliá los días remunerados y la asistencia de la nómina con el REI.")
