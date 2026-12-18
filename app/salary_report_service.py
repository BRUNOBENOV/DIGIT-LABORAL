from __future__ import annotations

import json
from calendar import monthrange
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo
from io import BytesIO
from html import escape
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from .form_utils import clean_text
from .models import AuditLog, CalculationRecord, Company, CompanyBranding, Employee


def _receipt_logo(company):
    import base64
    from .vacation_receipt import company_logo
    logo=company_logo(company)
    return base64.b64encode(logo).decode("ascii") if logo else ""


SALARY_CALCULATION_TYPES = ("salary", "suite_salary")


_RECEIPT_MONTHS_ES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


def _receipt_long_date(value: date | None) -> str:
    """Formatea fechas reales como el recibo MTESS, sin inferir fechas faltantes."""
    if value is None:
        return "No registrado"
    return f"{value.day:02d} de {_RECEIPT_MONTHS_ES[value.month - 1]} de {value.year}"



def _receipt_issue_datetime(value: datetime | None, fallback: str = "") -> str:
    """Timestamp of the saved liquidation in Paraguay, never proof of payment."""
    if value is None:
        return fallback or "No registrada"
    # The application's persisted naive timestamps are UTC.
    instant = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return instant.astimezone(ZoneInfo("America/Asuncion")).strftime("%Y-%m-%d %H:%M")


def _dict_json(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _whole_amount(value: Any, fallback: int = 0) -> int:
    try:
        # Values are Guaranies, stored as integer units in DIGIT-LABORAL.
        from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
        parsed = Decimal(str(value if value not in (None, "") else fallback))
        if not parsed.is_finite():
            return fallback
        return int(parsed.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (ValueError, TypeError, ArithmeticError):
        return fallback


def _amount_rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, Any]] = []
    for row in value[:100]:
        if not isinstance(row, dict):
            continue
        rows.append({
            "label": clean_text(str(row.get("label") or "Concepto laboral"), max_length=160),
            "amount": max(0, _whole_amount(row.get("amount"))),
            "formula": clean_text(str(row.get("formula") or ""), max_length=240),
            "legal": clean_text(str(row.get("legal") or ""), max_length=160),
        })
    return rows


def _receipt_worked_hours(ordinary, extra_quantities, *, already_total=False, overtime_paid=False):
    """Round the total only for receipt display; never change quantities or infer from money."""
    from decimal import Decimal, ROUND_HALF_UP
    try:
        if ordinary in (None, ""):
            return "No registrado", bool(overtime_paid)
        base = Decimal(str(ordinary))
        if not base.is_finite() or not 0 <= base <= 744:
            raise ValueError
        if already_total:
            return str(base.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), False
        documented = [Decimal(str(value)) for value in extra_quantities if value not in (None, "")]
        if any(not value.is_finite() or not 0 <= value <= 744 for value in documented):
            raise ValueError
        extra = sum(documented, Decimal("0"))
        if base + extra > 744:
            raise ValueError
        if overtime_paid and extra == 0:
            return str(base.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), True
        return str((base + extra).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), False
    except (ValueError, TypeError, ArithmeticError):
        return "Revisar", True


def _salary_receipt_hours(item, inputs, attendance, earnings):
    # The REOP Excel columns are explicitly ordinary and extraordinary hours.
    # A total explicitly identified as such is never added a second time.
    imported = bool(inputs.get("reop_import_sha256")) or item.source == "Importación Excel REOP"
    if imported:
        quantities = [inputs.get("extra_hours")]
    else:
        quantities = [inputs.get("day_extra_hours"), inputs.get("night_extra_hours")]
        if inputs.get("overtime_manual_type") in {"day", "night"}:
            quantities.append(inputs.get("overtime_manual_hours"))
    paid = any(row.get("amount", 0) > 0 and
               ("extraordinari" in row.get("label", "").lower() or "horas extra" in row.get("label", "").lower())
               for row in earnings)
    return _receipt_worked_hours(attendance.get("hours_worked"), quantities,
        already_total=attendance.get("hours_worked_basis") == "total", overtime_paid=paid)


