"""Atomic activation core with a restricted operational eligibility gate.

No official submission, automatic settlement, or payroll recalculation occurs.
The caller's transaction is preserved; an inner savepoint rolls back every
change if communication generation or validation fails.
"""
import json
from datetime import datetime, UTC
from sqlalchemy import select

from .models import Employee, EmployeeEvent, EmploymentPeriodSalary, SalaryHistory, EmployeeExit
from .employment_period_service import periods_for_employee
from .employment_period_review import review_periods
from .rehire_communications import entry_preview, create_entry_drafts


def stage_activation(db, *, employee_id, allowed_company_ids, period_id, today,
                     actor, expected_admission, expected_termination, reason):
    """Write transaction; operational callers must use activate_verified_rehire."""
    with db.begin_nested():
        employee = db.scalar(select(Employee).where(
            Employee.id==employee_id, Employee.company_id.in_(allowed_company_ids)
        ).with_for_update().execution_options(populate_existing=True))
        if employee is None:
            raise ValueError("Funcionario no encontrado.")
        if (employee.admission_date != expected_admission or
                employee.termination_date != expected_termination):
            raise ValueError("La ficha cambió; volvé a revisar el reingreso.")
        if not 12 <= len(reason.strip()) <= 500:
            raise ValueError("Documentá el fundamento de activación (12 a 500 caracteres).")
        periods=periods_for_employee(db,employee.id)
        selected=next((p for p in periods if p.id==period_id and p.status=="Preparado"),None)
        if selected is None or selected.employee_exit_id is not None:
            raise ValueError("No existe una propuesta pendiente de activación.")
        report=review_periods(db,employee_id=employee.id,allowed_company_ids=allowed_company_ids,
            year=selected.admission_date.year,month=selected.admission_date.month,today=today)
        summary=next(p for p in report["periods"] if p["id"]==selected.id)
        if not summary["readiness"]["documentary_ready"]:
            raise ValueError(" ".join(summary["readiness"]["blockers"]))
        preview=entry_preview(db,employee,selected)
        if preview["issues"]:
            raise ValueError(" ".join(preview["issues"]))
        if db.scalar(select(SalaryHistory.id).where(
            SalaryHistory.employee_id==employee.id,
            SalaryHistory.effective_from>=selected.admission_date).limit(1)) is not None:
            raise ValueError("Existen salarios posteriores al ingreso propuesto; no se sobrescribe el historial.")
        ledger=list(db.scalars(select(EmploymentPeriodSalary).where(
            EmploymentPeriodSalary.employment_period_id==selected.id).order_by(EmploymentPeriodSalary.effective_from)))
        if len(ledger)!=1 or ledger[0].effective_from!=selected.admission_date or ledger[0].amount<=0:
            raise ValueError("El salario inicial de la propuesta requiere conciliación.")
        # Every non-cancelled exit must already be represented by a closed link.
        historical=list(db.scalars(select(EmployeeExit).where(
            EmployeeExit.employee_id==employee.id, EmployeeExit.company_id==employee.company_id,
            EmployeeExit.status!="Cancelado")))
        if {e.id for e in historical}!={p.employee_exit_id for p in periods if p.status=="Cerrado"}:
            raise ValueError("Existen egresos sin correspondencia con un vínculo cerrado.")
        before=dict(admission=employee.admission_date.isoformat(),
            termination=employee.termination_date.isoformat(), status=employee.status,
            position=employee.position, salary=employee.base_salary,
            ips_contributor=employee.ips_contributor, contract_type=employee.contract_type,
            payment_frequency=employee.payment_frequency, branch_id=employee.branch_id)
        selected.status="Vigente"
        employee.status="Activo"
        employee.admission_date=selected.admission_date
        employee.termination_date=None
        employee.position=selected.position
        employee.base_salary=ledger[0].amount
        employee.updated_by=actor
        employee.updated_at=datetime.now(UTC)
        # Append evidence; never change or delete a legacy salary entry.
        db.add(SalaryHistory(employee_id=employee.id,previous_salary=before["salary"],
            new_salary=ledger[0].amount,effective_from=selected.admission_date,
            reason=f"Salario inicial reingreso vínculo #{selected.id}",created_by=actor))
        db.add(EmployeeEvent(employee_id=employee.id,event_type="Reingreso",
            title=f"Reingreso efectivo · vínculo #{selected.id}",
            detail=json.dumps(dict(previous=before,employment_period_id=selected.id,
                reason=reason.strip()),ensure_ascii=False),effective_date=selected.admission_date,
            amount=ledger[0].amount,created_by=actor))
        db.flush()
        drafts=create_entry_drafts(db,employee_id=employee.id,allowed_company_ids=allowed_company_ids,
            period_id=selected.id,today=today,actor=actor)
        db.flush()
        return dict(period_id=selected.id,employee_id=employee.id,draft_ids=[x.id for x in drafts])


