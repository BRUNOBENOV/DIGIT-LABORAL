"""Read-only monthly work coverage, using persisted statuses, not official compliance."""
from collections import defaultdict, Counter
from datetime import date, timedelta
from calendar import monthrange
import re
import json

from sqlalchemy import select, or_, func, case

from .models import (Company, Employee, Payroll, PayrollLine, CalculationRecord,
                     ComplianceEvent, IntegrationBatch, FinalSettlement, EmployeeExit,
                     EmploymentPeriod, EmploymentPayrollReconciliation, ReopSalaryMonth)
from .salary_data import SALARY_TYPES, APPROVED, select_salary_versions, object_json
from .salary_import_view import checked_progress
from .reop_ledger import doc_key


def period_bounds(period, today):
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period or ""):
        raise ValueError("Seleccioná un mes válido.")
    year, month = map(int, period.split("-"))
    first, last = date(year,month,1), date(year,month,monthrange(year,month)[1])
    if first > today:
        raise ValueError("No se puede controlar un mes futuro.")
    return first, min(last,today)


def preferred_work_period(db, company_ids, today):
    """Prefer actual work in the current month, otherwise the preceding payroll month."""
    current = today.strftime("%Y-%m")
    previous = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    for period in (current, previous):
        progress = reop_salary_progress(db, company_ids, period)
        if any(any(counts[k] for k in ("prevalidated", "imported", "presented", "processing", "corrections"))
               for counts in progress.values()):
            return period
        if any(month.snapshots for month in db.scalars(select(ReopSalaryMonth).where(
                ReopSalaryMonth.company_id.in_(company_ids), ReopSalaryMonth.period == period))):
            return period
        if db.scalar(select(Payroll.id).where(Payroll.company_id.in_(company_ids),
                     Payroll.period == period, Payroll.status == "Cerrada").limit(1)):
            return period
        if db.scalar(select(CalculationRecord.id).where(CalculationRecord.company_id.in_(company_ids),
                     CalculationRecord.reference_period == period,
                     CalculationRecord.calculation_type.in_(SALARY_TYPES),
                     CalculationRecord.status.in_(APPROVED)).limit(1)):
            return period
    return current


def reop_list_progress(db, company_ids, period, eligible):
    """Portal observations, separate from lot status and monetary reconciliation.

    Only uniquely identifiable current IPS-eligible workers in scope are counted.
    A repeated listing or patronal does not multiply the worker count.
    """
    workers = defaultdict(lambda: defaultdict(set))
    for cid, eid, document in db.execute(select(Employee.company_id, Employee.id, Employee.document_number)
            .where(Employee.company_id.in_(company_ids), Employee.ips_contributor.is_(True))):
        if eid in eligible[cid] and document:
            workers[cid][doc_key(document)].add(eid)
    output = defaultdict(Counter)
    for month in db.scalars(select(ReopSalaryMonth).where(
            ReopSalaryMonth.company_id.in_(company_ids), ReopSalaryMonth.period == period)):
        observed, confirmed, ambiguous = set(), set(), set()
        for snapshot in (month.snapshots or {}).values():
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("records"), list):
                continue
            seen = Counter()
            for record in snapshot["records"]:
                if not isinstance(record, dict) or not record.get("document"):
                    continue
                ids = workers[month.company_id].get(doc_key(record["document"]), set())
                if len(ids) != 1:
                    continue
                eid = next(iter(ids))
                seen[eid] += 1
                observed.add(eid)
                if str(record.get("status", "")).strip().casefold() in {"confirmado", "confirmada"}:
                    confirmed.add(eid)
            ambiguous.update(eid for eid, count in seen.items() if count > 1)
        output[month.company_id].update(observed=len(observed), confirmed=len(confirmed - ambiguous),
                                        ambiguous=len(ambiguous))
    return output