def build_salary_report_model(
    db: Session, item: CalculationRecord, company: Company, employee: Employee
) -> dict[str, Any]:
    """Present the immutable saved calculation; this function never recalculates salary."""
    inputs = _dict_json(item.input_json)
    saved = _dict_json(item.result_json)
    identity = saved.get("identity") if isinstance(saved.get("identity"), dict) else {}
    period = clean_text(str(item.reference_period or saved.get("period") or inputs.get("month") or ""), max_length=20)
    period_start = period_end = None
    period_display = period or "Periodo no registrado"
    if len(period) == 7 and period[4] == "-":
        try:
            period_start = date.fromisoformat(period + "-01")
            period_end = date(period_start.year, period_start.month, monthrange(period_start.year, period_start.month)[1])
            period_display = period_start.strftime("%m/%Y")
        except ValueError:
            period_start = period_end = None

    has_itemized_rows = isinstance(saved.get("earnings"), list) and isinstance(saved.get("deductions"), list)
    if has_itemized_rows:
        earnings = _amount_rows(saved.get("earnings"))
        deductions = _amount_rows(saved.get("deductions"))
        gross = max(0, _whole_amount(saved.get("gross"), sum(row["amount"] for row in earnings)))
        discounts = max(0, _whole_amount(saved.get("discounts"), sum(row["amount"] for row in deductions)))
        net = _whole_amount(saved.get("net"), item.amount)
    else:
        # Compatibility for older calculations, whose result JSON contains totals rather than concept arrays.
        gross_input = max(0, _whole_amount(inputs.get("gross")))
        other_income = max(0, _whole_amount(inputs.get("other_income")))
        ips = max(0, _whole_amount(saved.get("ips_employee")))
        other_discount = max(0, _whole_amount(inputs.get("other_discount")))
        earnings = [
            {"label": "Haberes brutos del período", "amount": gross_input, "formula": "", "legal": ""},
            {"label": "Otros ingresos registrados", "amount": other_income, "formula": "", "legal": ""},
        ]
        deductions = [
            {"label": "Aporte IPS del trabajador", "amount": ips, "formula": "", "legal": ""},
            {"label": "Otros descuentos registrados", "amount": other_discount, "formula": "", "legal": ""},
        ]
        gross = max(0, _whole_amount(saved.get("gross_computable"), gross_input + other_income))
        discounts = max(0, _whole_amount(saved.get("discounts"), ips + other_discount))
        net = _whole_amount(saved.get("net"), item.amount)

    warnings: list[str] = []
    source_warnings = saved.get("warnings", [])
    if isinstance(source_warnings, list):
        warnings.extend(clean_text(str(value), max_length=350) for value in source_warnings if value and str(value).strip())

    employer_name = clean_text(str(identity.get("employer") or inputs.get("employer") or company.legal_name or ""), max_length=220)
    # Current identity corrections belong to the linked employer, not the
    # immutable monetary snapshot. Preserve historical cancelled receipts.
    original_employer_ruc = clean_text(str(identity.get("ruc") or inputs.get("ruc") or ""), max_length=60)
    current_employer_ruc = clean_text(str(company.ruc or ""), max_length=60)
    employer_ruc = (original_employer_ruc or current_employer_ruc) if item.status == "Anulado" else current_employer_ruc
    employer_ruc_corrected = bool(item.status != "Anulado" and original_employer_ruc and current_employer_ruc and original_employer_ruc != current_employer_ruc)
    employee_name = clean_text(str(identity.get("employee") or inputs.get("employee") or employee.full_name or ""), max_length=220)
    employee_ci = clean_text(str(identity.get("ci") or inputs.get("ci") or employee.document_number or ""), max_length=60)
    position = clean_text(str(identity.get("position") or inputs.get("position") or employee.position or ""), max_length=160)

    if not period_start:
        warnings.append("El período no tiene formato AAAA-MM válido. Revisá el cálculo de origen antes de utilizar este documento como recibo.")
    if not employer_name or not employer_ruc:
        warnings.append("Falta el nombre patronal o el RUC en el cálculo y en el legajo.")
    if not employee_name or not employee_ci:
        warnings.append("Falta la identidad documental del funcionario en el cálculo y en el legajo.")
    if not earnings:
        warnings.append("El cálculo guardado no tiene conceptos de haberes para mostrar.")
    if not deductions:
        warnings.append("El cálculo guardado no tiene conceptos de descuentos para mostrar.")
    if sum(row["amount"] for row in earnings) != gross:
        warnings.append("La suma de conceptos de haberes no coincide con el total bruto guardado. Se muestra el total persistido sin recalcularlo.")
    if sum(row["amount"] for row in deductions) != discounts:
        warnings.append("La suma de conceptos de descuentos no coincide con el total guardado. Se muestra el total persistido sin recalcularlo.")
    if gross - discounts != net:
        warnings.append("El bruto menos los descuentos no coincide con el neto persistido. Revisá el cálculo de origen; no se alteraron los importes.")
    if item.status == "Anulado":
        warnings.append("Este cálculo está anulado. La descarga es una copia histórica identificada como ANULADA, no un recibo vigente.")

    # La asistencia y el medio de pago provienen del cálculo guardado o su
    # anexo vinculado, no de valores estimados. Nunca confundir fecha de
    # emisión con fecha efectiva de pago.
    from .salary_data import attendance_data
    attendance = attendance_data(db, item)
    actual_start = actual_end = None
    try:
        start_text = str(attendance.get("period_start") or "")
        end_text = str(attendance.get("period_end") or "")
        if start_text and end_text:
            actual_start, actual_end = date.fromisoformat(start_text), date.fromisoformat(end_text)
            if (period_start and period_end and
                    (actual_start < period_start or actual_end > period_end or actual_end < actual_start)):
                raise ValueError("Fuera de mes")
    except (ValueError, TypeError):
        warnings.append("Las fechas de asistencia vinculada no son válidas para el período. Verificá el anexo.")
        actual_start = actual_end = None
    if actual_start is not None and actual_end is not None:
        period_start, period_end = actual_start, actual_end

    payment_date_raw = (
        attendance.get("payment_date") or saved.get("payment_date") or
        saved.get("paid_on") or inputs.get("payment_date") or inputs.get("paid_on")
    )
    payment_date_display = "No registrada"
    if payment_date_raw:
        try:
            payment_date_display = date.fromisoformat(str(payment_date_raw)).strftime("%d/%m/%Y")
        except (ValueError, TypeError):
            warnings.append("La fecha de pago guardada no es válida y no fue sustituida por la fecha de emisión.")

    def quantity(key: str, fallback: str = "No registrado") -> str:
        value = attendance.get(key)
        if value in (None, ""):
            return fallback
        try:
            from decimal import Decimal
            parsed = Decimal(str(value))
            if not parsed.is_finite() or parsed < 0:
                raise ValueError
            return str(int(parsed)) if parsed == parsed.to_integral_value() else format(parsed.normalize(), "f")
        except (ValueError, ArithmeticError, TypeError):
            warnings.append(f"El campo {key} contiene un valor inválido; revisá la asistencia guardada.")
            return fallback

    from .salary_reop_days import declared_days
    reop_days = declared_days(inputs, attendance, source=item.source)
    receipt_hours, overtime_hours_pending = _salary_receipt_hours(item, inputs, attendance, earnings)
    if overtime_hours_pending:
        warnings.append("Horas extraordinarias sin cantidad verificable; no se estiman a partir de los haberes.")
    pieces_raw = (attendance.get("pieces_or_tasks") if attendance.get("pieces_or_tasks") not in (None, "")
                  else saved.get("pieces_or_tasks", inputs.get("pieces_or_tasks", inputs.get("tasks_count"))))
    pieces_display = clean_text(str(pieces_raw), max_length=90) if pieces_raw not in (None, "") else "No registrado"

    missing_receipt = []
    for key, name in (
        ("days_worked", "días trabajados"),
        ("hours_worked", "horas trabajadas"),
        ("payment_method", "forma de pago"),
        ("payment_date", "fecha real de pago"),
        ("pieces_or_tasks", "piezas o tareas (indicar 0 cuando no corresponde)"),
    ):
        if (attendance.get(key) in (None, "") and
                (key not in {"payment_date", "pieces_or_tasks"} or
                 ((not payment_date_raw) if key == "payment_date" else pieces_raw in (None, "")))):
            missing_receipt.append(name)
    if missing_receipt:
        warnings.append("Datos de recibo pendientes: " + ", ".join(missing_receipt) +
                        ". Completalos desde el anexo del recibo sin recalcular importes.")
    branding = db.scalar(select(CompanyBranding).where(CompanyBranding.company_id == company.id))
    issued_date = clean_text(str(saved.get("issued_date") or ""), max_length=40)
    if not issued_date and item.created_at:
        issued_date = item.created_at.strftime("%d/%m/%Y")
    representative = clean_text(str(company.legal_representative or (branding.signature_name if branding else "") or company.responsible_name or ""), max_length=180)
    payment_method = clean_text(str(attendance.get("payment_method") or identity.get("payment_method") or inputs.get("payment_method") or "No registrado"), max_length=80)

    return {
        "code": f"DL-LS-{item.id:06d}",
        "company_logo": _receipt_logo(company),
        "record_id": item.id,
        "period": period,
        "period_display": period_display,
        "period_start": period_start,
        "period_end": period_end,
        "period_from_display": period_start.strftime("%d/%m/%Y") if period_start else "No registrado",
        "period_to_display": period_end.strftime("%d/%m/%Y") if period_end else "No registrado",
        "period_from_mtess_display": _receipt_long_date(period_start),
        "period_to_mtess_display": _receipt_long_date(period_end),
        "days_worked_display": str(reop_days) if reop_days is not None else "No registrado",
        "actual_days_worked_display": quantity("days_worked"),
        "ordinary_hours_display": quantity("hours_worked"),
        "hours_worked_display": receipt_hours,
        "overtime_hours_pending": overtime_hours_pending,
        "pieces_or_tasks_display": pieces_display,
        "payment_date_display": payment_date_display,
        "issued_date": issued_date or "No registrada",
        "issued_datetime_display": _receipt_issue_datetime(item.created_at, issued_date),
        "employer_name": employer_name,
        "employer_ruc": employer_ruc,
        "original_employer_ruc": original_employer_ruc,
        "employer_ruc_corrected": employer_ruc_corrected,
        "employer_address": company.address or "",
        "employer_city": company.city or "",
        "employer_phone": company.phone or "",
        "ips_employer_number": company.ips_employer_number or "",
        "mtess_employer_number": company.mtess_employer_number or "",
        "representative": representative,
        "employee_name": employee_name,
        "employee_ci": employee_ci,
        "employee_code": employee.employee_code or "",
        "employee_position": position,
        "admission_date": employee.admission_date,
        "payment_method": payment_method,
        "earnings": earnings,
        "deductions": deductions,
        "gross": gross,
        "discounts": discounts,
        "net": net,
        "notes": clean_text(str(item.notes or inputs.get("notes") or ""), max_length=600),
        "warnings": list(dict.fromkeys(warnings)),
        "status": item.status or "Sin estado",
        "created_at": item.created_at,
        "created_by": item.created_by or "",
        "calculation_type": item.calculation_type,
        "source": item.source or "",
        "company_id": company.id,
        "employee_id": employee.id,
        "can_reprint": item.status != "Anulado",
        "is_annulled": item.status == "Anulado",
        "payment_date_iso": date.fromisoformat(str(payment_date_raw)).isoformat() if payment_date_display != "No registrada" else "",
        "partial": bool(saved.get("partial", False)),
    }



