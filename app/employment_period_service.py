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
                   today: date, actor: str):
    """Persist a proposal, not an active relationship. Lock to serialize proposals."""
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(allowed_company_ids),
    ).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    if employee.status != "Desvinculado" or employee.company.status == "Archivada":
        raise ValueError("Se requiere un legajo desvinculado en una empresa activa.")
    old_end = employee.termination_date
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
    if len(exits) != 1 or exits[0].status != "Efectivo" or exits[0].effective_date != old_end or exits[0].reason == "death":
        raise ValueError("El egreso formal anterior requiere revisión antes de preparar el reingreso.")
    if db.scalar(select(SalaryHistory.id).where(
        SalaryHistory.employee_id == employee.id, SalaryHistory.effective_from > old_end,
    ).limit(1)) is not None:
        raise ValueError("Existen cambios salariales posteriores al egreso.")
    periods = periods_for_employee(db, employee.id)
    if any(p.status != "Cerrado" or p.termination_date is None or p.termination_date >= new_admission for p in periods):
        raise ValueError("Existe un período pendiente, vigente o superpuesto.")
    prior = [p for p in periods if p.employee_exit_id == exits[0].id]
    if prior:
        if len(prior) != 1 or prior[0].admission_date != employee.admission_date or prior[0].termination_date != old_end:
            raise ValueError("El período anterior no coincide con el egreso.")
    else:
        if any(p.termination_date >= employee.admission_date for p in periods):
            raise ValueError("El período anterior se superpone con otro registro.")
        # Preserve only actual dated salary evidence from this interval.
        # Same-day changes use the legacy ledger's deterministic latest entry.
        old_period = EmploymentPeriod(employee_id=employee.id, employee_exit_id=exits[0].id,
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
