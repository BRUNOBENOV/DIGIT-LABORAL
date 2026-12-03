from datetime import date
from types import SimpleNamespace as Row

import pytest

from app.employment_period_review import monthly_segments, review_periods
from app.models import Vacation, SalaryHistory
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_month_segments_split_salary_changes_and_exclude_gap():
    old = Row(id=1, admission_date=date(2026, 1, 1), termination_date=date(2026, 4, 8), status="Cerrado")
    new = Row(id=2, admission_date=date(2026, 4, 15), termination_date=None, status="Preparado")
    salaries = {1: [Row(id=1, effective_from=date(2026, 1, 1), amount=3000000),
                    Row(id=2, effective_from=date(2026, 4, 5), amount=3200000)],
                2: [Row(id=3, effective_from=date(2026, 4, 15), amount=4000000)]}
    effective = monthly_segments([old, new], salaries, 2026, 4)
    assert [(r["days"], r["salary"]) for r in effective] == [(4, 3000000), (4, 3200000)]
    projected = monthly_segments([old, new], salaries, 2026, 4, include_prepared=True)
    assert [(r["days"], r["salary"]) for r in projected] == [(4, 3000000), (4, 3200000), (16, 4000000)]
    assert projected[-1]["status"] == "Preparado"
    assert monthly_segments([old], {}, 2026, 4)[0]["salary"] is None
    new.admission_date = date(2026, 4, 8)
    with pytest.raises(ValueError, match="superpuestos"):
        monthly_segments([old, new], salaries, 2026, 4, include_prepared=True)


def test_period_review_keeps_existing_settlement_and_vacation_records(web_case):
    client, *_ = web_case
    db, company, worker, other, settlement = closed_worker(web_case)
    db.add(SalaryHistory(employee_id=worker.id, previous_salary=0, new_salary=3500000,
        effective_from=date(2018, 1, 1)))
    vacation = Vacation(employee_id=worker.id, period_year=2024, entitled_days=12, used_days=6,
        start_date=date(2024, 2, 1), end_date=date(2024, 2, 6), status="Completada")
    db.add(vacation)
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    result = review_periods(db, employee_id=worker.id, allowed_company_ids=[company.id],
        year=2026, month=2, today=date(2026, 12, 1))
    old, prepared = result["periods"]
    assert old["settlement_id"] == settlement.id
    assert old["settlement_amount"] == 900000
    assert old["tenure"] is None
    assert prepared["settlement_id"] is None
    assert result["actual"] == []
    assert result["projected"][0]["salary"] == 4000000
    assert result["vacations"][0]["candidates"] == [old["id"]]
    assert vacation.used_days == 6
    assert worker.status == "Desvinculado"
    assert settlement.approved_amount == 900000
    path = f"/app/employees/{worker.id}/period-review?month=2026-02"
    response = client.get(path)
    assert response.status_code == 200, response.text
    assert "Simulación incluyendo propuestas" in response.text
    assert "4.000.000" in response.text
    assert client.get(f"/app/employees/{other.id}/period-review").status_code == 409


