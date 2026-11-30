from __future__ import annotations

import inspect
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import main as core
from .labor_rules import (
    aguinaldo_amount,
    validate_date_range,
    validate_vacation_usage,
    vacation_amount,
    vacation_entitlement_days,
)
from .models import Branch, CalculationRecord, Employee, Payroll, PayrollLine, PayrollComplianceDetail, User
from .labor_calculator import CalculationError, amount as round_gs, number
from .period_coverage import current_paraguay_date
from .salary_history import salary_at

app = core.app


def _take_route(path: str, method: str):
    method = method.upper()
    endpoint = None
    kept = []
    for route in app.router.routes:
        methods = getattr(route, "methods", set()) or set()
        if getattr(route, "path", None) == path and method in methods:
            endpoint = getattr(route, "endpoint", None)
            continue
        kept.append(route)
    app.router.routes[:] = kept
    if endpoint is None:
        raise RuntimeError(f"No se encontró la ruta que v2.4 necesita reforzar: {method} {path}")
    return endpoint


async def _invoke(endpoint, **kwargs):
    result = endpoint(**kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _clean(value, limit: int = 500) -> str:
    return str(value or "").strip()[:limit]


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value or "").strip())
    except (TypeError, ValueError):
        return default


def _float(value, default: float = 0.0) -> float:
    try:
        return float(str(value or "").strip().replace(",", "."))
    except (TypeError, ValueError):
        return default


def _date(value) -> date | None:
    text = _clean(value, 20)
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _error(path: str, message: str, modal: str = "") -> RedirectResponse:
    separator = "&" if "?" in path else "?"
    target = f"{path}{separator}form_error={quote(message)}"
    if modal:
        target += f"&open={quote(modal)}"
    return RedirectResponse(target, status_code=303)


def _valid_email(value: str) -> bool:
    if not value:
        return True
    if len(value) > 180 or value.count("@") != 1:
        return False
    local, domain = value.rsplit("@", 1)
    return bool(local and "." in domain and not domain.startswith(".") and not domain.endswith("."))


_original_create_company = _take_route("/app/companies", "POST")
_original_create_employee = _take_route("/app/employees", "POST")
_original_create_vacation = _take_route("/app/vacations", "POST")
_take_route("/app/calculations", "POST")
_take_route("/app/payrolls/{payroll_id}/lines/{line_id}", "POST")


