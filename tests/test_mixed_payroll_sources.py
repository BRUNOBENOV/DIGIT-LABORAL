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
        days_worked=str(days),hours_worked=str(days*8),payment_method="Transferencia",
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


def test_mixed_draft_consolidates_concepts_and_attendance_without_recalculating():
    from app.mixed_payroll_draft import prepare_mixed_payroll
    report=inventory(receipt(old,1),receipt(new,2))
    draft=prepare_mixed_payroll(report)
    assert draft["ready"] and draft["totals"]["base_salary"]==2000000
    assert draft["totals"]["ips_employee"]==180000
    assert draft["totals"]["net"]==1820000
    assert draft["totals"]["days_worked"]==22
    assert draft["totals"]["hours_worked"]==176
    assert draft["totals"]["employer_ips"]==330000
    assert len(draft["fingerprint"])==64
    assert prepare_mixed_payroll(inventory(receipt(old,1)))["totals"] is None


def test_mixed_draft_rejects_incompatible_rates_and_payment_methods():
    from app.mixed_payroll_draft import prepare_mixed_payroll
    report=inventory(receipt(old,1),receipt(new,2))
    report["rows"][1]["attendance"]["payment_method"]="Efectivo"
    draft=prepare_mixed_payroll(report)
    assert not draft["ready"] and draft["totals"]["net"]==1820000
    assert any("formas de pago" in err for err in draft["errors"])
    report["rows"][1]["concepts"]["ips_rate"]=8
    assert any("tasa IPS" in err for err in prepare_mixed_payroll(report)["errors"])
    report["rows"][1]["receipt_id"]=report["rows"][0]["receipt_id"]
    assert prepare_mixed_payroll(report)["totals"] is None


def test_mixed_draft_preserves_rounding_difference_instead_of_recalculating():
    from app.mixed_payroll_draft import prepare_mixed_payroll
    report=inventory(receipt(old,1),receipt(new,2))
    for row in report["rows"]:
        row["concepts"]["ips_base"]=1000006
        row["concepts"]["ips_employee"]=90001
        row["concepts"]["total_discounts"]=90001
        row["concepts"]["net"]=909999
    # Each 90,000.54 rounds to 90,001; the combined 180,001.08 rounds to 180,001.
    report["totals"].update(ips_employee=180002,total_discounts=180002,net=1819998)
    draft=prepare_mixed_payroll(report)
    assert not draft["ready"]
    assert draft["totals"]["ips_employee"]==180002
    assert any("redondeada" in err for err in draft["errors"])


def test_receipt_backed_allocation_rejects_changed_sources_and_amounts():
    import pytest
    from app.mixed_payroll_sources import matching_allocation_proposal, verify_allocation_proposal
    from app.mixed_payroll_draft import prepare_mixed_payroll
    report=inventory(receipt(old,1),receipt(new,2))
    allocation=dict(can_confirm=True,snapshot=dict(report["totals"]),
        intervals=[{k:r[k] for k in ("employment_period_id","start","end")} for r in report["rows"]])
    rows=list(matching_allocation_proposal(report,allocation).values())
    fingerprint=prepare_mixed_payroll(report)["fingerprint"]
    assert verify_allocation_proposal(report,allocation,rows,fingerprint)==fingerprint
    changed=inventory(receipt(old,3),receipt(new,2))
    with pytest.raises(ValueError,match="cambiaron"):
        verify_allocation_proposal(changed,allocation,rows,fingerprint)
    with pytest.raises(ValueError,match="no coincide"):
        verify_allocation_proposal(report,allocation,[rows[0]|{"gross":999999},rows[1]],fingerprint)
    with pytest.raises(ValueError,match="no coincide"):
        verify_allocation_proposal(report,allocation,[rows[0],rows[0]],fingerprint)