def test_confirm_vacation_link_is_audited_without_mutating_historical_record(web_case, tmp_path):
    import csv
    import io
    import zipfile
    from sqlalchemy import select
    from app.backup_service import build_studio_export
    from app.employment_period_service import periods_for_employee
    from app.employment_period_review import confirm_vacation_link
    from app.models import EmploymentVacationLink, Studio
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, other, settlement = closed_worker(web_case)
    v = Vacation(employee_id=worker.id, period_year=2024, entitled_days=12, used_days=6,
        start_date=date(2024, 2, 1), end_date=date(2024, 2, 6), status="Completada")
    db.add(v)
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    kwargs = dict(employee_id=worker.id, allowed_company_ids=[company.id],
        vacation_id=v.id, period_id=old.id, reason="Recibo original verificado", actor="qa@example.invalid")
    with pytest.raises(ValueError):
        confirm_vacation_link(db, **(kwargs | {"period_id":new.id}))
    with pytest.raises(ValueError):
        confirm_vacation_link(db, **(kwargs | {"employee_id":other.id}))
    with pytest.raises(ValueError):
        confirm_vacation_link(db, **(kwargs | {"reason":"sin"}))
    path = f"/app/employees/{worker.id}/period-review"
    csrf = token(client, path)
    form = dict(csrf_token=csrf, period_id=str(old.id), reason=kwargs["reason"], acknowledgment="confirm")
    response = client.post(f"{path}/vacations/{v.id}/confirm", data=form, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    link = db.scalar(select(EmploymentVacationLink).where(EmploymentVacationLink.vacation_id==v.id))
    assert link.employment_period_id == old.id
    assert v.used_days == 6 and v.entitled_days == 12 and v.paid_amount is None
    assert settlement.approved_amount == 900000
    assert "Vínculo confirmado" in client.get(path).text
    assert client.post(f"{path}/vacations/{v.id}/confirm", data=form, follow_redirects=False).status_code == 409
    with zipfile.ZipFile(io.BytesIO(build_studio_export(db, db.get(Studio, company.studio_id), tmp_path))) as archive:
        rows = list(csv.DictReader(io.StringIO(archive.read("datos/atribuciones_vacaciones.csv").decode("utf-8-sig"))))
        assert len(rows) == 1 and int(rows[0]["vacacion_id"]) == v.id


def test_seniority_recognition_and_settlement_vacation_evidence(web_case):
    from app.employment_period_service import periods_for_employee
    from app.employment_period_review import recognize_seniority, confirm_vacation_link
    from app.settlement_vacation_balance import proposal as vacation_proposal
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, other, settlement = closed_worker(web_case)
    v = Vacation(employee_id=worker.id, period_year=2024, entitled_days=12, used_days=6,
        start_date=date(2024, 2, 1), end_date=date(2024, 2, 6), status="Completada")
    db.add(v)
    db.commit()
    proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    previous = vacation_proposal(db, worker, date(2025, 12, 31), "resignation")
    assert not previous["available"]
    assert any("antigüedad" in error for error in previous["errors"])
    assert any("atribución" in error for error in previous["errors"])
    kwargs = dict(employee_id=worker.id, allowed_company_ids=[company.id],
        period_id=old.id, seniority_from=old.admission_date, reason="Contrato original revisado")
    with pytest.raises(ValueError):
        recognize_seniority(db, **(kwargs | {"employee_id":other.id}))
    with pytest.raises(ValueError):
        recognize_seniority(db, **(kwargs | {"seniority_from":date(2020, 1, 1)}))
    path = f"/app/employees/{worker.id}/period-review"
    csrf = token(client, path)
    data = dict(csrf_token=csrf, seniority_from="2018-01-01", reason=kwargs["reason"], acknowledgment="confirm")
    response = client.post(f"{path}/{old.id}/seniority", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    assert old.seniority_from == date(2018, 1, 1)
    assert client.post(f"{path}/{old.id}/seniority", data=data, follow_redirects=False).status_code == 409
    confirm_vacation_link(db, employee_id=worker.id, allowed_company_ids=[company.id],
        vacation_id=v.id, period_id=old.id, reason="Recibo original revisado", actor="qa@example.invalid")
    recognize_seniority(db, **(kwargs | {"period_id":new.id}))
    db.commit()
    result = vacation_proposal(db, worker, date(2025, 12, 31), "resignation")
    assert not any("atribución" in error or "antigüedad" in error for error in result["errors"])
    assert result["fingerprint"] != previous["fingerprint"]
    assert not result["available"]  # Missing grants and payment are still blockers.
    assert new.status == "Preparado" and worker.status == "Desvinculado"
    assert worker.admission_date == date(2018, 1, 1)
    assert settlement.approved_amount == 900000


def test_new_payroll_uses_effective_period_ledger_and_scopes_draft_communications(web_case):
    import json
    from sqlalchemy import select
    from app.employment_period_service import periods_for_employee
    from app.models import Payroll, PayrollLine, ComplianceEvent, EmploymentPeriodSalary
    from app.salary_history import scoped_payroll_salary
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, _, settlement = closed_worker(web_case)
    db.add(SalaryHistory(employee_id=worker.id, previous_salary=0, new_salary=3500000,
        effective_from=date(2018, 1, 1)))
    db.commit()
    proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    db.add(EmploymentPeriodSalary(employment_period_id=old.id, effective_from=date(2025, 12, 15),
        amount=3800000, source="Respaldo verificado", created_by="qa@example.invalid"))
    db.commit()
    salary, warnings = scoped_payroll_salary(db, worker, old, date(2025,12,1), date(2025,12,31))
    assert salary == 3500000 and any("cambio salarial" in w for w in warnings)
    with pytest.raises(ValueError):
        scoped_payroll_salary(db, worker, new, date(2026,2,1), date(2026,2,28))
    csrf = token(client, "/app/payrolls")
    response = client.post("/app/payrolls", data=dict(csrf_token=csrf,
        company_id=str(company.id), period="2025-12"), follow_redirects=False)
    assert response.status_code == 303, response.text
    payroll = db.scalar(select(Payroll).where(Payroll.company_id==company.id, Payroll.period=="2025-12"))
    line = db.scalar(select(PayrollLine).where(PayrollLine.payroll_id==payroll.id, PayrollLine.employee_id==worker.id))
    assert line.base_salary == 3500000
    events = list(db.scalars(select(ComplianceEvent).where(ComplianceEvent.employee_id==worker.id,
        ComplianceEvent.source_key.like(f"payroll:{payroll.id}:%"))))
    assert events and all(json.loads(e.payload_json)["employment_period_id"] == old.id for e in events)
    assert settlement.approved_amount == 900000 and new.status == "Preparado"


def test_rehire_readiness_reports_conflicts_without_creating_communications(web_case):
    from sqlalchemy import select
    from app.employment_period_review import recognize_seniority
    from app.models import CalculationRecord, ComplianceEvent
    client, *_ = web_case
    db, company, worker, _, settlement = closed_worker(web_case)
    worker.ips_contributor = True
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    kwargs = dict(employee_id=worker.id, allowed_company_ids=[company.id],
        year=2026, month=2, today=date(2026, 12, 1))
    summary = review_periods(db, **kwargs)["periods"][-1]["readiness"]
    assert any("antigüedad" in error for error in summary["blockers"])
    assert not summary["activation_enabled"]
    assert {r["authority"] for r in summary["drafts"]} == {"REOP", "REI"}
    assert any("pago" in w for w in summary["warnings"])
    recognize_seniority(db, employee_id=worker.id, allowed_company_ids=[company.id],
        period_id=new.id, seniority_from=new.admission_date, reason="Contrato de reingreso revisado")
    db.commit()
    summary = review_periods(db, **kwargs)["periods"][-1]["readiness"]
    assert summary["documentary_ready"] and not summary["activation_enabled"]
    assert all(not r["existing_status"] for r in summary["drafts"])
    record = CalculationRecord(company_id=company.id, employee_id=worker.id,
        calculation_type="salary", reference_period="2026-02", status="Aprobado", amount=1000000)
    db.add(record)
    db.commit()
    summary = review_periods(db, **kwargs)["periods"][-1]["readiness"]
    assert not summary["documentary_ready"]
    assert any("cálculos salariales" in x for x in summary["blockers"])
    assert not list(db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.employee_id == worker.id,
        ComplianceEvent.source_key.like(f"employee:{worker.id}:period:{new.id}:entry:%"))))
    assert worker.status == "Desvinculado" and new.status == "Preparado"
    assert settlement.approved_amount == 900000 and record.amount == 1000000
    assert "Control previo al reingreso" in client.get(f"/app/employees/{worker.id}/period-review").text


