"""Read-only monthly work coverage, using persisted statuses, not official compliance."""
from collections import defaultdict, Counter
from datetime import date
from calendar import monthrange
import re

from sqlalchemy import select, or_, func, case

from .models import (Company, Employee, Payroll, PayrollLine, CalculationRecord,
                     ComplianceEvent, IntegrationBatch, FinalSettlement, EmployeeExit)
from .salary_data import SALARY_TYPES, APPROVED, select_salary_versions


def period_bounds(period, today):
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period or ""):
        raise ValueError("Seleccioná un mes válido.")
    year, month = map(int, period.split("-"))
    first, last = date(year,month,1), date(year,month,monthrange(year,month)[1])
    if first > today:
        raise ValueError("No se puede controlar un mes futuro.")
    return first, min(last,today)


def build_monthly_dashboard(db, company_ids, period, today, pending_statuses):
    first, cutoff = period_bounds(period,today)
    companies = db.execute(select(Company.id,Company.legal_name,Company.company_code)
        .where(Company.id.in_(company_ids),Company.status=="Activa")).all()
    ids=[c.id for c in companies]
    expected=defaultdict(set)
    # Only documented employment overlap, never infer a missing termination date.
    for cid,eid in db.execute(select(Employee.company_id,Employee.id).where(
        Employee.company_id.in_(ids),Employee.admission_date<=cutoff,
        Employee.status!="Archivado",or_(Employee.termination_date>=first,
        (Employee.termination_date.is_(None) & (Employee.status=="Activo"))))):
        expected[cid].add(eid)

    payrolls={r.company_id:r for r in db.execute(select(Payroll.company_id,Payroll.id,Payroll.status,
        Payroll.total_gross,Payroll.total_discounts,Payroll.total_net,Payroll.total_ips_employee)
        .where(Payroll.company_id.in_(ids),Payroll.period==period))}
    closed=defaultdict(set)
    saved=defaultdict(set)
    invalid=Counter()
    totals=defaultdict(lambda:[0,0,0,0])
    # Narrow projection: never retrieve salary JSON, images, or batch documents.
    for r in db.execute(select(Payroll.company_id,Payroll.status,PayrollLine.employee_id,
        Employee.company_id.label("worker_company"),PayrollLine.gross,PayrollLine.total_discounts,
        PayrollLine.net,PayrollLine.ips_employee,PayrollLine.base_salary,PayrollLine.overtime,
        PayrollLine.commissions,PayrollLine.bonuses,PayrollLine.other_income,PayrollLine.absences_discount,
        PayrollLine.advances,PayrollLine.other_discount)
        .select_from(Payroll).join(PayrollLine,PayrollLine.payroll_id==Payroll.id)
        .join(Employee,Employee.id==PayrollLine.employee_id)
        .where(Payroll.company_id.in_(ids),Payroll.period==period)):
        cid=r.company_id
        for i,v in enumerate((r.gross,r.total_discounts,r.net,r.ips_employee)):
            totals[cid][i]+=v
        if r.worker_company!=cid or min(r.gross,r.total_discounts,r.net,r.ips_employee,
            r.base_salary,r.overtime,r.commissions,r.bonuses,r.other_income,r.absences_discount,r.advances,r.other_discount)<0 or (
            r.gross!=r.base_salary+r.overtime+r.commissions+r.bonuses+r.other_income or
            r.total_discounts!=r.ips_employee+r.absences_discount+r.advances+r.other_discount or
            r.net!=r.gross-r.total_discounts):
            invalid[cid]+=1
            continue
        saved[cid].add(r.employee_id)
        if r.status=="Cerrada":
            closed[cid].add(r.employee_id)
    for cid,p in payrolls.items():
        if totals[cid]!=[p.total_gross,p.total_discounts,p.total_net,p.total_ips_employee]:
            invalid[cid]+=1
            # Header mismatch prevents counting a payroll as verified closed.
            closed[cid].clear()

    salary_rows=defaultdict(list)
    for r in db.execute(select(CalculationRecord.company_id,CalculationRecord.employee_id,CalculationRecord.status)
        .select_from(CalculationRecord).join(Employee,(Employee.id==CalculationRecord.employee_id)&(Employee.company_id==CalculationRecord.company_id))
        .where(CalculationRecord.company_id.in_(ids),CalculationRecord.reference_period==period,
            CalculationRecord.calculation_type.in_(SALARY_TYPES))
        .order_by(CalculationRecord.created_at.desc(),CalculationRecord.id.desc())):
        salary_rows[r.company_id].append(r)
    approved=defaultdict(set)
    for cid,rows in salary_rows.items():
        for eid,row in select_salary_versions(rows).items():
            if row.status not in {"Anulado","Rectificado"}:
                saved[cid].add(eid)
            if row.status in APPROVED:
                approved[cid].add(eid)

    due={r.company_id:(int(r.pending),int(r.overdue)) for r in db.execute(
        select(ComplianceEvent.company_id,func.count().label("pending"),
            func.count(case((ComplianceEvent.due_date<today,1))).label("overdue"))
        .where(ComplianceEvent.company_id.in_(ids),ComplianceEvent.event_date<=cutoff,
            ComplianceEvent.status.in_(pending_statuses))
        .group_by(ComplianceEvent.company_id))}
    settlements=dict(db.execute(select(FinalSettlement.company_id,func.count())
        .select_from(FinalSettlement).join(EmployeeExit,(EmployeeExit.id==FinalSettlement.employee_exit_id)&(EmployeeExit.company_id==FinalSettlement.company_id))
        .where(FinalSettlement.company_id.in_(ids),FinalSettlement.status!="Pagada",
            EmployeeExit.status!="Cancelado",EmployeeExit.effective_date<=cutoff)
        .group_by(FinalSettlement.company_id)).all())
    # Batches are evidence of workflow only. No company-wide submission inferred.
    batches=defaultdict(Counter)
    for r in db.execute(select(IntegrationBatch.company_id,IntegrationBatch.authority,IntegrationBatch.status,func.count())
        .where(IntegrationBatch.company_id.in_(ids),IntegrationBatch.period==period,
            IntegrationBatch.authority.in_(("REOP","REI")))
        .group_by(IntegrationBatch.company_id,IntegrationBatch.authority,IntegrationBatch.status)):
        batches[r[0]][(r[1],r[2])]=r[3]
    rows=[]
    for c in companies:
        cid=c.id
        workers=expected[cid]
        complete=workers & (closed[cid]|approved[cid])
        recorded=workers & saved[cid]
        pending,overdue=due.get(cid,(0,0))
        unpaid=settlements.get(cid,0)
        rejected=sum(n for (a,s),n in batches[cid].items() if s=="Rechazado")
        missing=len(workers-recorded)
        review=len(recorded-complete)
        count=len(workers)
        issues=invalid[cid]
        priority=0 if overdue or issues else 1 if pending or unpaid or rejected or (count and len(complete)<count) else 2
        def evidence(authority):
            return sum(n for (a,s),n in batches[cid].items() if a==authority and s in {"Presentado","Aceptado"})
        rows.append(dict(id=cid,name=c.legal_name,code=c.company_code,expected=count,complete=len(complete),
            missing=missing,review=review,progress=round(100*len(complete)/count) if count else None,
            pending=pending,overdue=overdue,unpaid=unpaid,issues=issues,rejected=rejected,
            reop=evidence("REOP"),rei=evidence("REI"),priority=priority,
            payroll_id=payrolls[cid].id if cid in payrolls else None))
    rows.sort(key=lambda r:(r["priority"],-r["overdue"],-r["issues"],-r["missing"],-r["review"],r["name"].casefold(),r["id"]))
    totals_all={k:sum(r[k] for r in rows) for k in ("expected","complete","missing","review","pending","overdue","unpaid","issues","rejected")}
    totals_all["progress"]=round(100*totals_all["complete"]/totals_all["expected"]) if totals_all["expected"] else None
    return dict(rows=rows,totals=totals_all,company_count=len(rows),
        pending_companies=sum(r["priority"]<2 for r in rows),critical_companies=sum(r["priority"]==0 for r in rows),
        period=period,cutoff=cutoff)
