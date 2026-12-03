"""Period-aware persistence, staged before activating rehires in legacy consumers.

Only a formally closed previous relationship may be prepared here. Nothing in
this module updates Employee, payrolls, leave balances, exit or settlement rows.
The caller owns the transaction and must authorize access to the employee.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Employee, EmployeeExit, EmploymentPeriod, EmploymentPeriodSalary, SalaryHistory


def periods_for_employee(db: Session, employee_id: int):
    return list(db.scalars(select(EmploymentPeriod).where(
        EmploymentPeriod.employee_id == employee_id,
    ).order_by(EmploymentPeriod.admission_date, EmploymentPeriod.id)))


def period_on(periods, day: date):
    """Resolve a single effective period; prepared proposals are never effective."""
    matches = [p for p in periods if p.status in {"Vigente", "Cerrado"}
               and p.admission_date <= day
               and (p.termination_date is None or day <= p.termination_date)]
    if len(matches) > 1:
        raise ValueError("Períodos laborales superpuestos; requiere revisión.")
    return matches[0] if matches else None


def period_salary_on(db: Session, period: EmploymentPeriod, day: date):
    """No fallback to another period or to a person's current salary."""
    if day < period.admission_date or (period.termination_date and day > period.termination_date):
        return None
    return db.scalar(select(EmploymentPeriodSalary.amount).where(
        EmploymentPeriodSalary.employment_period_id == period.id,
        EmploymentPeriodSalary.effective_from >= period.admission_date,
        EmploymentPeriodSalary.effective_from <= day,
    ).order_by(EmploymentPeriodSalary.effective_from.desc()).limit(1))


def prepare_rehire(db: Session, *, employee_id: int, allowed_company_ids,
                   new_admission: date, initial_salary: int, position: str,
                   today: date, actor: str, expected_admission=None, expected_termination=None):
    """Persist a proposal, not an active relationship. Lock to serialize proposals."""
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(allowed_company_ids),
    ).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    if employee.status != "Desvinculado" or employee.company.status == "Archivada":
        raise ValueError("Se requiere un legajo desvinculado en una empresa activa.")
    old_end = employee.termination_date
    if ((expected_admission is not None and employee.admission_date != expected_admission)
            or (expected_termination is not None and old_end != expected_termination)):
        raise ValueError("El vínculo anterior cambió desde la vista previa. Volvé a prevalidar.")
    if old_end is None or employee.admission_date > old_end or not old_end < new_admission <= today:
        raise ValueError("Las fechas del vínculo anterior y del reingreso no son válidas.")
    if type(initial_salary) is not int or not 0 < initial_salary <= 2_147_483_647:
        raise ValueError("El salario inicial debe ser positivo y válido.")
    position = position.strip()
    if not position or len(position) > 140:
        raise ValueError("Ingresá un cargo válido.")
    exits = list(db.scalars(select(EmployeeExit).where(
        EmployeeExit.employee_id == employee.id, EmployeeExit.company_id == employee.company_id,
        EmployeeExit.status != "Cancelado",
    )))
    periods = periods_for_employee(db, employee.id)
    current_exits = [e for e in exits if e.effective_date == old_end]
    if len(current_exits) != 1 or current_exits[0].status != "Efectivo" or current_exits[0].reason == "death":
        raise ValueError("El egreso formal anterior requiere revisión antes de preparar el reingreso.")
    current_exit = current_exits[0]
    for historical in exits:
        if historical.id == current_exit.id:
            continue
        matches = [p for p in periods if p.employee_exit_id == historical.id and
                   p.status == "Cerrado" and p.termination_date == historical.effective_date and
                   p.termination_date < employee.admission_date]
        if len(matches) != 1 or historical.status != "Efectivo" or historical.reason == "death":
            raise ValueError("Existe un egreso histórico sin vínculo cerrado verificable.")
    if db.scalar(select(SalaryHistory.id).where(
        SalaryHistory.employee_id == employee.id, SalaryHistory.effective_from > old_end,
    ).limit(1)) is not None:
        raise ValueError("Existen cambios salariales posteriores al egreso.")
    if any(p.status != "Cerrado" or p.termination_date is None or p.termination_date >= new_admission for p in periods):
        raise ValueError("Existe un período pendiente, vigente o superpuesto.")
    prior = [p for p in periods if p.employee_exit_id == current_exit.id]
    if prior:
        if len(prior) != 1 or prior[0].admission_date != employee.admission_date or prior[0].termination_date != old_end:
            raise ValueError("El período anterior no coincide con el egreso.")
    else:
        if any(p.termination_date >= employee.admission_date for p in periods):
            raise ValueError("El período anterior se superpone con otro registro.")
        # Preserve only actual dated salary evidence from this interval.
        # Same-day changes use the legacy ledger's deterministic latest entry.
        old_period = EmploymentPeriod(employee_id=employee.id, employee_exit_id=current_exit.id,
            admission_date=employee.admission_date, termination_date=old_end,
            seniority_from=None, status="Cerrado", position=employee.position or "",
            source="Ficha y egreso formal", created_by=actor)
        db.add(old_period)
        db.flush()
        history = list(db.scalars(select(SalaryHistory).where(
            SalaryHistory.employee_id == employee.id,
            SalaryHistory.effective_from >= employee.admission_date,
            SalaryHistory.effective_from <= old_end,
        ).order_by(SalaryHistory.effective_from, SalaryHistory.created_at, SalaryHistory.id)))
        by_day = {entry.effective_from: entry for entry in history}
        for day, entry in by_day.items():
            db.add(EmploymentPeriodSalary(employment_period_id=old_period.id,
                effective_from=day, amount=entry.new_salary,
                source=f"Historial salarial #{entry.id}", created_by=actor))
    new_period = EmploymentPeriod(employee_id=employee.id, admission_date=new_admission,
        seniority_from=None, status="Preparado", position=position,
        source="Propuesta reingreso", created_by=actor)
    db.add(new_period)
    db.flush()
    db.add(EmploymentPeriodSalary(employment_period_id=new_period.id,
        effective_from=new_admission, amount=initial_salary,
        source="Salario inicial propuesto", created_by=actor))
    db.flush()
    return new_period