def build_payroll_salary_report_model(payroll, line, detail, validated_result: dict[str, Any]) -> dict[str, Any]:
    """Adapt a validated saved payroll line to the existing salary receipt format.

    Do not synthesize a CalculationRecord or a payment date. Payroll references use
    a separate namespace from numbered individual salary calculations.
    """
    identity = validated_result["identity"]
    first = getattr(detail, "period_start", None)
    last = getattr(detail, "period_end", None)

    def quantity(value):
        if value is None or value == "":
            return "No registrado"
        from decimal import Decimal
        return format(Decimal(str(value)).normalize(), "f")

    extra = getattr(detail, "extra_hours", None) if getattr(detail, "extra_hours_documented", False) else None
    receipt_hours, overtime_hours_pending = _receipt_worked_hours(
        getattr(detail, "hours_worked", None), [extra],
        overtime_paid=any(row.get("amount", 0) > 0 and "horas extra" in row.get("label", "").lower()
                          for row in validated_result["earnings"]))
    return {
        "code": f"DL-NM-{payroll.id}-{line.id}",
        "company_logo": _receipt_logo(getattr(payroll,"company",None)),
        "mtess_employer_number": getattr(getattr(payroll,"company",None),"mtess_employer_number","") or "",
        "ips_employer_number": getattr(getattr(payroll,"company",None),"ips_employer_number","") or "",
        "period": payroll.period,
        "employer_name": identity["employer"],
        "employer_ruc": identity["ruc"],
        "employee_name": identity["employee"],
        "employee_ci": identity["ci"],
        "period_from_mtess_display": _receipt_long_date(first),
        "period_to_mtess_display": _receipt_long_date(last),
        "days_worked_display": quantity(getattr(detail, "days_paid", None) if getattr(detail, "days_paid", None) is not None else getattr(detail, "days_worked", None)),
        "actual_days_worked_display": quantity(getattr(detail, "days_worked", None)),
        "ordinary_hours_display": quantity(getattr(detail, "hours_worked", None)),
        "hours_worked_display": receipt_hours,
        "overtime_hours_pending": overtime_hours_pending,
        "pieces_or_tasks_display": quantity(getattr(detail, "pieces_or_tasks", None) or 0) if detail is not None else "No registrado",
        "payment_method": getattr(detail, "payment_method", None) or "No registrado",
        "payment_date_display": "No registrada",
        "issued_datetime_display": _receipt_issue_datetime(payroll.closed_at or payroll.created_at),
        "earnings": validated_result["earnings"],
        "deductions": validated_result["deductions"],
        "gross": validated_result["gross"],
        "discounts": validated_result["discounts"],
        "net": validated_result["net"],
        "is_annulled": False,
        "payroll_calendar_preview": bool(getattr(detail, "calendar_preview", False)),
        "payroll_receipt_status": ("Asistencia y forma de pago previstas; no confirmadas. No acredita pago." if getattr(detail, "calendar_preview", False) else f"Nómina {payroll.status} · pendiente de constancia de pago y firma"),
    }