@app.post("/app/companies")
async def create_company_v24(
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    form = await request.form()
    legal_name = _clean(form.get("legal_name"), 200)
    ruc = _clean(form.get("ruc"), 40)
    email = _clean(form.get("email"), 180).lower()
    if len(legal_name) < 2:
        return _error("/app/companies", "Ingresá una razón social válida.", "companyModal")
    if len(ruc) < 5 or not any(char.isdigit() for char in ruc):
        return _error("/app/companies", "Revisá el RUC. Debe contener una identificación válida.", "companyModal")
    if email and not _valid_email(email):
        return _error("/app/companies", "El correo de la empresa no tiene un formato válido.", "companyModal")
    return await _invoke(
        _original_create_company,
        legal_name=legal_name,
        trade_name=_clean(form.get("trade_name"), 160),
        ruc=ruc,
        city=_clean(form.get("city"), 100),
        address=_clean(form.get("address"), 240),
        phone=_clean(form.get("phone"), 60),
        email=email,
        legal_representative=_clean(form.get("legal_representative"), 180),
        ips_employer_number=_clean(form.get("ips_employer_number"), 80),
        mtess_employer_number=_clean(form.get("mtess_employer_number"), 80),
        responsible_name=_clean(form.get("responsible_name"), 160),
        user=user,
        db=db,
    )


@app.post("/app/employees")
async def create_employee_v24(
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(core.get_db),
):
    form = await request.form()
    company_id = _int(form.get("company_id"))
    company = core.company_allowed(db, user, company_id)
    full_name = _clean(form.get("full_name"), 180)
    document_number = _clean(form.get("document_number"), 40)
    position = _clean(form.get("position"), 140)
    birth_date = _date(form.get("birth_date"))
    admission_date = _date(form.get("admission_date"))
    branch_id = _int(form.get("branch_id")) or None
    base_salary = _int(form.get("base_salary"), -1)
    email = _clean(form.get("email"), 180).lower()

    if len(full_name) < 3:
        return _error(f"/app/employees?company_id={company.id}", "Ingresá el nombre completo del funcionario.", "employeeModal")
    if len(document_number) < 3:
        return _error(f"/app/employees?company_id={company.id}", "Ingresá una cédula o documento válido.", "employeeModal")
    if not position:
        return _error(f"/app/employees?company_id={company.id}", "Indicá el cargo del funcionario.", "employeeModal")
    if admission_date is None:
        return _error(f"/app/employees?company_id={company.id}", "Indicá una fecha de ingreso válida.", "employeeModal")
    if birth_date and birth_date >= admission_date:
        return _error(f"/app/employees?company_id={company.id}", "La fecha de nacimiento debe ser anterior al ingreso.", "employeeModal")
    if base_salary < 0:
        return _error(f"/app/employees?company_id={company.id}", "El salario base no puede ser negativo.", "employeeModal")
    if email and not _valid_email(email):
        return _error(f"/app/employees?company_id={company.id}", "El correo del funcionario no tiene un formato válido.", "employeeModal")
    if branch_id:
        branch = db.get(Branch, branch_id)
        if not branch or branch.company_id != company.id:
            return _error(f"/app/employees?company_id={company.id}", "La sucursal seleccionada no pertenece a la empresa.", "employeeModal")

    return await _invoke(
        _original_create_employee,
        company_id=company.id,
        full_name=full_name,
        document_number=document_number,
        birth_date=birth_date,
        position_name=position,
        admission_date=admission_date,
        contract_type=_clean(form.get("contract_type"), 80) or "Tiempo indefinido",
        payment_frequency=_clean(form.get("payment_frequency"), 40) or "Mensual",
        base_salary=base_salary,
        email=email,
        phone=_clean(form.get("phone"), 60),
        address=_clean(form.get("address"), 240),
        notes=_clean(form.get("notes"), 3000),
        branch_id=branch_id,
        ips_contributor=form.get("ips_contributor"),
        user=user,
        db=db,
    )


@app.post("/app/vacations")
async def create_vacation_v24(
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(core.get_db),
):
    form = await request.form()
    employee_id = _int(form.get("employee_id"))
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Funcionario no encontrado.")
    period_year_raw = _clean(form.get("period_year"), 10)
    try:
        period_year = int(period_year_raw) if period_year_raw else date.today().year
    except ValueError:
        return _error("/app/vacations", "Ingresá un año válido para el periodo.", "vacationModal")
    if period_year < 1990 or period_year > date.today().year + 2:
        return _error("/app/vacations", "Revisá el año del periodo.", "vacationModal")
    reference_date = date(period_year, 12, 31)
    suggestion = vacation_entitlement_days(employee.admission_date, reference_date)
    entitled_raw = _clean(form.get("entitled_days"), 10)
    used_raw = _clean(form.get("used_days"), 10)
    try:
        entitled_days = int(entitled_raw) if entitled_raw else int(suggestion.value)
        used_days = int(used_raw) if used_raw else 0
    except ValueError:
        return _error("/app/vacations", "Ingresá cantidades enteras para los días concedidos y utilizados.", "vacationModal")
    if entitled_days > 365 or used_days > 365:
        return _error("/app/vacations", "Los días concedidos y utilizados deben estar entre 0 y 365.", "vacationModal")
    usage_error = validate_vacation_usage(entitled_days, used_days)
    if usage_error:
        return _error("/app/vacations", usage_error, "vacationModal")
    start_raw = _clean(form.get("start_date"), 20)
    end_raw = _clean(form.get("end_date"), 20)
    start_date = _date(start_raw)
    end_date = _date(end_raw)
    if start_raw and start_date is None:
        return _error("/app/vacations", "La fecha de inicio no es válida.", "vacationModal")
    if end_raw and end_date is None:
        return _error("/app/vacations", "La fecha de fin no es válida.", "vacationModal")
    if (start_date is None) != (end_date is None):
        return _error("/app/vacations", "Indicá ambas fechas de vacaciones o dejá ambas vacías.", "vacationModal")
    range_error = validate_date_range(start_date, end_date)
    if range_error:
        return _error("/app/vacations", range_error, "vacationModal")
    if start_date and start_date < employee.admission_date:
        return _error("/app/vacations", "La fecha de inicio no puede ser anterior al ingreso del funcionario.", "vacationModal")
    status_value = _clean(form.get("status"), 30) or "Pendiente"
    if status_value not in {"Pendiente", "Aprobada", "Completada"}:
        return _error("/app/vacations", "Seleccioná un estado válido para las vacaciones.", "vacationModal")
    if status_value in {"Aprobada", "Completada"} and (not start_date or not end_date):
        return _error("/app/vacations", "Para vacaciones aprobadas o completadas indicá las fechas de inicio y fin.", "vacationModal")
    if status_value != "Completada" and used_days:
        return _error("/app/vacations", "Solo las vacaciones completadas pueden registrar días ya utilizados.", "vacationModal")
    if status_value == "Completada":
        if used_days <= 0:
            return _error("/app/vacations", "Para completar el registro indicá los días efectivamente utilizados.", "vacationModal")
        if end_date and end_date > date.today():
            return _error("/app/vacations", "Una vacación completada no puede finalizar en una fecha futura.", "vacationModal")
    from .vacation_control import duplicate_go
    if duplicate_go(db, employee.id, start_date, end_date, status_value):
        return _error("/app/vacations", "Ya existe un goce aprobado o completado con las mismas fechas. Revisá el movimiento existente.", "vacationModal")
    paid_amount = _clean(form.get("paid_amount"), 30)
    payment_date = _clean(form.get("payment_date"), 20)
    if paid_amount and (not paid_amount.isascii() or not paid_amount.isdigit() or not 0 < int(paid_amount) <= 1000000000000):
        return _error("/app/vacations", "Ingresá un importe vacacional entero positivo.", "vacationModal")
    if (payment_date and _date(payment_date) is None) or (paid_amount and not payment_date):
        return _error("/app/vacations", "Registrá la fecha real válida del pago vacacional.", "vacationModal")
    notes = _clean(form.get("notes"), 3000)
    if suggestion.value and entitled_days != int(suggestion.value):
        control = f"Referencia automática art. 218: {int(suggestion.value)} días; registro manual: {entitled_days} días."
        notes = f"{notes}\n{control}".strip()
    return await _invoke(
        _original_create_vacation,
        employee_id=employee.id,
        period_year=period_year,
        entitled_days=entitled_days,
        used_days=used_days,
        start_date=start_date,
        end_date=end_date,
        status_value=status_value,
        notes=notes,
        paid_amount=paid_amount,
        payment_date=payment_date,
        user=user,
        db=db,
    )


@app.post("/app/calculations")
async def save_calculation_v24(
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(core.get_db),
):
    form = await request.form()
    calculation_type = _clean(form.get("calculation_type"), 60)
    if calculation_type not in {"salary", "hours", "aguinaldo", "vacation", "notice"}:
        raise HTTPException(400, "Tipo de cálculo inválido.")
    company_id = _int(form.get("company_id"))
    company = core.company_allowed(db, user, company_id)
    employee_id = _int(form.get("employee_id")) or None
    employee = db.get(Employee, employee_id) if employee_id else None
    if employee_id and not employee:
        raise HTTPException(404, "Funcionario no encontrado.")
    if employee and employee.company_id != company.id:
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")

    notice_inputs = notice_result = None
    if calculation_type == "notice":
        from .notice_service import NoticeError, prepare_notice
        try:
            notice_inputs, notice_result = prepare_notice(db, employee, user, form)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except NoticeError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None

    try:
        for key in ("gross", "other_income", "other_discount", "total_remunerations", "ips_base") + (() if calculation_type == "notice" else ("salary",)):
            number(form, key, maximum="2147483647")
        for key in ("monthly_hours", "hours_quantity", "multiplier", "days"):
            if calculation_type == "notice" and key == "days":
                continue  # Automatic days are server-calculated, never trusted from the form.
            if _clean(form.get(key)):
                number(form, key, maximum="10000", decimals=4)
        if _clean(form.get("monthly_hours")) and number(form, "monthly_hours", decimals=4) == 0:
            raise CalculationError("Las horas mensuales deben ser mayores que cero.")
    except CalculationError as exc:
        raise HTTPException(422, str(exc))
    gross = int(number(form, "gross", maximum="2147483647"))
    other_income = int(number(form, "other_income", maximum="2147483647"))
    other_discount = int(number(form, "other_discount", maximum="2147483647"))
    salary = int(number(form, "salary", maximum="2147483647")) if calculation_type != "notice" else 0
    monthly_hours = max(1.0, _float(form.get("monthly_hours"), 240))
    hours_quantity = max(0.0, _float(form.get("hours_quantity"), 0))
    multiplier = max(0.0, _float(form.get("multiplier"), 1))
    total_remunerations = int(number(form, "total_remunerations", maximum="2147483647"))
    days = max(0.0, _float(form.get("days"), 0))
    if employee:
        current_salary = salary_at(db, employee, current_paraguay_date())
        salary = salary or current_salary
        gross = gross or current_salary

    inputs: dict = {"calculation_type": calculation_type}
    results: dict = {}
    amount = 0
    if calculation_type == "salary":
        computable = gross + other_income
        apply_ips = form.get("apply_ips") == "on" and (not employee or employee.ips_contributor)
        ips_base_raw = _clean(form.get("ips_base"), 30)
        ips_base = int(number(form, "ips_base", maximum="2147483647")) if ips_base_raw else computable
        if apply_ips and ips_base != computable and not _clean(form.get("notes")):
            raise HTTPException(422, "Describí en observaciones el criterio de la base IPS ajustada.")
        rate = core.get_parameter(db, "ips_employee_rate_general", 9)
        ips = round_gs(number({"base": ips_base}, "base") * number({"rate": rate}, "rate", decimals=2) / 100) if apply_ips else 0
        discounts = ips + other_discount
        amount = computable - discounts
        if amount < 0:
            raise HTTPException(422, "Los descuentos superan los haberes. Revisá los importes.")
        inputs.update({"gross": gross, "other_income": other_income, "other_discount": other_discount, "apply_ips": apply_ips, "ips_base": ips_base, "ips_rate": rate})
        # The active v2.4 route replaces core.save_calculation. Preserve the
        # same attendance metadata already exposed by the Salary form, so REOP
        # and REI can reuse it without a second manual entry.
        days_raw = _clean(form.get("days_worked"), 30)
        if days_raw:
            try:
                days_actual = number(form, "days_worked", "jornadas reales", maximum="31")
            except CalculationError as exc:
                raise HTTPException(422, str(exc)) from exc
            if days_actual != int(days_actual):
                raise HTTPException(422, "Las jornadas trabajadas deben ser números enteros.")
            inputs["days_worked"] = int(days_actual)
        hours_raw = _clean(form.get("hours_worked"), 30)
        if hours_raw:
            try:
                hours_actual = number(
                    form, "hours_worked", "horas ordinarias reales", maximum="744", decimals=2
                )
            except CalculationError as exc:
                raise HTTPException(422, str(exc)) from exc
            inputs["hours_worked"] = str(hours_actual)
        actual_method = _clean(form.get("payment_method"), 100)
        if actual_method:
            inputs["payment_method"] = actual_method

        results.update({"gross_computable": computable, "ips_base": ips_base, "ips_employee": ips, "discounts": discounts, "net": amount})
    elif calculation_type == "hours":
        base = salary / monthly_hours
        amount = round_gs(base * hours_quantity * multiplier)
        inputs.update({"salary": salary, "monthly_hours": monthly_hours, "hours_quantity": hours_quantity, "multiplier": multiplier})
        results.update({"hour_value": round_gs(base), "total": amount})
    elif calculation_type == "aguinaldo":
        rule = aguinaldo_amount(total_remunerations)
        amount = int(rule.value)
        inputs.update({"total_remunerations": total_remunerations})
        results.update({"total_remunerations": total_remunerations, "aguinaldo": amount, "legal_basis": rule.legal_basis})
    elif calculation_type == "vacation":
        minimum = core.get_parameter(db, "minimum_monthly_salary_general", 0)
        rule = vacation_amount(salary, minimum, days)
        amount = int(rule.value)
        inputs.update({"salary": salary, "minimum_salary_reference": minimum, "days": days})
        results.update({"base_monthly": max(salary, int(minimum)), "daily_value": round_gs(max(salary, int(minimum)) / 30), "days": days, "total": amount, "legal_basis": rule.legal_basis})
    else:
        inputs.update(notice_inputs)
        results.update(notice_result)
        amount = results["total"]

    if amount > 2147483647:
        raise HTTPException(422, "El resultado supera el límite del historial.")
    item = CalculationRecord(
        company_id=company.id,
        employee_id=employee.id if employee else None,
        calculation_type=calculation_type,
        reference_period=inputs["reference_date"][:7] if calculation_type == "notice" else _clean(form.get("reference_period"), 20),
        input_json=json.dumps(inputs, ensure_ascii=False, separators=(",", ":")),
        result_json=json.dumps(results, ensure_ascii=False, separators=(",", ":")),
        amount=amount,
        status="Revisar",
        source="Calculadora v2.4",
        notes=_clean(form.get("notes"), 3000),
        created_by=user.email,
    )
    db.add(item)
    db.flush()
    core.write_audit(db, user, "crear", "calculo", str(item.id), f"{calculation_type}: {amount}")
    if calculation_type == "notice" and inputs.get("notice_override"):
        override = inputs["notice_override"]
        core.write_audit(db, user, "excepcion_preaviso", "calculo", str(item.id),
                         f"Referencia {inputs['reference_date']}; escala {inputs['notice_proposal']['rule']['code']}; "
                         f"automático {inputs['notice_proposal']['days']} días; excepción {override['days']} días; {override['reason']}")
    db.commit()
    if calculation_type == "notice":
        return RedirectResponse(
            f"/app/calculations?tipo=notice&saved={item.id}&company_id={company.id}&employee_id={employee.id}"
            f"&reference_date={inputs['reference_date']}", status_code=303,
        )
    return RedirectResponse(f"/app/calculations?saved=1&company_id={company.id}", status_code=303)


@app.post("/app/payrolls/{payroll_id}/lines/{line_id}")
async def update_payroll_line_v24(
    payroll_id: int,
    line_id: int,
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(core.get_db),
):
    payroll = db.get(Payroll, payroll_id)
    line = db.get(PayrollLine, line_id)
    if not payroll or not line or line.payroll_id != payroll.id or payroll.company_id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Línea de liquidación no encontrada.")
    if payroll.status == "Cerrada":
        raise HTTPException(409, "La liquidación está cerrada.")
    form = await request.form()
    try:
        inputs = {key: int(number(form, key, maximum="2147483647")) for key in
                  ("base_salary", "overtime", "commissions", "bonuses", "other_income",
                   "absences_discount", "advances", "other_discount")}
        gross = sum(inputs[k] for k in ("base_salary", "overtime", "commissions", "bonuses", "other_income"))
        default_rate = str(line.ips_rate if line.ips_rate is not None else core.get_parameter(db, "ips_employee_rate_general", 9))
        rate = number(form, "ips_rate", "tasa IPS", default=default_rate, maximum="100", decimals=2)
        submitted = _clean(form.get("ips_base"), 30)
        if submitted:
            submitted_base = int(number(form, "ips_base", "base IPS", maximum="2147483647"))
            # Unchanged default from previous gross follows new earnings.
            # A deliberately adjusted base must remain fixed and documented.
            documented_base = bool(_clean(form.get("ips_basis_note"), 300) or line.ips_basis_note)
            # A user who supplies a documented base is explicitly overriding
            # the default gross, even when it equals the previous gross.
            if (line.ips_base == line.gross and submitted_base == line.ips_base
                    and not documented_base):
                base = gross
            else:
                base = submitted_base
        elif line.ips_base is None or line.ips_base == line.gross:
            base = gross
        else:
            base = line.ips_base
        basis_note = _clean(form.get("ips_basis_note"), 300) or line.ips_basis_note or ""
        discount_note = _clean(form.get("other_discount_note"), 300) or line.other_discount_note or ""
        if line.employee.ips_contributor and base != gross and not basis_note:
            raise CalculationError("Explicá el criterio de la base IPS ajustada.")
        if inputs["other_discount"] and not discount_note:
            raise CalculationError("Describí el motivo de los otros descuentos.")
        contribution = round_gs(number({"base":base},"base") * rate / 100) if line.employee.ips_contributor else 0
        discounts = contribution + inputs["absences_discount"] + inputs["advances"] + inputs["other_discount"]
        if gross > 2147483647 or discounts > gross:
            raise CalculationError("Revisá los importes: el neto no puede ser negativo y los haberes deben estar dentro del límite del sistema.")
        days_raw = _clean(form.get("days_worked"), 20)
        days_worked = int(number(form, "days_worked", "jornadas trabajadas", maximum="31")) if days_raw else None
    except CalculationError as exc:
        raise HTTPException(422, str(exc))
    for key, value in inputs.items():
        setattr(line, key, value)
    line.gross, line.ips_employee = gross, contribution
    line.ips_base = base if line.employee.ips_contributor else 0
    line.ips_rate = rate if line.employee.ips_contributor else 0
    line.ips_basis_note, line.other_discount_note = basis_note, discount_note
    line.total_discounts, line.net = discounts, gross - discounts
    detail = db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id == line.id))
    if detail is None:
        detail = PayrollComplianceDetail(payroll_line_id=line.id)
        db.add(detail)
    if days_worked is not None:
        detail.days_worked = days_worked
    # This is the live v2.4 route, which replaces the route in main.py.
    # Employer and employee IPS must use the SAME saved imponible base.
    try:
        employer_rate = Decimal(str(core.get_parameter(db, "ips_employer_rate_general", 16.5)))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HTTPException(422, "Tasa patronal IPS inválida.") from exc
    if not employer_rate.is_finite() or employer_rate < 0 or employer_rate > 100:
        raise HTTPException(422, "Tasa patronal IPS fuera del rango 0 a 100.")
    detail.employer_ips = (
        round_gs(Decimal(line.ips_base) * employer_rate / Decimal("100"))
        if line.employee.ips_contributor else 0
    )
    ips_base = line.ips_base
    core.recalculate_payroll(db, payroll)
    core.write_audit(db, user, "editar", "linea_liquidacion", str(line.id), f"{line.employee.full_name} · base IPS Gs. {ips_base}")
    db.commit()
    return RedirectResponse(f"/app/payrolls/{payroll.id}?saved=1", status_code=303)
