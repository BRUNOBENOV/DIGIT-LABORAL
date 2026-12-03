from datetime import date

import pytest
from sqlalchemy import select
from app.employment_period_service import prepare_rehire, period_on, period_salary_on, periods_for_employee
from app.models import EmployeeExit, EmploymentPeriodSalary, FinalSettlement
from tests.test_labor_suite import web_case


def closed_worker(web_case):
    _, db, _, company, worker, other = web_case
    worker.status = "Desvinculado"
    worker.admission_date = date(2018, 1, 1)
    worker.termination_date = date(2025, 12, 31)
    worker.position = "Auxiliar"
    record = EmployeeExit(company_id=company.id, employee_id=worker.id,
        effective_date=worker.termination_date, reason="resignation",
        initiated_by="Trabajador", status="Efectivo")
    db.add(record)
    db.flush()
    settlement = FinalSettlement(company_id=company.id, employee_id=worker.id,
        employee_exit_id=record.id, status="Aprobada", approved_amount=900000)
    db.add(settlement)
    db.commit()
    return db, company, worker, other, settlement


def proposal(db, company, worker, **overrides):
    kwargs = dict(employee_id=worker.id, allowed_company_ids=[company.id],
        new_admission=date(2026, 2, 1), initial_salary=4000000, position="Encargado",
        today=date(2026, 12, 1), actor="qa@example.invalid")
    return prepare_rehire(db, **(kwargs | overrides))


def test_prepared_period_and_salary_do_not_activate_or_rewrite_history(web_case):
    db, company, worker, _, settlement = closed_worker(web_case)
    new = proposal(db, company, worker)
    db.commit()
    old, prepared = periods_for_employee(db, worker.id)
    assert old.status == "Cerrado" and prepared.id == new.id and new.status == "Preparado"
    assert old.termination_date == date(2025, 12, 31)
    assert new.seniority_from is None
    assert period_on([old, new], date(2025, 12, 31)).id == old.id
    assert period_on([old, new], date(2026, 1, 15)) is None
    assert period_on([old, new], date(2026, 2, 1)) is None
    assert period_salary_on(db, new, date(2026, 2, 1)) == 4000000
    assert period_salary_on(db, new, date(2026, 1, 31)) is None
    assert period_salary_on(db, old, date(2025, 12, 31)) is None
    db.refresh(worker)
    db.refresh(settlement)
    assert worker.status == "Desvinculado" and worker.admission_date == date(2018, 1, 1)
    assert worker.base_salary == 3500000
    assert settlement.status == "Aprobada" and settlement.approved_amount == 900000


def test_rehire_rejects_duplicate_preparation_and_other_tenant(web_case):
    db, company, worker, other, _ = closed_worker(web_case)
    with pytest.raises(ValueError, match="no encontrado"):
        proposal(db, company, other)
    proposal(db, company, worker)
    with pytest.raises(ValueError, match="período pendiente"):
        proposal(db, company, worker, new_admission=date(2026, 3, 1))
    db.commit()
    assert len(periods_for_employee(db, worker.id)) == 2
    assert len(list(db.scalars(select(EmploymentPeriodSalary)))) == 1


@pytest.mark.parametrize("changes", [
    {"new_admission": date(2025, 12, 31)},
    {"new_admission": date(2027, 1, 1)},
    {"initial_salary": 0},
    {"position": ""},
])
def test_invalid_rehire_leaves_no_periods(web_case, changes):
    db, company, worker, _, _ = closed_worker(web_case)
    with pytest.raises(ValueError):
        proposal(db, company, worker, **changes)
    assert not periods_for_employee(db, worker.id)


def test_period_backup_and_deletion_preserve_linked_records(web_case, tmp_path):
    import csv
    import io
    import json
    import zipfile
    from app.backup_service import build_studio_export
    from app.employee_deletion import deletion_preview
    from app.models import SalaryHistory, Studio

    db, company, worker, other, settlement = closed_worker(web_case)
    db.add_all([
        SalaryHistory(employee_id=worker.id, previous_salary=0,
            new_salary=2800000, effective_from=date(2018, 1, 1)),
        SalaryHistory(employee_id=worker.id, previous_salary=2800000,
            new_salary=3500000, effective_from=date(2025, 6, 1)),
    ])
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    old, _ = periods_for_employee(db, worker.id)
    assert period_salary_on(db, old, date(2020, 1, 1)) == 2800000
    assert period_salary_on(db, old, date(2025, 12, 31)) == 3500000
    assert period_salary_on(db, new, date(2026, 2, 1)) == 4000000
    assert any(item["key"] == "employment_periods"
               for item in deletion_preview(db, worker)["blockers"])
    with zipfile.ZipFile(io.BytesIO(build_studio_export(db, db.get(Studio, company.studio_id), tmp_path))) as archive:
        periods = list(csv.DictReader(io.StringIO(archive.read("datos/periodos_laborales.csv").decode("utf-8-sig"))))
        salaries = list(csv.DictReader(io.StringIO(archive.read("datos/salarios_por_periodo.csv").decode("utf-8-sig"))))
        assert {int(row["funcionario_id"]) for row in periods} == {worker.id}
        assert {int(row["monto"]) for row in salaries} == {2800000, 3500000, 4000000}
        assert json.loads(archive.read("manifest.json"))["counts"]["employment_periods"] == 2