def salary_report_history(db: Session, item: CalculationRecord) -> list[dict[str, Any]]:
    """Previous saved calculations for the same employee/company/month, oldest to newest."""
    query = select(CalculationRecord).where(
        CalculationRecord.company_id == item.company_id,
        CalculationRecord.employee_id == item.employee_id,
        CalculationRecord.calculation_type.in_(SALARY_CALCULATION_TYPES),
        CalculationRecord.reference_period == item.reference_period,
    ).order_by(CalculationRecord.created_at.asc(), CalculationRecord.id.asc())
    records = list(db.scalars(query.limit(100)))
    if item.id not in {record.id for record in records}:
        records.append(item)
        records.sort(key=lambda record: (record.created_at or datetime.min, record.id))
    return [
        {
            "id": record.id,
            "version": index,
            "current": record.id == item.id,
            "created_at": record.created_at,
            "amount": record.amount,
            "status": record.status,
            "calculation_type": "Motor profesional" if record.calculation_type == "suite_salary" else "Cálculo clásico",
        }
        for index, record in enumerate(records, start=1)
    ]


def build_salary_report_pdf(model: dict[str, Any]) -> bytes:
    """Imprime original y duplicado con referencia DIGIT-LABORAL; sin QR."""
    from .salary_receipt_mtess_style import build_mtess_style_salary_pdf
    return build_mtess_style_salary_pdf(model)