def test_second_exit_closes_only_current_link_and_preserves_first_settlement(web_case):
    import json
    from sqlalchemy import select
    from app.employment_period_service import periods_for_employee
    from app.employee_exit_routes import latest_exit, latest_settlement
    from app.models import EmployeeExit, FinalSettlement, GeneratedCertificate, ComplianceEvent
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, _, old_settlement = closed_worker(web_case)
    worker.ips_contributor = True
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    first_exit = db.get(EmployeeExit, old.employee_exit_id)
    # Construct an effective second link for testing only. Activation is not
    # exposed to users until all consumers are adapted.
    new.status = "Vigente"
    new.seniority_from = new.admission_date
    worker.admission_date = new.admission_date
    worker.termination_date = None
    worker.status = "Activo"
    worker.base_salary = 4000000
    worker.position = new.position
    db.commit()
    assert latest_exit(db, worker.id) is None
    assert latest_settlement(db, worker.id) is None
    path = f"/app/employees/{worker.id}"
    csrf = token(client, path)
    data = dict(csrf_token=csrf, effective_date="2026-04-30", reason="resignation", initiated_by="Trabajador")
    response = client.post(path+"/exit", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    second = latest_exit(db, worker.id)
    second_settlement = latest_settlement(db, worker.id)
    assert second.id != first_exit.id and second.status == "Efectivo"
    assert new.employee_exit_id == second.id and new.status == "Cerrado"
    assert new.termination_date == date(2026,4,30)
    assert old.termination_date == date(2025,12,31) and old.employee_exit_id == first_exit.id
    assert worker.status == "Desvinculado"
    assert second_settlement.id != old_settlement.id and second_settlement.status == "Pendiente de Cálculo"
    assert old_settlement.approved_amount == 900000 and old_settlement.status == "Aprobada"
    cert = db.get(GeneratedCertificate, second.constancia_certificate_id)
    assert cert.admission_date_snapshot == date(2026,2,1) and cert.salary_snapshot == 4000000
    events = list(db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.employee_id==worker.id,
        ComplianceEvent.source_key.like(f"employee:{worker.id}:exit-workflow:{second.id}:%"))))
    assert {x.authority for x in events} == {"REOP","REI"}
    assert all(json.loads(x.payload_json)["employment_period_id"] == new.id for x in events)
    assert client.post(path+"/exit", data=data, follow_redirects=False).status_code == 409
    third = proposal(db, company, worker, new_admission=date(2026,5,15))
    db.commit()
    assert third.status == "Preparado" and len(periods_for_employee(db,worker.id)) == 3