def calculation_period_context(db: Session, *, employee_id: int, allowed_company_ids,
                               period_id: int, reference_date: date):
    """Resolve explicit inputs for a future calculation adapter, fail closed.

    A prepared rehire cannot participate in a calculation. Legal seniority is
    distinct from admission and is never inferred by this adapter. Consumers
    must still scope leave and payroll evidence to the resolved period.
    """
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(allowed_company_ids),
    ))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    periods = periods_for_employee(db, employee.id)
    period = period_on(periods, reference_date)
    if period is None or period.id != period_id:
        raise ValueError("La fecha no pertenece al período laboral seleccionado y vigente o cerrado.")
    if period.employee_exit_id:
        exit_record = db.get(EmployeeExit, period.employee_exit_id)
        if (not exit_record or exit_record.employee_id != employee.id
                or exit_record.company_id != employee.company_id
                or exit_record.status != "Efectivo"
                or exit_record.effective_date != period.termination_date):
            raise ValueError("El egreso no coincide con el período seleccionado.")
    salary = period_salary_on(db, period, reference_date)
    return {
        "employee_id": employee.id, "company_id": employee.company_id,
        "employment_period_id": period.id, "admission_date": period.admission_date,
        "termination_date": period.termination_date, "seniority_from": period.seniority_from,
        "employee_exit_id": period.employee_exit_id, "salary": salary,
        "salary_verified": salary is not None,
        "seniority_verified": period.seniority_from is not None,
    }