def operational_issues(db, employee, periods, proposed, today):
    """Limit activation to the cases supported by all current payroll adapters.

    Do not silently reset recognized seniority, combine monthly contracts,
    or strand earlier financial procedures that still need calculation.
    """
    from .models import FinalSettlement, Payroll
    issues = []
    if proposed.seniority_from != proposed.admission_date:
        issues.append("La antigüedad reconocida debe coincidir con el ingreso para este flujo. Los casos de continuidad requieren revisión jurídica y un motor específico.")
    earlier = [p for p in periods if p.id != proposed.id]
    month = proposed.admission_date.strftime("%Y-%m")
    same_month=[p for p in earlier if p.termination_date and p.termination_date.strftime("%Y-%m")==month]
    if same_month:
        # Only the supported monthly, single-salary-per-link scenario. Earlier
        # wages stay documentary sources, not another payment authorization.
        from .employment_period_service import period_salary_on
        from .salary_data import official_salary_period_submitted
        from datetime import date
        first=date.fromisoformat(month+"-01")
        frequency=(employee.payment_frequency or "").strip().casefold()
        if len(same_month)!=1 or frequency!="mensual":
            issues.append("El reingreso en el mismo mes requiere dos vínculos efectivos y modalidad mensual documentada.")
        for old in same_month:
            if old.seniority_from is None:
                issues.append(f"Vínculo #{old.id}: falta antigüedad reconocida para el recibo independiente.")
            first_day=max(first,old.admission_date)
            if not period_salary_on(db,old,first_day):
                issues.append(f"Vínculo #{old.id}: falta salario fechado para preparar el recibo del egreso.")
            if db.scalar(select(EmploymentPeriodSalary.id).where(
                EmploymentPeriodSalary.employment_period_id==old.id,
                EmploymentPeriodSalary.effective_from>first_day,
                EmploymentPeriodSalary.effective_from<=old.termination_date).limit(1)):
                issues.append(f"Vínculo #{old.id}: cambios salariales internos; requiere cálculo segmentado.")
        if official_salary_period_submitted(db,employee.company_id,month):
            issues.append("El mes del reingreso ya fue presentado; requiere rectificación oficial.")
    for p in earlier:
        previous = db.scalar(select(FinalSettlement).where(
            FinalSettlement.employee_exit_id==p.employee_exit_id,
            FinalSettlement.employee_id==employee.id,
            FinalSettlement.company_id==employee.company_id)) if p.employee_exit_id else None
        if not previous or previous.status not in {"Aprobada","Pagada"} or previous.approved_amount is None:
            issues.append(f"Vínculo #{p.id}: la liquidación anterior debe estar aprobada antes de habilitar el alta.")
    # A company payroll can already exist without the returning worker.
    # Its existing create endpoint would redirect rather than insert a new row.
    existing = list(db.scalars(select(Payroll).where(
        Payroll.company_id==employee.company_id,
        Payroll.period>=month, Payroll.period<=today.strftime("%Y-%m")
    ).order_by(Payroll.period)))
    if existing:
        issues.append("Ya existen nóminas de la empresa desde el ingreso: "+", ".join(p.period for p in existing)+". Requiere incorporación o rectificación documentada.")
    issues.extend(entry_preview(db,employee,proposed)["issues"])
    return issues


def activate_verified_rehire(db, *, employee_id, allowed_company_ids, period_id, today,
                            actor, expected_admission, expected_termination, reason):
    """Recheck operational eligibility under the same lock as activation."""
    with db.begin_nested():
        worker = db.scalar(select(Employee).where(Employee.id==employee_id,
            Employee.company_id.in_(allowed_company_ids)).with_for_update().execution_options(populate_existing=True))
        if worker is None:
            raise ValueError("Funcionario no encontrado.")
        periods = periods_for_employee(db,worker.id)
        proposed = next((p for p in periods if p.id==period_id and p.status=="Preparado"),None)
        if proposed is None:
            raise ValueError("No existe una propuesta pendiente de activación.")
        issues = operational_issues(db,worker,periods,proposed,today)
        if issues:
            raise ValueError(" ".join(issues))
        return stage_activation(db,employee_id=employee_id,allowed_company_ids=allowed_company_ids,
            period_id=period_id,today=today,actor=actor,expected_admission=expected_admission,
            expected_termination=expected_termination,reason=reason)
