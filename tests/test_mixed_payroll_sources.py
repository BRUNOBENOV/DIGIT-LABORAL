from datetime import date
import json
from types import SimpleNamespace as NS

from app.mixed_payroll_sources import mixed_receipt_inventory
from app.partial_month_salary import verify_partial_salary

first,last=date(2026,1,1),date(2026,1,31)
employee=NS(id=10,company_id=20,ips_contributor=False)
old=NS(id=1,employee_id=10,status="Cerrado",admission_date=date(2025,1,1),termination_date=date(2026,1,10))
new=NS(id=2,employee_id=10,status="Vigente",admission_date=date(2026,1,20),termination_date=None)


def receipt(period,ident,status="Aprobado"):
    start=max(first,period.admission_date)
    end=min(last,period.termination_date or last)
    days=(end-start).days+1
    inputs=dict(kind="salary",month="2026-01",employment_period_id=str(period.id),
        pay_basis="monthly",apply_ips="on",ips_rate="9",ips_base="1000000",
        period_start=start.isoformat(),period_end=end.isoformat(),days_paid=str(days),
        days_worked=str(days),hours_worked=str(days*8),
        partial_link_reviewed="on",partial_link_evidence="Recibo original y asistencia verificados")
    result=dict(kind="salary",employment_period_id=period.id,
        partial_link_provenance=verify_partial_salary(period,first,last,inputs),
        gross=1000000,discounts=90000,net=910000,employer_contribution=165000,
        earnings=[{"label":"Salario del período","amount":1000000}],
        deductions=[{"label":"Aporte IPS del trabajador","amount":90000}])
    return NS(id=ident,employee_id=10,company_id=20,reference_period="2026-01",
        source="Centro laboral",calculation_type="suite_salary",status=status,amount=910000,
        input_json=json.dumps(inputs),result_json=json.dumps(result))


def inventory(*records):
    return mixed_receipt_inventory(employee,[old,new],2026,1,records)


def test_two_approved_sources_are_separately_verified():
    report=inventory(receipt(new,4),receipt(old,1))
    assert report["complete"] and report["totals"]["net"]==1820000
    assert [r["receipt_id"] for r in report["rows"]]==[1,4]
    assert employee.ips_contributor is False


def test_missing_annulled_and_draft_sources_do_not_create_partial_totals():
    assert inventory(receipt(old,1))["totals"] is None
    report=inventory(receipt(old,3,"Anulado"),receipt(old,1),receipt(new,2))
    assert not report["complete"] and report["rows"][0]["status"]=="Anulado"
    assert inventory(receipt(old,3,"Borrador"),receipt(old,1),receipt(new,2))["complete"]


def test_unscoped_and_corrupt_receipts_block_consolidation():
    bad=receipt(old,7)
    values=json.loads(bad.input_json)
    values.pop("employment_period_id")
    bad.input_json=json.dumps(values)
    report=inventory(bad,receipt(old,1),receipt(new,2))
    assert not report["complete"] and report["errors"] and report["totals"] is None
    bad=receipt(new,8)
    bad.amount=123
    report=inventory(bad,receipt(old,1))
    assert not report["complete"] and report["rows"][1]["status"]=="Revisión necesaria"
    foreign=receipt(old,9)
    foreign.company_id=99
    assert not inventory(foreign,receipt(new,2))["complete"]


def test_proposal_prefills_only_exact_documented_original_totals():
    from app.mixed_payroll_sources import matching_allocation_proposal
    report=inventory(receipt(old,1),receipt(new,2))
    snapshot=dict(report["totals"])
    intervals=[{k:row[k] for k in ("employment_period_id","start","end")} for row in report["rows"]]
    allocation=dict(can_confirm=True,snapshot=snapshot,intervals=intervals)
    proposed=matching_allocation_proposal(report,allocation)
    assert proposed[old.id]["gross"]==1000000
    assert proposed[new.id]["net"]==910000
    assert not matching_allocation_proposal(report,allocation|{"can_confirm":False})
    assert not matching_allocation_proposal(report,allocation|{"snapshot":snapshot|{"net":1819999}})
    assert not matching_allocation_proposal(report,allocation|{"intervals":intervals[:1]})
    assert not matching_allocation_proposal(inventory(receipt(old,1)),allocation)