def test_notice_uses_recognized_seniority_of_current_link_and_replays_snapshot(web_case):
    import json
    from app.employment_period_service import periods_for_employee
    from app.models import CalculationRecord
    from app.notice_rule_schema import install_notice_rules
    from app.notice_service import notice_proposal, prepare_notice, verify_notice_snapshot, NoticeError
    from types import SimpleNamespace
    db, company, worker, _, settlement = closed_worker(web_case)
    with db.bind.begin() as connection:
        install_notice_rules(connection)
    proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    new.status = "Vigente"
    new.seniority_from = date(2018, 1, 1)
    worker.admission_date = new.admission_date
    worker.termination_date = None
    worker.status = "Activo"
    db.commit()
    reference = date(2026, 10, 1)
    result = notice_proposal(db, worker, reference)
    assert result["employment_period_id"] == new.id
    assert result["admission_date"] == "2026-02-01"
    assert result["seniority_from"] == "2018-01-01"
    assert result["days"] == 60
    with pytest.raises(NoticeError, match="conciliación"):
        notice_proposal(db, worker, date(2025, 12, 1))
    with pytest.raises(NoticeError):
        notice_proposal(db, worker, date(2026, 1, 1))
    inputs, outputs = prepare_notice(db, worker, SimpleNamespace(role="contador"), {
        "reference_date": reference.isoformat(), "salary": "4000000",
        "notice_automation_version": "1", "notice_fingerprint": result["fingerprint"]})
    item = CalculationRecord(company_id=company.id, employee_id=worker.id,
        calculation_type="notice", reference_period="2026-10", status="Aprobado",
        amount=outputs["total"], input_json=json.dumps(inputs), result_json=json.dumps(outputs))
    verify_notice_snapshot(db, item, inputs, outputs)
    # Approved replay must remain independent of later dossier state.
    worker.status = "Desvinculado"
    verify_notice_snapshot(db, item, inputs, outputs)
    assert settlement.approved_amount == 900000


