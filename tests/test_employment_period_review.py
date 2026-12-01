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
