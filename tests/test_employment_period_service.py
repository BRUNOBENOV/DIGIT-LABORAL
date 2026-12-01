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
