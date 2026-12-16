"""Conciliación conservadora de novedades para la liquidación salarial.

Los registros de movimientos NO equivalen a un control de asistencia completo.
Nunca se deducen reposos, permisos o vacaciones por inferencia: se requiere
clasificación del pago y aprobación. Las horas son las efectivamente registradas.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import re

from sqlalchemy import or_, select

from .models import CompanyRequest, Employee, EmployeeEvent, LaborOperation, Vacation
from .salary_data import approved_salary
from .labor_calculator import CalculationError


def _payload(raw):
    try:
        obj = json.loads(raw or "{}")
        return obj if isinstance(obj, dict) else {}
    except (ValueError, TypeError):
        return {}


def _days(start, end, first, last):
    start = max(start, first)
    end = min(end, last)
    if end < start:
        return set()
    return {start + timedelta(days=i) for i in range((end - start).days + 1)}


def salary_novelties(db, company_id: int, employee_id: int, period: str, pay_basis: str = "monthly") -> dict:
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", str(period or "")):
        raise ValueError("Seleccioná un mes válido para consultar las novedades.")
    if pay_basis not in {"monthly", "daily"}:
        raise ValueError("Modalidad salarial inválida.")
    year, month = map(int, period.split("-"))
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    entries = []
    warnings = []
    paid = set()
    unpaid = set()
    regular = {}
    unresolved = False
    reposo_review = False
    reposo_present = False
    reposo_calendar = set()
    reposo_sources = []
    rei_pending_reposos = []
    attendance_ambiguous = False

    operations = db.scalars(select(LaborOperation).where(
        LaborOperation.company_id == company_id,
        LaborOperation.employee_id == employee_id,
        LaborOperation.operation_type.in_(("discipline", "hours", "reposo")),
        LaborOperation.effective_date <= last,
        # Without an end date the movement lasts one day, so old undated
        # records cannot intersect this month. Filter before loading payloads.
        or_(LaborOperation.end_date >= first,
            LaborOperation.end_date.is_(None) & (LaborOperation.effective_date >= first)),
        LaborOperation.status != "Anulado",
    ).order_by(LaborOperation.effective_date, LaborOperation.id)).all()
    for op in operations:
        data = _payload(op.payload_json)
        when = _days(op.effective_date, op.end_date or op.effective_date, first, last)
        if not when:
            continue
        if op.operation_type == "hours":
            if op.status != "Aprobado":
                unresolved = True
                entries.append({"type": "Horas", "title": op.title, "status": op.status,
                                "days": len(when), "detail": "Jornada pendiente de aprobación", "id": f"operacion:{op.id}"})
                continue
            try:
                hrs = Decimal(str(data.get("regular_hours") or "0"))
                if not hrs.is_finite() or hrs < 0 or hrs > 24:
                    raise ValueError
            except (ValueError, ArithmeticError):
                unresolved = True
                entries.append({"type": "Horas", "title": op.title, "status": op.status,
                                "days": 1, "detail": "Registro de horas inválido; revisión obligatoria",
                                "id": f"operacion:{op.id}"})
                continue
            if hrs > 0:
                if op.effective_date in regular or (op.end_date and op.end_date != op.effective_date):
                    attendance_ambiguous = True
                regular[op.effective_date] = regular.get(op.effective_date, Decimal(0)) + hrs
            entries.append({"type": "Horas", "title": op.title, "status": op.status,
                            "days": 1, "detail": f"{hrs} h ordinarias registradas", "id": f"operacion:{op.id}"})
            continue

        subtype = str(data.get("subtype") or "").strip()
        is_reposo = op.operation_type == "reposo" or subtype == "Reposo"
        if is_reposo:
            reposo_present = True
            if reposo_calendar & when:
                unresolved = reposo_review = True
                warnings.append("Hay reposos superpuestos. Conciliá sus fechas antes de liquidar.")
            reposo_calendar.update(when)
            reposo_sources.append((op.id, op.effective_date.isoformat(), str(op.end_date), op.status,
                                    hashlib.sha256((op.payload_json or "").encode()).hexdigest()))
            if subtype != "Reposo" or not op.end_date:
                unresolved = reposo_review = True
                warnings.append("Reposo sin clasificación o fechas completas; revisión obligatoria.")
                continue
        if subtype == "Amonestación":
            entries.append({"type": subtype, "title": op.title, "status": op.status,
                            "days": len(when), "detail": "No genera descuento automático", "id": f"operacion:{op.id}"})
            continue
        if subtype not in {"Permiso", "Suspensión", "Reposo", "Ausencia", "Licencia"}:
            unresolved = True
            warnings.append(f"Revisar la clasificación de la novedad #{op.id}.")
            continue
        treatment = str(data.get("pay_treatment") or "review")
        partial_hours = data.get("quantity") not in ("", None, 0, 0.0, "0")
        authorized = op.status == "Aprobado"
        if (is_reposo and subtype == "Reposo" and op.end_date and not partial_hours
                and op.status in {"Registrado", "Aprobado"} and treatment in {"ips", "review"}):
            rei_pending_reposos.append(len(when))
        detail = {
            "paid": "Remunerado; no se descuenta",
            "unpaid": "Sin goce de sueldo, sujeto a revisión",
            "ips": "Reposo/subsidio IPS; verificar obligación patronal",
            "review": "Tratamiento salarial pendiente",
        }.get(treatment, "Tratamiento salarial pendiente")
        if is_reposo:
            reposo_present = True
            detail += " · REI: " + str(data.get("rei_status") or "Pendiente de verificar")
        if not authorized or treatment in {"ips", "review"} or partial_hours:
            if is_reposo:
                reposo_review = True
            unresolved = True
            if partial_hours:
                detail += " · Horas parciales: no convertir a días completos"
        elif treatment == "split" and is_reposo:
            try:
                a = date.fromisoformat(data["reposo_unpaid_start"])
                b = date.fromisoformat(data["reposo_unpaid_end"])
                if not op.effective_date <= a <= b <= op.end_date or not data.get("reason"):
                    raise ValueError
                excluded = _days(a,b,first,last)
                unpaid.update(excluded)
                paid.update(when-excluded)
                detail += f" · {len(excluded)} días sin remuneración patronal; {len(when-excluded)} a cargo del empleador"
            except (ValueError, TypeError, KeyError):
                unresolved = reposo_review = True
        elif treatment == "paid":
            paid.update(when)
        elif treatment == "unpaid":
            unpaid.update(when)
        else:
            unresolved = True
        entries.append({"type": subtype, "title": op.title, "status": op.status,
                        "days": len(when), "detail": detail, "id": f"operacion:{op.id}"})

    vacations = db.scalars(select(Vacation).where(
        Vacation.employee_id == employee_id,
        Vacation.status.in_(("Aprobada", "Completada")),
        Vacation.start_date.is_not(None), Vacation.end_date.is_not(None),
        Vacation.start_date <= last, Vacation.end_date >= first,
    ).order_by(Vacation.start_date, Vacation.id)).all()
    for item in vacations:
        when = _days(item.start_date, item.end_date, first, last)
        if reposo_calendar & when:
            unresolved = reposo_review = True
            warnings.append("Un reposo coincide con vacaciones; conciliá ambos movimientos.")
        paid.update(when)
        from .salary_month_defaults import current_date
        payment_note = (
            f" · Pago con fecha futura: Gs. {item.paid_amount:,} "
            f"(previsto para el {item.payment_date:%d/%m/%Y}); no acredita pago"
            if item.paid_amount is not None and item.payment_date and item.payment_date > current_date() else
            f" · Recibo documentado: Gs. {item.paid_amount:,} "
            f"(pagado el {item.payment_date:%d/%m/%Y})"
            if item.paid_amount is not None and item.payment_date else
            " · Importe/fecha de pago pendiente de conciliación en Vacaciones"
        )
        entries.append({"type": "Vacaciones", "title": f"Período {item.period_year}",
                        "status": item.status, "days": len(when),
                        "detail": "Descanso remunerado; no equivale a horas trabajadas" + payment_note,
                        "id": f"vacaciones:{item.id}"})

    requests = db.scalars(select(CompanyRequest).where(
        CompanyRequest.company_id == company_id,
        CompanyRequest.employee_id == employee_id,
        CompanyRequest.status == "Aplicada",
        CompanyRequest.start_date.is_not(None), CompanyRequest.end_date.is_not(None),
        CompanyRequest.start_date <= last, CompanyRequest.end_date >= first,
    ).order_by(CompanyRequest.id)).all()
    for item in requests:
        kind = (item.request_type or "").strip().lower()
        if kind in {"permiso/licencia", "permiso", "licencia"}:
            when = _days(item.start_date, item.end_date, first, last)
            unresolved = True  # Las solicitudes antiguas no identifican el tratamiento salarial.
            entries.append({"type": "Permiso/licencia", "title": item.leave_type or "Permiso",
                            "status": item.status, "days": len(when),
                            "detail": "Solicitud aplicada; confirmar remuneración y horas", "id": f"solicitud:{item.id}"})
        elif kind == "vacaciones":
            # El movimiento de la solicitud puede actualizar un registro de Vacation;
            # union por día, sin sumar dos veces el mismo descanso.
            when = _days(item.start_date, item.end_date, first, last)
            if reposo_calendar & when:
                unresolved = reposo_review = True
                warnings.append("Un reposo coincide con una solicitud de vacaciones aplicada; conciliá ambos movimientos.")
            paid.update(when)
            entries.append({"type": "Vacaciones", "title": f"Solicitud #{item.id}",
                            "status": item.status, "days": len(when),
                            "detail": "Descanso remunerado, sin doble cómputo", "id": f"solicitud:{item.id}"})

    # Los reposos históricos en línea de tiempo son texto libre, no contienen una
    # duración normalizada fiable: alertar, nunca deducir una jornada de ahí.
    legacy_events = db.scalars(select(EmployeeEvent).where(
        EmployeeEvent.employee_id == employee_id,
        EmployeeEvent.effective_date >= first, EmployeeEvent.effective_date <= last,
        EmployeeEvent.event_type.in_(("Reposo", "Ausencia", "Permiso")),
    )).all()
    for event in legacy_events:
        if event.event_type == "Permiso" and "mediante solicitud #" in (event.title or ""):
            continue  # Ya se consultó la solicitud aplicada.
        unresolved = True
        if event.event_type == "Reposo":
            reposo_present = reposo_review = True
        entries.append({"type": event.event_type, "title": event.title,
                        "status": "Histórico", "days": None,
                        "detail": "Revisar fechas y respaldo; no se descuenta automáticamente",
                        "id": f"evento:{event.id}"})

    attendance_conflict = any(hours > 24 for hours in regular.values()) or bool(set(regular) & (paid | unpaid | reposo_calendar))
    if attendance_conflict:
        unresolved = True
        if set(regular) & reposo_calendar:
            reposo_review = True
        warnings.append("La asistencia coincide con descansos/ausencias o supera 24 horas en una fecha. Revisá los registros antes de usarla.")
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company_id:
        raise ValueError("El funcionario no corresponde a la empresa seleccionada.")
    partial_employment = employee.admission_date > first or bool(employee.termination_date and employee.termination_date < last)
    if partial_employment:
        warnings.append("Ingreso o egreso dentro o fuera del mes: revisá el período efectivo del vínculo; no se propone una base completa de 30 días.")
    conflict = paid & unpaid
    if conflict:
        unresolved = True
        warnings.append(f"{len(conflict)} fecha(s) figuran a la vez como descanso remunerado y ausencia sin goce. Conciliá los registros.")
    effective_unpaid = unpaid - paid
    full_unpaid = len(effective_unpaid) == monthrange(year, month)[1]
    month31 = monthrange(year, month)[1] == 31 and bool(effective_unpaid) and not full_unpaid
    month31_reconciliation = None
    if month31 and pay_basis == "monthly":
        warnings.append("Mes de 31 días: revisar personalmente la correspondencia con la base mensual de 30 antes de descontar.")
        if pay_basis == "monthly" and not unresolved and not conflict and not partial_employment:
            # Two arithmetic references only. Neither proves the official day
            # convention, actual attendance, or the amount owed by the employer.
            month31_reconciliation = {
                "calendar_days": 31,
                "unpaid_calendar_days": len(effective_unpaid),
                "remaining_calendar_days": 31 - len(effective_unpaid),
                "monthly_base": 30,
                "candidate_paid_days": sorted({max(0, 30 - len(effective_unpaid)),
                                               min(30, 31 - len(effective_unpaid))}),
                "requires_verified_evidence": True,
            }
            warnings.append("Contrastá los días y el salario real con la planilla REI y el tratamiento aprobado; no se aplica ninguna de las referencias automáticamente.")
    if unresolved:
        warnings.append("Hay movimientos sin aprobación, pago definido o fechas completas. No se aplican descuentos sobre ellos.")
    if not regular:
        warnings.append("No hay una asistencia diaria aprobada completa: no se pueden inferir horas ordinarias ni días efectivos.")
    if regular:
        warnings.append("Las horas registradas pueden ser parciales; confirmá que toda la asistencia del período esté cargada.")

    suggested = ((0 if full_unpaid else 30 - len(effective_unpaid))
                 if pay_basis == "monthly" and effective_unpaid and not unresolved and not month31 and not conflict and not partial_employment
                 else None)
    if suggested is not None:
        suggested = max(0, suggested)
    items = [{"date": day.isoformat(), "hours": str(value)} for day, value in sorted(regular.items())]
    result = {
        "period": period, "pay_basis": pay_basis, "events": entries,
        "unpaid_days": len(effective_unpaid), "paid_leave_days": len(paid),
        "observed_worked_days": len(regular), "observed_ordinary_hours": str(sum(regular.values(), Decimal(0))),
        "daily_attendance": items, "suggested_paid_days": suggested,
        "can_apply_paid_days": suggested is not None,
        "requires_review": unresolved or bool(conflict) or (month31 and pay_basis == "monthly") or partial_employment,
        "warnings": warnings,
    }
    if reposo_present:
        result["reposo_present"] = True
        result["reposo_sources_sha256"] = hashlib.sha256(json.dumps(reposo_sources).encode()).hexdigest()
        if pay_basis == "daily":
            warnings.append("Usá el jornal pactado y confirmá la asistencia completa. No se restan días calendario al jornal.")
            result["daily_reposo_eligible"] = (
                not result["requires_review"] and not attendance_ambiguous and not paid
                and 1 <= len(regular) <= 26 and effective_unpaid == reposo_calendar
                and all(entry["type"] in {"Reposo", "Horas"} for entry in entries)
            )
        if reposo_review or result["requires_review"] or (effective_unpaid and suggested is None):
            result["reposo_requires_review"] = True
    # Only coherent, complete reposo intervals may support a provisional REI draft.
    # Neither internal approval nor the REI plan proves payment of a subsidy.
    if (pay_basis == "monthly" and last.day == 30 and rei_pending_reposos
            and len(rei_pending_reposos) == len(entries) == len(reposo_sources) == len(operations)
            and sum(rei_pending_reposos) == len(reposo_calendar)
            and not paid and not unpaid and not regular and not attendance_conflict
            and not partial_employment):
        result["rei_pending_reposo_days"] = len(reposo_calendar)
        result["rei_pending_reposos"] = [{"id": op.id, "start": op.effective_date.isoformat(),
            "end": op.end_date.isoformat(), "status": op.status} for op in operations]
    if month31_reconciliation is not None:
        result["month31_reconciliation"] = month31_reconciliation
    if pay_basis == "daily" and not reposo_present:
        result["daily_reposo_eligible"] = (
            not result["requires_review"] and not attendance_ambiguous and 1 <= len(regular) <= 26
            and all(entry["type"] == "Horas" for entry in entries)
        )
    result["fingerprint"] = hashlib.sha256(
        json.dumps(result, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    result["can_apply_attendance"] = bool(regular) and not attendance_conflict and not partial_employment
    result["advance_proposal"] = salary_advance_proposal(db, company_id, employee_id, period)
    return result


def apply_automatic_salary_novelties(db, employee, data, proposal):
    """Apply only documented sources in a new salary; preserve explicit historical reconciliation."""
    if data.get("attendance_source_id") or data.get("rectifies_record_id") or approved_salary(db, employee.company_id, employee.id, data.get("month")):
        return
    from .models import Payroll, PayrollLine
    if proposal["advance_proposal"]["can_auto_apply"] and db.scalar(select(PayrollLine.id).join(Payroll).where(Payroll.company_id==employee.company_id,Payroll.period==data.get("month"),Payroll.status=="Cerrada",PayrollLine.employee_id==employee.id)):
        raise CalculationError("Existe nómina cerrada del período; no se reaplican anticipos.","advances")
    data["auto_novelties_checked"] = "on"
    if proposal["can_apply_paid_days"] and data.get("novelties_applied") != "on" and data.get("novelties_attendance_confirmed") != "on":
        data["days_paid"] = str(proposal["suggested_paid_days"])
        data["novelties_applied"] = "on"
        data["novelties_fingerprint"] = proposal["fingerprint"]
    advances = proposal["advance_proposal"]
    if advances["can_auto_apply"] and data.get("advances_confirmed") != "on":
        try:
            existing = Decimal(str(data.get("advances") or "0"))
        except (ValueError, ArithmeticError):
            raise CalculationError("Importe de anticipo inválido.", "advances") from None
        if existing not in (0, advances["total"]):
            raise CalculationError("El anticipo manual difiere del registrado como entregado. Conciliá el importe para no duplicarlo.", "advances")
        data["advances"] = str(advances["total"])
        data["discount_reason"] = data.get("discount_reason") or "Anticipos entregados: " + ", ".join("#"+str(r["id"]) for r in advances["rows"])
        data["advances_confirmed"] = "on"
        data["advances_auto"] = "on"
        data["advances_fingerprint"] = advances["fingerprint"]


def salary_advance_proposal(db, company_id, employee_id, period):
    """Only pending advances explicitly assigned to the selected deduction month.

    A pending operation is not itself evidence of disbursement. A user must
    confirm the actual delivery before using the proposal. Never change status.
    """
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", str(period or "")):
        raise ValueError("Seleccioná un mes válido para consultar anticipos.")
    year, month = map(int, period.split("-"))
    last = date(year, month, monthrange(year, month)[1])
    records = db.scalars(select(LaborOperation).where(
        LaborOperation.company_id == company_id,
        LaborOperation.employee_id == employee_id,
        LaborOperation.operation_type == "advance",
        LaborOperation.status != "Anulado",
    ).order_by(LaborOperation.id)).all()
    rows, warnings = [], []
    for op in records:
        payload = _payload(op.payload_json)
        assigned = str(payload.get("deduction_period") or "").strip()
        if assigned != period:
            if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", assigned) and op.effective_date.strftime("%Y-%m") == period:
                warnings.append(f"Anticipo #{op.id}: falta definir el mes de descuento.")
            continue
        if op.status not in {"Pendiente","Entregado"} or op.effective_date > last or not op.amount or op.amount < 0:
            warnings.append(f"Anticipo #{op.id}: ya descontado, fecha o importe incompatible; revisión manual.")
            continue
        rows.append({"id": op.id, "amount": int(op.amount), "date": op.effective_date.isoformat(),
                     "title": op.title, "payment_method": str(payload.get("payment_method") or ""),
                     "delivered": op.status == "Entregado"})
    existing = approved_salary(db, company_id, employee_id, period)
    if existing:
        warnings.append("Ya hay un salario aprobado para el mes. Revisá su recibo y rectificá si corresponde; no se reaplican anticipos automáticamente.")
    # Two identical records are not silently aggregated: inspect source receipts.
    keys = [(row["date"], row["amount"], row["payment_method"]) for row in rows]
    if len(keys) != len(set(keys)):
        warnings.append("Hay anticipos de igual fecha, importe y medio de entrega; revisá posibles duplicados.")
    result = {"company_id": company_id, "employee_id": employee_id, "period": period,
              "rows": rows, "total": sum(row["amount"] for row in rows), "warnings": warnings,
              "can_apply": bool(rows) and not warnings}
    from .salary_month_defaults import current_date
    result["can_auto_apply"] = result["can_apply"] and all(row["delivered"] and row["payment_method"] and date.fromisoformat(row["date"]) <= current_date() for row in rows)
    result["fingerprint"] = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return result


def verify_advance_proposal(db, company_id, employee_id, data, *, lock=False):
    if data.get("advances_confirmed") != "on":
        return None
    # Serialize competing automatic approvals for this employee.
    if lock:
        employee = db.scalar(select(Employee).where(Employee.id == employee_id,
            Employee.company_id == company_id).with_for_update())
        if not employee:
            raise CalculationError("No se pudo validar el legajo del anticipo.", "advances")
    try:
        proposal = salary_advance_proposal(db, company_id, employee_id, str(data.get("month") or ""))
    except ValueError as exc:
        raise CalculationError(str(exc), "month") from None
    if (not proposal["can_apply"] or (data.get("advances_auto") == "on" and not proposal["can_auto_apply"]) or proposal["fingerprint"] != data.get("advances_fingerprint")
            or str(proposal["total"]) != str(data.get("advances") or "")):
        raise CalculationError("Los anticipos o la liquidación vigente cambiaron. Revisá los registros antes de aplicar o aprobar.", "advances")
    return proposal