def payroll_period_intersections(periods, start: date, end: date):
    """Return actual employment intervals; never prorate or include proposals."""
    if end < start:
        raise ValueError("Rango mensual inválido.")
    result = []
    for period in sorted(periods, key=lambda p: (p.admission_date, p.id)):
        if period.status not in {"Vigente", "Cerrado"}:
            continue
        first, last = max(start, period.admission_date), min(end, period.termination_date or end)
        if first > last:
            continue
        if result and first <= result[-1]["end"]:
            raise ValueError("Períodos superpuestos en la nómina; requiere revisión.")
        result.append({"employment_period_id": period.id, "start": first, "end": last})
    return result


def require_legacy_period_scope(db: Session, employee: Employee, start: date, end: date,
                                *, exact=False, exit_id=None, periods=None):
    """Gate legacy engines that cannot yet distinguish multiple effective links.

    No model rows means normal legacy behavior. Prepared rows never authorize
    calculation or payroll; a single matching closed/current period may continue
    using existing evidence, while any divergence requires an explicit adapter.
    """
    if periods is None:
        periods = periods_for_employee(db, employee.id)
    if not periods:
        return None
    intersections = payroll_period_intersections(periods, start, end)
    if len(intersections) != 1:
        raise ValueError("La fecha no corresponde a un único vínculo laboral efectivo.")
    selected = next(p for p in periods if p.id == intersections[0]["employment_period_id"])
    effective = [p for p in periods if p.status in {"Vigente", "Cerrado"}]
    if len(effective) != 1 or selected.admission_date != employee.admission_date or selected.termination_date != employee.termination_date:
        raise ValueError("El legajo tiene períodos laborales que requieren conciliación antes de calcular.")
    if selected.seniority_from is not None and selected.seniority_from != selected.admission_date:
        raise ValueError("La antigüedad reconocida difiere del ingreso; requiere cálculo por vínculo.")
    if exact and (start != selected.admission_date or (selected.termination_date is not None and end != selected.termination_date)):
        raise ValueError("Las fechas no coinciden con el período laboral seleccionado.")
    if exit_id is not None and selected.employee_exit_id != exit_id:
        raise ValueError("El egreso no corresponde al período laboral seleccionado.")
    if selected.employee_exit_id is not None:
        exit_record = db.get(EmployeeExit, selected.employee_exit_id)
        if (not exit_record or exit_record.employee_id != employee.id
                or exit_record.company_id != employee.company_id
                or exit_record.status != "Efectivo"
                or exit_record.effective_date != selected.termination_date):
            raise ValueError("El cierre del vínculo no coincide con el procedimiento de egreso.")
    return selected


def mixed_salary_context(db, employee, month, period_id, *, periods=None):
    """Select an effective link and its documented monthly salary."""
    from calendar import monthrange
    if periods is None:
        periods=periods_for_employee(db,employee.id)
    first=date.fromisoformat(str(month)+"-01")
    last=first.replace(day=monthrange(first.year,first.month)[1])
    intervals=payroll_period_intersections(periods,first,last)
    if len(intervals)<2:
        raise ValueError("La selección explícita requiere un mes con varios vínculos efectivos.")
    interval=next((r for r in intervals if str(r["employment_period_id"])==str(period_id)),None)
    if interval is None:
        raise ValueError("El vínculo elegido no corresponde al funcionario y mes.")
    selected=next(p for p in periods if p.id==interval["employment_period_id"])
    if selected.seniority_from is None:
        raise ValueError("Falta determinar documentalmente la antigüedad de este vínculo.")
    salary=period_salary_on(db,selected,interval["start"])
    if salary is None or salary<=0:
        raise ValueError("Falta salario fechado para este vínculo.")
    if db.scalar(select(EmploymentPeriodSalary.id).where(
        EmploymentPeriodSalary.employment_period_id==selected.id,
        EmploymentPeriodSalary.effective_from>interval["start"],
        EmploymentPeriodSalary.effective_from<=interval["end"]).limit(1)) is not None:
        raise ValueError("El tramo tiene cambios salariales internos; requiere cálculo segmentado.")
    return selected,interval,salary