def test_calculation_context_does_not_use_prepared_period_or_unverified_seniority(web_case):
    from app.employment_period_service import calculation_period_context, payroll_period_intersections

    db, company, worker, other, _ = closed_worker(web_case)
    prepared = proposal(db, company, worker)
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    kwargs = dict(employee_id=worker.id, allowed_company_ids=[company.id])
    context = calculation_period_context(db, **kwargs,
        period_id=old.id, reference_date=date(2025, 12, 31))
    assert context["employee_exit_id"] == old.employee_exit_id
    assert not context["seniority_verified"] and not context["salary_verified"]
    with pytest.raises(ValueError):
        calculation_period_context(db, **kwargs, period_id=prepared.id, reference_date=date(2026, 2, 1))
    with pytest.raises(ValueError):
        calculation_period_context(db, employee_id=worker.id, allowed_company_ids=[other.company_id],
            period_id=old.id, reference_date=date(2025, 12, 31))
    assert payroll_period_intersections([old, new], date(2026, 2, 1), date(2026, 2, 28)) == []
    assert payroll_period_intersections([old, new], date(2025, 12, 1), date(2026, 1, 31)) == [
        {"employment_period_id": old.id, "start": date(2025, 12, 1), "end": date(2025, 12, 31)}]


def test_legacy_engines_guard_ambiguous_periods(web_case):
    from app.employment_period_service import require_legacy_period_scope, validate_professional_period
    db, company, worker, _, _ = closed_worker(web_case)
    new = proposal(db, company, worker)
    db.commit()
    old, prepared = periods_for_employee(db, worker.id)
    assert require_legacy_period_scope(db, worker, date(2025, 12, 1), date(2025, 12, 31)).id == old.id
    assert validate_professional_period(db, worker, {"kind":"settlement",
        "start_date":"2018-01-01", "end_date":"2025-12-31", "employee_exit_id":str(old.employee_exit_id)}).id == old.id
    with pytest.raises(ValueError):
        validate_professional_period(db, worker, {"kind":"salary", "month":"2026-02"})
    with pytest.raises(ValueError):
        validate_professional_period(db, worker, {"kind":"settlement",
            "start_date":"2018-01-01", "end_date":"2025-12-31", "employee_exit_id":str(old.employee_exit_id + 100)})
    prepared.status = "Vigente"
    db.flush()
    with pytest.raises(ValueError):
        require_legacy_period_scope(db, worker, date(2025, 12, 1), date(2025, 12, 31))
    db.rollback()


