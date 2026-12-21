"""Internal portfolio overview. Never infer an official result from a generated batch."""
from collections import Counter

from sqlalchemy import select

from .compliance_deadlines import projected
from .compliance_service import PENDING_COMPLIANCE_STATUSES
from .models import Company, ComplianceEvent, IntegrationBatch
from .reop_month import import_observed
from .salary_data import object_json


def studio_overview(db, allowed, today):
    companies = {}
    totals = Counter()
    e = ComplianceEvent
    for row, estimate in projected(db, e.company_id.in_(allowed), Company.status == "Activa",
                                   e.status.in_(PENDING_COMPLIANCE_STATUSES)):
        item = companies.setdefault(row.company_id, Counter())
        item["pending"] += 1
        totals["pending"] += 1
        if estimate.due is None:
            item["review"] += 1
            totals["review"] += 1
        elif estimate.due < today:
            item["overdue"] += 1
            totals["overdue"] += 1
    pending_batches = {}
    b = IntegrationBatch
    for row in db.execute(select(b.company_id, b.id, b.payload_json).join(Company, Company.id == b.company_id)
                          .where(b.company_id.in_(allowed), Company.status == "Activa", b.status == "Generado",
                                 b.authority == "REOP", b.batch_type == "Importación de salarios")
                          .order_by(b.id.desc()).execution_options(yield_per=100)):
        data = object_json(row.payload_json)
        if data.get("assistant_import_observed") or import_observed(data.get("assistant_progress")):
            pending_batches.setdefault(row.company_id, []).append(row.id)
            companies.setdefault(row.company_id, Counter())
            totals["batches"] += 1
    rows = []
    if companies:
        for co in db.execute(select(Company.id, Company.legal_name, Company.legacy_code, Company.company_code)
                             .where(Company.id.in_(companies)).order_by(Company.legal_name, Company.id)):
            rows.append(dict(id=co.id, code=co.legacy_code or co.company_code, name=co.legal_name,
                             counts=companies[co.id], batches=pending_batches.get(co.id, [])))
    rows.sort(key=lambda r: (-r["counts"]["overdue"], -r["counts"]["review"], -r["counts"]["pending"]))
    return dict(totals=totals, rows=rows)


def undated_rei(company_id):
    e = ComplianceEvent
    return select(e).where(
        e.company_id == company_id, e.authority == "REI", e.event_type == "Declaración salarial",
        e.status == "Borrador", e.due_date.is_(None), e.batch_id.is_(None),
        e.employee_id.is_not(None),
    ).order_by(e.id)


def rei_groups(db, company_id):
    from .models import Branch
    groups = {}
    e = ComplianceEvent
    for row in db.execute(undated_rei(company_id).with_only_columns(e.id, e.event_date, e.branch_id)):
        groups.setdefault((row.event_date, row.branch_id), []).append(row.id)
    names = dict(db.execute(select(Branch.id, Branch.name).where(Branch.company_id == company_id)).all()) if groups else {}
    return [dict(day=day, branch=branch or "", label=names.get(branch, "Casa matriz"),
                 ids=",".join(map(str, ids)), count=len(ids))
            for (day, branch), ids in groups.items() if len(ids) > 1 and (branch is None or branch in names)]