def validate_professional_period(db: Session, employee: Employee, data):
    """Validate existing professional salary and settlement paths, including saved inputs."""
    if data.get("kind") not in {"salary", "settlement", "vacation", "notice"}:
        return None
    periods = periods_for_employee(db, employee.id)
    if not periods:
        if data.get("mixed_link_mode")=="on":
            raise ValueError("No existen vínculos efectivos para el recibo independiente.")
        return None
    from calendar import monthrange
    kind = data.get("kind")
    if kind == "salary":
        start = date.fromisoformat(str(data.get("month") or "") + "-01")
        end = start.replace(day=monthrange(start.year, start.month)[1])
        effective = [p for p in periods if p.status in {"Vigente", "Cerrado"}]
        if data.get("mixed_link_mode")=="on":
            selected,interval,salary=mixed_salary_context(db,employee,data.get("month"),data.get("employment_period_id"),periods=periods)
            from .partial_month_salary import verify_partial_salary
            from decimal import Decimal
            from .salary_data import official_salary_period_submitted
            if data.get("pay_basis")!="monthly":
                raise ValueError("Este flujo mixto admite por ahora únicamente salario mensual documentado.")
            try:
                if Decimal(str(data.get("salary")))!=Decimal(salary):
                    raise ValueError
            except (ValueError,ArithmeticError):
                raise ValueError("El salario mensual no coincide con el historial fechado del vínculo.") from None
            if data.get("mixed_regime_confirmed")!="on":
                raise ValueError("Confirmá el régimen IPS, modalidad mensual y respaldo independiente del tramo.")
            if data.get("apply_ips") not in ("","on","off","true","false","1","0",True,False):
                raise ValueError("Indicá expresamente la condición IPS del vínculo.")
            if (data.get("attendance_source_id") or any(data.get(k)=="on" for k in
                    ("novelties_applied","novelties_attendance_confirmed","advances_confirmed"))):
                raise ValueError("No se importan automáticamente asistencia, anticipos ni novedades de otro vínculo.")
            if official_salary_period_submitted(db,employee.company_id,start.strftime("%Y-%m")):
                raise ValueError("El mes ya fue presentado; utilizá la rectificación oficial.")
            from .models import Payroll
            if db.scalar(select(Payroll.id).where(Payroll.company_id==employee.company_id,
                    Payroll.period==start.strftime("%Y-%m"),Payroll.status=="Cerrada").limit(1)):
                raise ValueError("El mes tiene nómina cerrada; conservá la evidencia histórica.")
            verify_partial_salary(selected,start,end,data)
            return selected
        if len(effective) > 1:
            selected = payroll_scope(db, employee, start, end, periods=periods)
            from .partial_month_salary import verify_partial_salary
            verify_partial_salary(selected,start,end,data)
            if period_salary_on(db, selected, max(start,selected.admission_date)) is None:
                raise ValueError("Falta salario fechado para el vínculo vigente.")
            validate_period_identity(selected, data)
            return selected
        return require_legacy_period_scope(db, employee, start, end, periods=periods)
    if kind == "settlement":
        start = date.fromisoformat(str(data.get("start_date") or ""))
        end = date.fromisoformat(str(data.get("end_date") or ""))
        exit_id = int(data["employee_exit_id"]) if data.get("employee_exit_id") else None
        effective = [p for p in periods if p.status in {"Vigente", "Cerrado"}]
        if len(effective) > 1:
            selected = next((p for p in effective if p.employee_exit_id == exit_id), None) if exit_id else None
            if (selected is None or selected.status != "Cerrado" or selected.admission_date != start
                    or selected.termination_date != end or employee.admission_date != start
                    or employee.termination_date != end or employee.status != "Desvinculado"):
                raise ValueError("Seleccioná el egreso formal del último vínculo cerrado; los anteriores conservan sus cálculos.")
            record = db.get(EmployeeExit, exit_id)
            if (record is None or record.company_id != employee.company_id or record.employee_id != employee.id
                    or record.status != "Efectivo" or record.effective_date != end or record.reason != data.get("reason")):
                raise ValueError("La causal y fecha de egreso no corresponden al vínculo.")
            if selected.seniority_from != start:
                raise ValueError("La antigüedad reconocida requiere tratamiento jurídico específico.")
            if not period_salary_on(db, selected, end):
                raise ValueError("Falta el salario fechado del vínculo al egreso.")
            # Existing monthly sources are person-level; require manual review
            # rather than consuming automatic annual or average evidence from
            # a previous relationship. Vacation balances use the explicit link.
            if data.get("average_origin") not in (None, "", "manual") or data.get("annual_origin") not in (None, "", "manual", "auto"):
                raise ValueError("Revisá manualmente el promedio y las remuneraciones del vínculo; no se importan fuentes de otros períodos.")
            validate_period_identity(selected, data)
            return selected
        return require_legacy_period_scope(db, employee, start, end, exact=True, exit_id=exit_id, periods=periods)
    # Vacation/preaviso calculators still require verified period-specific
    # evidence. Do not silently apply their person-level data to a new link.
    raise ValueError("Este cálculo requiere revisión por período laboral; no se trasladan saldos ni antigüedad automáticamente.")