def reop_salary_progress(db, company_ids, period):
    """Latest observed salary workflow per exact REOP document scope.

    This is lot-level operational evidence, never a company-wide compliance
    certificate. A successful prevalidation does not change official status.
    """
    counts = defaultdict(Counter)
    states = {}
    query = select(IntegrationBatch.id, IntegrationBatch.company_id,
        IntegrationBatch.status, IntegrationBatch.item_count, IntegrationBatch.payload_json
    ).where(IntegrationBatch.company_id.in_(company_ids),
        IntegrationBatch.period == period, IntegrationBatch.authority == "REOP",
        IntegrationBatch.batch_type == "Importación de salarios"
    ).order_by(IntegrationBatch.id.desc())
    for batch_id, cid, status, rows, raw in db.execute(query):
        data = object_json(raw)
        documents = data.get("reop_documents")
        scope = None
        if isinstance(documents, list) and documents and all(
            isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) and v.strip() for v in pair)
            for pair in documents
        ):
            scope = tuple(sorted(set((p.strip(), doc_key(d)) for p, d in documents)))
        key = (cid, scope if scope is not None else batch_id)
        # A newly generated retry must not erase the last observed result.
        # Corrections, cancellations and newer actual portal progress remain authoritative.
        if key in states and states[key] != "pending":
            continue
        if status in {"Presentado", "Aceptado"}:
            states[key] = "presented"
            continue
        if status == "Rechazado":
            states[key] = "corrections"
            continue
        if status in {"Anulado", "Cancelado"}:
            states[key] = "cancelled"
            continue
        progress = data.get("assistant_progress")
        phase = None
        if isinstance(progress, dict) and type(rows) is int and rows > 0:
            try:
                if progress.get("rows") == rows:
                    phase = checked_progress(progress, rows)["phase"]
            except ValueError:
                pass
        if phase in {"prevalidated", "imported", "corrections"}:
            states[key] = phase
        elif phase in {"attached", "validation-requested", "processing"}:
            states[key] = "processing"
        else:
            states[key] = "pending"
    for (cid, _), state in states.items():
        if state != "cancelled":
            counts[cid][state] += 1
    return counts


