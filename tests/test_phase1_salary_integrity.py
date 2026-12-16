"""Regression tests for shared salary integrity; synthetic data only."""
from datetime import date
import json
import pytest
from app.models import LaborOperation, Payroll, PayrollLine, Vacation, ComplianceEvent
from app.salary_novelties import salary_novelties
from app.payroll_automatic_adjustments import proposal
from app.labor_calculator import monthly_salary_amount
from app.vacation_payment_offset import salary_offsets, allocate
from tests.test_labor_suite import web_case  # noqa: F401


def add_reposo(db, company, worker, start, end, *, status="Aprobado", kind="reposo"):
    item=LaborOperation(company_id=company.id,employee_id=worker.id,operation_type=kind,
        title="Reposo sintético", effective_date=start,end_date=end,status=status,
        payload_json=json.dumps({"subtype":"Reposo","pay_treatment":"unpaid","reason":"Respaldo sintético"}))
    db.add(item)
    db.commit()
    return item


@pytest.mark.parametrize("mode",["No especificado","Jornal","Mensual"])
def test_payroll_cannot_skip_pending_reposo(web_case,mode):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    worker.payment_frequency=mode
    db.commit()
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,29),status="Registrado")
    payroll=Payroll(company_id=company.id,period="2026-11")
    db.add(payroll)
    db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,base_salary=3044000,
        gross=3044000,ips_base=3044000,ips_rate=9,ips_employee=273960,total_discounts=273960,net=2770040)
    db.add(line)
    db.flush()
    with pytest.raises(ValueError,match="reposo pendiente"):
        proposal(db,payroll,line)


@pytest.mark.parametrize("start,end,period",[
    (date(2026,2,1),date(2026,2,28),"2026-02"),
    (date(2026,10,1),date(2026,10,31),"2026-10"),
    (date(2026,11,1),date(2026,11,30),"2026-11")])
def test_full_month_approved_unpaid_reposo_has_zero_salary_days(web_case,start,end,period):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    db.commit()
    add_reposo(db,company,worker,start,end)
    result=salary_novelties(db,company.id,worker.id,period)
    assert result["can_apply_paid_days"]
    assert result["suggested_paid_days"]==0


def test_legacy_reposo_and_overlap_are_flagged(web_case):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    db.commit()
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,15),kind="discipline")
    p=salary_novelties(db,company.id,worker.id,"2026-11")
    assert p["reposo_present"] and p["suggested_paid_days"]==24
    add_reposo(db,company,worker,date(2026,11,14),date(2026,11,20))
    p=salary_novelties(db,company.id,worker.id,"2026-11")
    assert p["reposo_requires_review"] and not p["can_apply_paid_days"]
    assert p["unpaid_days"]==11


def test_registered_reposo_conflicts_with_vacation_and_attendance(web_case):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    db.commit()
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,15),status="Registrado")
    db.add(Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,
        status="Aprobada",start_date=date(2026,11,13),end_date=date(2026,11,16)))
    db.add(LaborOperation(company_id=company.id,employee_id=worker.id,operation_type="hours",
        title="Marcación",effective_date=date(2026,11,11),status="Aprobado",
        payload_json=json.dumps({"regular_hours":8})))
    db.commit()
    p=salary_novelties(db,company.id,worker.id,"2026-11")
    assert p["reposo_requires_review"] and not p["can_apply_attendance"]
    assert any("coincide con vacaciones" in w for w in p["warnings"])


def test_shared_proration_preserves_rounding():
    assert monthly_salary_amount(3044000,4,"ips_truncate")==405866
    assert monthly_salary_amount(3044000,4,"commercial")==405867
    assert monthly_salary_amount(3044000,23,"ips_truncate")==2333733
    assert monthly_salary_amount(3044000,0,"ips_truncate")==0
    assert monthly_salary_amount(3044000,30,"ips_truncate")==3044000


def test_duplicate_vacation_payment_evidence_cannot_be_applied_twice(web_case,monkeypatch):
    _,db,_,company,worker,_=web_case
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,15))
    item=Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,
        status="Aprobada",start_date=date(2026,12,21),end_date=date(2027,1,5),
        paid_amount=1217600,payment_date=date(2026,12,10))
    db.add(item)
    db.flush()
    snapshot=dict(vacation_id=item.id,start="2026-12-21",end="2027-01-05",
        paid_amount=1217600,payment_date="2026-12-10",
        allocation=allocate(1217600,item.start_date,item.end_date))
    for key in ("synthetic-a","synthetic-b"):
        db.add(ComplianceEvent(company_id=company.id,employee_id=worker.id,authority="REOP",
            event_type="Vacaciones",event_date=item.start_date,status="Borrador",source_key=key,
            payload_json=json.dumps({"salary_payment_allocation":snapshot})))
    db.commit()
    with pytest.raises(ValueError,match="más de un respaldo"):
        salary_offsets(db,worker,"2026-12")


