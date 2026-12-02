import json
from datetime import date

import pytest
from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import ComplianceEvent
from app.rehire_communications import create_entry_drafts, entry_preview
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_entry_drafts_require_effective_link_and_preserve_source(web_case):
    client,*_=web_case
    db,company,worker,other,settlement=closed_worker(web_case)
    company.ips_employer_number="123456"
    company.mtess_employer_number="654321"
    worker.ips_contributor=True
    worker.branch_id=None
    db.commit()
    new=proposal(db,company,worker)
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    kwargs=dict(employee_id=worker.id,allowed_company_ids=[company.id],
        period_id=new.id,today=date(2026,12,1),actor="qa@example.invalid")
    assert any("antigüedad" in x for x in entry_preview(db,worker,new)["issues"])
    with pytest.raises(ValueError):
        create_entry_drafts(db,**kwargs)
    # Effective link constructed exclusively in isolated test database.
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    db.commit()
    with pytest.raises(ValueError):
        create_entry_drafts(db,**(kwargs|{"employee_id":other.id}))
    company.mtess_employer_number=""
    db.commit()
    with pytest.raises(ValueError,match="patronal"):
        create_entry_drafts(db,**kwargs)
    company.mtess_employer_number="654321"
    db.commit()
    rows=create_entry_drafts(db,**kwargs)
    db.commit()
    assert {x.authority for x in rows}=={"REOP","REI"}
    assert all(x.status=="Borrador" and x.submitted_at is None for x in rows)
    payload=json.loads(rows[0].payload_json)
    assert payload["employment_period_id"]==new.id and payload["initial_salary"]==4000000
    assert payload["admission_date"]=="2026-02-01"
    ids={x.id for x in rows}
    assert {x.id for x in create_entry_drafts(db,**kwargs)}==ids
    worker.payment_frequency="Jornalero"
    db.commit()
    with pytest.raises(ValueError,match="datos diferentes"):
        create_entry_drafts(db,**kwargs)
    assert {x.id for x in db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.source_key.like(f"employee:{worker.id}:period:{new.id}:entry:%")))}==ids
    assert settlement.approved_amount==900000