def test_prepare_and_cancel_rehire_routes_without_activation(web_case):
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, other, settlement = closed_worker(web_case)
    path = f"/app/employees/{worker.id}/rehire"
    csrf = token(client, path)
    data = {"csrf_token":csrf, "new_admission":"2025-12-31", "initial_salary":"4000000",
        "position":"Encargado", "expected_admission":"2018-01-01",
        "expected_termination":"2025-12-31", "acknowledgment":"prepare"}
    bad = client.post(path + "/prepare", data=data, follow_redirects=False)
    assert bad.status_code == 409
    data["new_admission"] = "2026-02-01"
    data["expected_admission"] = "2017-01-01"
    assert client.post(path + "/prepare", data=data, follow_redirects=False).status_code == 409
    data["expected_admission"] = "2018-01-01"
    # Cross-company employee ID is not authorized.
    assert client.post(f"/app/employees/{other.id}/rehire/prepare", data=data, follow_redirects=False).status_code == 409
    response = client.post(path + "/prepare", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    old, new = periods_for_employee(db, worker.id)
    assert new.status == "Preparado" and worker.status == "Desvinculado"
    assert "Reingresos preparados" in client.get(path).text
    cancel = {"csrf_token":csrf, "acknowledgment":"cancel"}
    assert client.post(f"{path}/{old.id}/cancel", data=cancel, follow_redirects=False).status_code == 409
    assert client.post(f"{path}/{new.id}/cancel", data=cancel, follow_redirects=False).status_code == 303
    db.expire_all()
    assert [p.id for p in periods_for_employee(db, worker.id)] == [old.id]
    assert worker.status == "Desvinculado" and settlement.approved_amount == 900000


def test_vacation_notice_and_payroll_block_unintegrated_second_effective_period(web_case):
    from app.vacation_control import employee_control
    from app.notice_service import notice_proposal, NoticeError
    from app.settlement_vacation_balance import proposal as vacation_proposal
    from app.models import Payroll
    from tests.test_labor_suite import token

    client, *_ = web_case
    db, company, worker, _, _ = closed_worker(web_case)
    prepared = proposal(db, company, worker)
    db.commit()
    assert not employee_control(db, worker, date(2025, 12, 31)).get("period_error")
    prepared.status = "Vigente"  # Synthetic incompatible data, never an operational activation.
    db.commit()
    control = employee_control(db, worker, date(2025, 12, 31))
    assert control["period_error"] and not control["periods"]
    with pytest.raises(NoticeError, match="conciliación"):
        notice_proposal(db, worker, date(2025, 12, 31))
    with pytest.raises(ValueError, match="conciliación"):
        vacation_proposal(db, worker, date(2025, 12, 31), "resignation")
    csrf = token(client, "/app/payrolls")
    response = client.post("/app/payrolls", data={
        "csrf_token":csrf, "company_id":str(company.id), "period":"2026-02",
    }, follow_redirects=False)
    assert response.status_code == 409, response.text
    assert db.scalar(select(Payroll.id).where(Payroll.company_id == company.id,
        Payroll.period == "2026-02")) is None


def test_dossier_shows_saved_periods_and_blocks_legacy_salary_and_admission_edits(web_case):
    from fastapi import HTTPException
    from app.salary_history import record_salary_change
    from tests.test_labor_suite import token
    client, *_ = web_case
    db, company, worker, _, settlement = closed_worker(web_case)
    worker.employee_code = 7821
    db.commit()
    new = proposal(db, company, worker)
    db.commit()
    detail = client.get(f"/app/employees/{worker.id}")
    assert detail.status_code == 200, detail.text
    assert "Períodos registrados" in detail.text
    assert "Salarios de este vínculo" in detail.text
    assert "4.000.000" in detail.text
    assert "Propuesta sin alta ni efectos en nómina" in detail.text
    with pytest.raises(HTTPException) as exc:
        record_salary_change(db, worker, amount=5000000,
            effective_from=date(2025, 12, 1), today=date(2026, 12, 1),
            reason="Prueba de modificación", user_email="qa@example.invalid")
    assert exc.value.status_code == 409
    csrf = token(client)
    response = client.put(f"/api/employees/{worker.id}", json={"admission_date":"2017-01-01"},
        headers={"X-CSRF-Token":csrf,"Accept":"application/json"})
    assert response.status_code == 409, response.text
    db.expire_all()
    assert worker.admission_date == date(2018, 1, 1)
    assert settlement.approved_amount == 900000


def test_explicit_mixed_salary_requires_documented_salary_and_independent_attendance(web_case):
    from app.employment_period_service import validate_professional_period
    from app.models import EmploymentPeriodSalary, EmployeeExit
    db,company,worker,_,settlement=closed_worker(web_case)
    exit_record=db.get(EmployeeExit,settlement.employee_exit_id)
    exit_record.effective_date=date(2026,1,10)
    worker.termination_date=exit_record.effective_date
    db.commit()
    proposal(db,company,worker,new_admission=date(2026,1,20))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    old.seniority_from=old.admission_date
    new.status="Vigente";new.seniority_from=new.admission_date
    worker.status="Activo";worker.admission_date=new.admission_date;worker.termination_date=None
    db.add(EmploymentPeriodSalary(employment_period_id=old.id,effective_from=old.admission_date,
        amount=3500000,source="Recibo original",created_by="qa@example.invalid"))
    db.commit()
    data=dict(kind="salary",month="2026-01",mixed_link_mode="on",employment_period_id=str(old.id),
        pay_basis="monthly",salary="3500000",mixed_regime_confirmed="on",apply_ips="on",
        period_start="2026-01-01",period_end="2026-01-10",days_paid="10",days_worked="8",
        partial_link_reviewed="on",partial_link_evidence="Contrato y marcaciones originales")
    assert validate_professional_period(db,worker,data).id==old.id
    for change in (dict(salary="4000000"),dict(attendance_source_id="1"),
                   dict(advances_confirmed="on"),dict(period_end="2026-01-31"),
                   dict(mixed_regime_confirmed=""),dict(employment_period_id=str(new.id))):
        with pytest.raises(ValueError):
            validate_professional_period(db,worker,data|change)
    assert worker.admission_date==date(2026,1,20) and settlement.approved_amount==900000