def test_payroll_matches_rei_for_two_approved_reposos(web_case):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    worker.payment_frequency="Mensual"
    worker.ips_contributor=True
    db.commit()
    add_reposo(db,company,worker,date(2026,10,28),date(2026,11,6))
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,29))
    payroll=Payroll(company_id=company.id,period="2026-11")
    db.add(payroll)
    db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,base_salary=3044000,
        gross=3044000,ips_base=3044000,ips_rate=9,ips_employee=273960,total_discounts=273960,net=2770040)
    db.add(line)
    db.flush()
    values=proposal(db,payroll,line)
    assert values["absences_discount"]==2638134
    assert values["ips_base"]==405866
    assert values["ips_employee"]==36528
    assert values["net"]==369338
    october=salary_novelties(db,company.id,worker.id,"2026-10")
    assert october["unpaid_days"]==4
    assert october["reposo_requires_review"]


@pytest.mark.parametrize("start,end,expected",[
    (date(2026,10,10),date(2026,10,14),[25,26]),
    (date(2026,10,31),date(2026,10,31),[29,30]),
    (date(2026,10,1),date(2026,10,30),[0,1]),
])
def test_partial_31_day_reposo_exposes_candidates_without_automatic_deduction(web_case,start,end,expected):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    worker.payment_frequency="Mensual"
    db.commit()
    add_reposo(db,company,worker,start,end)
    result=salary_novelties(db,company.id,worker.id,"2026-10")
    assert result["reposo_requires_review"]
    assert not result["can_apply_paid_days"]
    assert result["suggested_paid_days"] is None
    evidence=result["month31_reconciliation"]
    assert evidence["candidate_paid_days"]==expected
    assert evidence["calendar_days"]==31 and evidence["monthly_base"]==30
    assert evidence["requires_verified_evidence"] is True
    daily=salary_novelties(db,company.id,worker.id,"2026-10","daily")
    assert not daily["can_apply_paid_days"]
    assert "month31_reconciliation" not in daily


def test_partial_31_day_reposo_with_pending_treatment_has_no_candidate(web_case):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    db.commit()
    add_reposo(db,company,worker,date(2026,10,1),date(2026,10,5))
    add_reposo(db,company,worker,date(2026,10,10),date(2026,10,11),status="Registrado")
    result=salary_novelties(db,company.id,worker.id,"2026-10")
    assert result["reposo_requires_review"] and not result["can_apply_paid_days"]
    assert "month31_reconciliation" not in result


def test_daily_repo_never_converts_calendar_absence_into_jornales(web_case):
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    worker.payment_frequency="Jornal"
    db.commit()
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,15))
    result=salary_novelties(db,company.id,worker.id,"2026-11","daily")
    assert result["unpaid_days"]==6
    assert result["suggested_paid_days"] is None
    assert result["reposo_requires_review"]
    assert not result["can_apply_paid_days"]


def test_calendar_reuses_approved_full_day_absences_without_duplicate_workdays(web_case):
    from app.models import EmployeeComplianceProfile
    from app.salary_month_defaults import salary_month_defaults
    _,db,_,company,worker,_=web_case
    worker.admission_date=date(2024,1,1)
    worker.payment_frequency="Mensual"
    db.add(EmployeeComplianceProfile(employee_id=worker.id,salary_type="Mensual",
        shift="Diurno",daily_hours=8,weekly_hours=48))
    db.commit()
    baseline=salary_month_defaults(db,worker,"2026-11")
    # Tuesday already covered by a medical leave; Monday is a new absence.
    add_reposo(db,company,worker,date(2026,11,10),date(2026,11,10))
    for start,end,status,subtype,treatment,quantity in (
        (date(2026,11,9),date(2026,11,10),"Aprobado","Permiso","paid",None),
        (date(2026,11,9),date(2026,11,9),"Aprobado","Licencia","paid",None),
        (date(2026,11,11),date(2026,11,11),"Registrado","Ausencia","unpaid",None),
        (date(2026,11,12),date(2026,11,12),"Aprobado","Permiso","paid","2"),
        (date(2026,11,13),date(2026,11,13),"Aprobado","Amonestación","paid",None),
        (date(2026,11,15),date(2026,11,15),"Aprobado","Suspensión","unpaid",None),
    ):
        db.add(LaborOperation(company_id=company.id,employee_id=worker.id,
            operation_type="discipline",title="Novedad sintética",effective_date=start,
            end_date=end,status=status,payload_json=json.dumps(
                {"subtype":subtype,"pay_treatment":treatment,"quantity":quantity})))
    db.commit()
    result=salary_month_defaults(db,worker,"2026-11")
    assert result["approved_absence_days_in_schedule"]==1
    assert result["approved_absence_hours_in_schedule"]==8
    assert result["expected_days"]==baseline["expected_days"]-2
    assert result["expected_hours"]==baseline["expected_hours"]-16
    assert result["days_paid"]==baseline["days_paid"]
