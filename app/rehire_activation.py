"""Atomic activation core, not exposed to production routes until all consumers are ready.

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
    """Exercise the entire write transaction in tests before enabling its route."""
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
