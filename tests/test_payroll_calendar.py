import pytest
from app.payroll_calendar import calendar_proposal
from tests.test_labor_suite import web_case


def test_calendar_decrees_and_weekly_distribution():
    p = calendar_proposal("2026-12")
    assert (p["paid"], p["days"], p["hours"], p["sundays"]) == (30, 24, 192, 4)
    assert [day for day, _ in p["holidays"]] == ["2026-12-07", "2026-12-08", "2026-12-25"]
    assert calendar_proposal("2026-12", 8, 44)["hours"] == 176
    assert calendar_proposal("2026-02")["paid"] == 30
    assert calendar_proposal("2026-09")["holidays"][0][0] == "2026-09-28"
    with pytest.raises(ValueError):
        calendar_proposal("2027-01")
    with pytest.raises(ValueError):
        calendar_proposal("2026-12", 9, 54)


def test_calendar_bulk_preserves_salary_and_requires_confirmation(web_case, monkeypatch):
    from datetime import date
    from app import main
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposal_digest, proposals_for_payroll
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2020, 1, 1)
    employee.payment_frequency = "Mensual"
    payroll = Payroll(company_id=company.id, period="2026-11", total_gross=1000000,
                      total_ips_employee=90000, total_net=910000)
    db.add(payroll)
    db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id, base_salary=1000000,
                       gross=1000000, ips_base=1000000, ips_rate=9, ips_employee=90000,
                       total_discounts=90000, net=910000)
    db.add(line)
    db.commit()
    monkeypatch.setattr(main, "current_paraguay_date", lambda: date(2026, 12, 3))
    path = f"/app/payrolls/{payroll.id}"
    page = client.get(path)
    assert page.status_code == 200, page.text
    assert "Confirmar asistencia y pago en bloque" in page.text
    csrf = token(client, path)
    assert client.post(path + "/status", data={"csrf_token":csrf,"status":"Cerrada","next_step":"reop"}).status_code == 409
    proposals = proposals_for_payroll(db, payroll, [line], {}, review_payroll(db, payroll, [line], {}))
    data = {"csrf_token": csrf, "calendar_digest": proposal_digest(proposals), "payment_method": "3"}
    assert client.post(path + "/confirm-calendar", data=data).status_code == 422
    response = client.post(path + "/confirm-calendar", data=data | {"confirmed": "si"}, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    detail = db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).one()
    assert detail.days_paid == 30
    assert detail.days_worked == 25 and detail.hours_worked == 200
    assert line.net == 910000 and payroll.total_gross == 1000000
    assert client.post(path + "/confirm-calendar", data=data | {"confirmed": "si"}).status_code == 409
    closed = client.post(path + "/status", data={"csrf_token":csrf,"status":"Cerrada","next_step":"reop"}, follow_redirects=False)
    assert closed.status_code == 303, closed.text
    assert "authority=REOP&source_type=payroll" in closed.headers["location"]


def test_reop_uses_separate_paid_days_without_exceeding_actual_february_days(monkeypatch):
    from datetime import date
    from app.official_salary_import import prepare_import
    from tests.test_official_salary_import import fixture_records
    company, _, _, detail = fixture_records(monkeypatch)
    detail.period_start = date(2026, 2, 1)
    detail.period_end = date(2026, 2, 28)
    detail.days_worked = 24
    detail.days_paid = 30
    detail.hours_worked = 192
    rows, errors = prepare_import(None, company, "2026-02", "REOP", payment_code="auto")
    assert not errors, errors
    assert rows[0][5] == 30 and rows[0][7] == 192