def test_payroll_after_rehire_uses_current_link_only_and_blocks_mixed_month(web_case):
    import json
    from sqlalchemy import select
    from app.employment_period_service import periods_for_employee, payroll_scope
    from app.models import Payroll, PayrollLine, ComplianceEvent
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, _, settlement = closed_worker(web_case)
    # Move the historical exit into the rehire month, retaining the
    # original formal exit and approved settlement.
    from app.models import EmployeeExit
    exit_record = db.get(EmployeeExit, settlement.employee_exit_id)
    exit_record.effective_date = date(2026,1,10)
    worker.termination_date = exit_record.effective_date
    worker.ips_contributor = True
    db.commit()
    proposal(db, company, worker, new_admission=date(2026,1,20))
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    new.status = "Vigente"
    new.seniority_from = new.admission_date
    worker.admission_date = new.admission_date
    worker.termination_date = None
    worker.status = "Activo"
    worker.base_salary = 4500000  # Mutable dossier must not override the ledger.
    db.commit()
    with pytest.raises(ValueError, match="tramos"):
        payroll_scope(db, worker, date(2026,1,1), date(2026,1,31))
    with pytest.raises(ValueError, match="histórica"):
        payroll_scope(db, worker, date(2025,12,1), date(2025,12,31))
    assert payroll_scope(db, worker, date(2026,2,1), date(2026,2,28)).id == new.id
    csrf = token(client, "/app/payrolls")
    data = dict(csrf_token=csrf, company_id=str(company.id), period="2026-01")
    assert client.post("/app/payrolls", data=data, follow_redirects=False).status_code == 409
    assert db.scalar(select(Payroll.id).where(Payroll.company_id==company.id, Payroll.period=="2026-01")) is None
    data["period"] = "2026-02"
    response = client.post("/app/payrolls", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    payroll = db.scalar(select(Payroll).where(Payroll.company_id==company.id, Payroll.period=="2026-02"))
    line = db.scalar(select(PayrollLine).where(PayrollLine.payroll_id==payroll.id, PayrollLine.employee_id==worker.id))
    assert line.base_salary == 4000000
    events = list(db.scalars(select(ComplianceEvent).where(ComplianceEvent.employee_id==worker.id,
        ComplianceEvent.source_key.like(f"payroll:{payroll.id}:%"))))
    assert events and all(json.loads(e.payload_json)["employment_period_id"] == new.id for e in events)
    assert settlement.approved_amount == 900000 and old.status == "Cerrado"


def test_service_timeline_excludes_gaps_prepared_and_future_days():
    from app.employment_period_review import service_timeline
    old=Row(id=1,status="Cerrado",admission_date=date(2026,1,1),
        termination_date=date(2026,1,10),seniority_from=date(2026,1,1))
    current=Row(id=2,status="Vigente",admission_date=date(2026,1,20),
        termination_date=None,seniority_from=None)
    prepared=Row(id=3,status="Preparado",admission_date=date(2026,2,1),
        termination_date=None,seniority_from=None)
    cut=date(2026,1,25)
    view=service_timeline([current,prepared,old],cut)
    assert view["effective_days"]==16
    assert view["gap_days"]==9 and view["unresolved"]==1
    assert [r["period_id"] for r in view["rows"]]==[1,2]
    assert view["gaps"]==[dict(start=date(2026,1,11),end=date(2026,1,19),days=9)]
    current.admission_date=date(2026,1,10)
    assert service_timeline([old,current],cut)["effective_days"] is None
    assert any("superposición" in e for e in service_timeline([old,current],cut)["errors"])
    old.termination_date=None
    assert service_timeline([old],cut)["effective_days"] is None
    assert service_timeline([prepared],cut)["effective_days"] is None