def cancel_prepared_rehire(db: Session, *, employee_id: int, allowed_company_ids, period_id: int):
    """Remove only an unactivated proposal; preserve the closed period and its ledger."""
    from sqlalchemy import delete
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(allowed_company_ids),
    ).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    period = db.scalar(select(EmploymentPeriod).where(
        EmploymentPeriod.id == period_id, EmploymentPeriod.employee_id == employee.id,
    ).with_for_update().execution_options(populate_existing=True))
    if period is None or period.status != "Preparado" or period.employee_exit_id is not None:
        raise ValueError("Solo se puede cancelar una propuesta de reingreso sin activar.")
    db.execute(delete(EmploymentPeriodSalary).where(EmploymentPeriodSalary.employment_period_id == period.id))
    db.delete(period)
    db.flush()


def payroll_scope(db: Session, employee: Employee, start: date, end: date, *, periods=None):
    """New payroll adapter: one effective link for the month, matching dossier.

    Unlike general legacy engines, the payroll salary is taken exclusively
    from that link's ledger. Multiple links in the same month still require
    a separate allocation workflow; current IPS and payment attributes must
    not be projected back onto a previous contract.
    """
    if periods is None:
        periods = periods_for_employee(db, employee.id)
    if not periods:
        return None
    intersections = payroll_period_intersections(periods, start, end)
    if len(intersections) != 1:
        raise ValueError("La nómina requiere un único vínculo efectivo en el mes; conciliá los tramos por separado.")
    selected = next(p for p in periods if p.id == intersections[0]["employment_period_id"])
    if selected.admission_date != employee.admission_date:
        raise ValueError("La nómina histórica requiere conciliación del régimen del vínculo anterior.")
    effective = [p for p in periods if p.status in {"Cerrado", "Vigente"}]
    if len(effective) == 1:
        return require_legacy_period_scope(db, employee, start, end, periods=periods)
    if selected.status != "Vigente" or employee.status != "Activo" or sum(p.status == "Vigente" for p in effective) != 1:
        raise ValueError("La nómina requiere conciliación de un único vínculo vigente.")
    if selected.seniority_from is None:
        raise ValueError("La antigüedad del vínculo vigente requiere revisión.")
    if selected.employee_exit_id:
        record = db.get(EmployeeExit, selected.employee_exit_id)
        if (not record or record.employee_id != employee.id or record.company_id != employee.company_id
                or record.status != "Programado" or record.effective_date != employee.termination_date):
            raise ValueError("El egreso programado no coincide con el vínculo vigente.")
        if end >= record.effective_date:
            raise ValueError("El egreso programado afecta este mes; conciliá antes de generar la nómina.")
    elif employee.termination_date is not None:
        raise ValueError("La ficha contiene un egreso no asociado al vínculo.")
    return selected


def validate_period_identity(period, data):
    if data.get("employment_period_id") not in (None, "", str(period.id), period.id):
        raise ValueError("El identificador de vínculo no coincide con el cálculo.")