def build_monthly_dashboard(db, company_ids, period, today, pending_statuses):
    first, cutoff = period_bounds(period,today)
    companies = db.execute(select(Company.id,Company.legal_name,Company.company_code)
        .where(Company.id.in_(company_ids),Company.status=="Activa")).all()
    ids=[c.id for c in companies]
    expected=defaultdict(set)
    # Legacy legajos are used only when no effective contractual ledger exists.
    has_effective = select(EmploymentPeriod.id).where(
        EmploymentPeriod.employee_id==Employee.id,
        EmploymentPeriod.status.in_(("Vigente","Cerrado"))).exists()
    for cid,eid in db.execute(select(Employee.company_id,Employee.id).where(
        Employee.company_id.in_(ids),Employee.admission_date<=cutoff,
        Employee.status!="Archivado",~has_effective,or_(Employee.termination_date>=first,
        (Employee.termination_date.is_(None) & (Employee.status=="Activo"))))):
        expected[cid].add(eid)
    period_groups=defaultdict(list)
    employee_company={}
    for link,cid in db.execute(select(EmploymentPeriod,Employee.company_id)
        .select_from(EmploymentPeriod).join(Employee,Employee.id==EmploymentPeriod.employee_id)
        .where(Employee.company_id.in_(ids),Employee.status!="Archivado",
            EmploymentPeriod.status.in_(("Vigente","Cerrado")),
            EmploymentPeriod.admission_date<=cutoff,
            or_(EmploymentPeriod.termination_date.is_(None),EmploymentPeriod.termination_date>=first))):
        period_groups[link.employee_id].append(link)
        employee_company[link.employee_id]=cid
        expected[cid].add(link.employee_id)
    mixed={eid:parts for eid,parts in period_groups.items() if len(parts)>1}
    mixed_pending=defaultdict(set)
    for eid in mixed:
        mixed_pending[employee_company[eid]].add(eid)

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

    # A single person-level receipt cannot certify several contracts. Only
    # a closed, arithmetically sound payroll with valid exact allocation may
    # count as covered. Use a single query for mixed lines and their evidence.
    from .employment_period_service import payroll_period_intersections
    from .payroll_period_reconciliation import payroll_snapshot, validate_saved_allocation
    for offset in range(0,len(mixed),500):
        chunk=list(mixed)[offset:offset+500]
        for line,payroll,record in db.execute(select(PayrollLine,Payroll,EmploymentPayrollReconciliation)
            .select_from(PayrollLine).join(Payroll,Payroll.id==PayrollLine.payroll_id)
            .outerjoin(EmploymentPayrollReconciliation,
                EmploymentPayrollReconciliation.payroll_line_id==PayrollLine.id)
            .where(Payroll.company_id.in_(ids),Payroll.period==period,
                   PayrollLine.employee_id.in_(chunk))):
            eid,cid=line.employee_id,payroll.company_id
            if employee_company[eid]!=cid or eid not in closed[cid] or record is None:
                continue
            try:
                # Stored allocations represent the full month. For a running
                # month, never certify future contractual dates by inference.
                if cutoff.day!=monthrange(first.year,first.month)[1]:
                    continue
                intervals=payroll_period_intersections(mixed[eid],first,cutoff)
                snapshot=payroll_snapshot(line,payroll)
                if json.loads(record.snapshot_json)!=snapshot:
                    raise ValueError("La nómina original cambió.")
                validate_saved_allocation(snapshot,json.loads(record.allocations_json),intervals)
            except (ValueError,TypeError,KeyError,OverflowError):
                invalid[cid]+=1
                continue
            mixed_pending[cid].discard(eid)
    for cid,eids in mixed_pending.items():
        closed[cid].difference_update(eids)
        approved[cid].difference_update(eids)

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
    reop_progress = reop_salary_progress(db, ids, period)
    # Current legajo flags describe operational export eligibility, not proof
    # of historical affiliation or presentation. Never filter internal salaries.
    ips_eligible=defaultdict(set)
    for cid,eid in db.execute(select(Employee.company_id,Employee.id).where(
        Employee.company_id.in_(ids),Employee.ips_contributor.is_(True))):
        if eid in expected[cid]:
            ips_eligible[cid].add(eid)
    listed = reop_list_progress(db, ids, period, ips_eligible)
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
        priority=0 if overdue or issues or reop_progress[cid]["corrections"] else 1 if pending or unpaid or rejected or (count and len(complete)<count) else 2
        def evidence(authority):
            return sum(n for (a,s),n in batches[cid].items() if a==authority and s in {"Presentado","Aceptado"})
        rows.append(dict(id=cid,name=c.legal_name,code=c.company_code,expected=count,complete=len(complete),
            missing=missing,review=review,progress=round(100*len(complete)/count) if count else None,
            pending=pending,overdue=overdue,unpaid=unpaid,issues=issues,rejected=rejected,
            mixed_pending=len(mixed_pending[cid]),ips_expected=len(ips_eligible[cid]),
            reop=evidence("REOP"),rei=evidence("REI"),priority=priority,
            reop_progress={k:reop_progress[cid][k] for k in ("prevalidated","imported","presented","processing","corrections","pending")},
            reop_list={k:listed[cid][k] for k in ("observed","confirmed","ambiguous")},
            payroll_id=payrolls[cid].id if cid in payrolls else None,
            payroll_status=payrolls[cid].status if cid in payrolls else None))
    rows.sort(key=lambda r:(r["priority"],-r["overdue"],-r["issues"],-r["missing"],-r["review"],r["name"].casefold(),r["id"]))
    totals_all={k:sum(r[k] for r in rows) for k in ("expected","complete","missing","review","pending","overdue","unpaid","issues","rejected","mixed_pending")}
    totals_all["progress"]=round(100*totals_all["complete"]/totals_all["expected"]) if totals_all["expected"] else None
    reop_totals={key:sum(r["reop_progress"][key] for r in rows)
                 for key in ("prevalidated","imported","presented","processing","corrections","pending")}
    return dict(rows=rows,totals=totals_all,company_count=len(rows),reop_totals=reop_totals,
        salary_complete_companies=sum(r["expected"]>0 and r["complete"]==r["expected"] for r in rows),
        ips_expected=sum(r["ips_expected"] for r in rows),
        reop_list_totals={k:sum(r['reop_list'][k] for r in rows) for k in ('observed','confirmed','ambiguous')},
        reop_done_companies=sum(bool(r["reop_progress"]["prevalidated"] or r["reop_progress"]["imported"] or r["reop_progress"]["presented"] or r["reop_list"]["observed"]) for r in rows),
        reop_review_companies=sum(bool(r["reop_progress"]["corrections"]) for r in rows),
        pending_companies=sum(r["priority"]<2 for r in rows),critical_companies=sum(r["priority"]==0 for r in rows),
        period=period,cutoff=cutoff)
