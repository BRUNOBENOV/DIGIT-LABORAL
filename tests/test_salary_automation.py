"""Monthly salary workflow, using only synthetic isolated studios."""
import json
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models import (CalculationRecord, Employee, EmployeeComplianceProfile, IntegrationBatch,
                        LaborOperation, Payroll, PayrollComplianceDetail, PayrollLine)
from app.official_salary_import import prepare_import
from tests.test_labor_suite import token, web_case  # noqa: F401
from tests.test_phase1_reconciliation import add_vacation
from tests.test_phase1_salary_integrity import add_reposo

URL = "/app/salarios/automatizar"


def select_rows(info):
    return json.dumps({r["id"]: r["token"] for r in info["rows"] if "token" in r})


@pytest.fixture
def month(web_case, monkeypatch):
    client, db, box, company, worker, other = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 21))
    monkeypatch.setattr("app.salary_month_defaults.current_date", lambda: date(2026, 12, 21))
    company.ips_employer_number = "0101-01-00001"
    company.mtess_employer_number = "123456"
    worker.admission_date = date(2020, 1, 1)
    worker.base_salary = 3044000
    profile = EmployeeComplianceProfile(employee_id=worker.id, salary_type="Mensual", shift="Diurno",
                                        daily_hours=8, weekly_hours=48)
    db.add(profile)
    db.commit()
    csrf = token(client, URL)
    m = SimpleNamespace(client=client, db=db, user=box["user"], company=company, worker=worker,
                        other=other, profile=profile, period="2026-11", csrf=csrf)

    def send(action="preview", **params):
        values = dict(company_id=company.id, period=m.period, action=action, confirmed="yes", csrf_token=csrf)
        values.update(params)
        return client.post(URL, data=values, headers={"X-CSRF-Token": csrf, "accept": "application/json"},
                           follow_redirects=False)

    def preview(**args):
        response = send(**args)
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        return response.json()

    def operate(action="save", **fields):
        options = json.dumps({worker.id: fields} if fields else {})
        info = preview(options=options)
        response = send(action, selection=select_rows(info), options=options)
        assert response.status_code == 200, (response.text, info["rows"])
        db.expire_all()
        return db.get(CalculationRecord, response.json()["saved"][0])

    def export(authority):
        return prepare_import(db, company, m.period, authority, source_type="approved",
                              payment_code="1", rei_category="1", name_order="nombre_primero")
    m.send, m.preview, m.operate, m.export = send, preview, operate, export
    return m


def advance(m, status="Entregado"):
    op = LaborOperation(company_id=m.company.id, employee_id=m.worker.id, operation_type="advance",
                        title="Pago de prueba", effective_date=date(2026, 11, 7), status=status, amount=125000,
                        payload_json=json.dumps({"deduction_period": m.period, "payment_method": "Efectivo"}))
    m.db.add(op)
    m.db.commit()
    return op


def test_selection_commission_advance_receipts_payroll_and_exports(month):
    m = month
    advance(m)
    opts = json.dumps({m.worker.id: {"commissions": "250000"}})
    info = m.preview(options=opts)
    r, = info["rows"]
    assert (r["status"], r["gross"], r["ips"], r["net"], r["advances"]) == (
        "new", 3294000, 296460, 2872540, 125000)
    assert r["attendance"] == "Calendario" and not m.db.query(CalculationRecord).count()
    assert m.send("save", selection=select_rows(info)).status_code == 409
    item = m.operate(commissions="250000")
    assert item.status == "Borrador" and m.preview()["rows"][0]["status"] == "draft"
    assert m.send("save", options=opts, selection=select_rows(info)).status_code == 409
    assert m.send("payroll").status_code == 409
    draft = m.preview()
    assert m.operate("approve").id == item.id and item.status == "Aprobado"
    assert m.send("approve", selection=select_rows(draft)).status_code == 409
    ready = m.preview()
    assert ready["payroll_net"] == item.amount and ready["can_consolidate"]
    assert m.send("payroll", payroll_token="x").status_code == 409
    assert m.send("payroll", payroll_token=ready["payroll_token"]).status_code == 200
    assert m.send("payroll", payroll_token=ready["payroll_token"]).status_code == 409
    line = m.db.query(PayrollLine).one()
    assert (line.commissions, line.advances, line.net, line.ips_employee) == (250000, 125000, item.amount, 296460)
    assert m.db.query(Payroll).one().status == "Borrador"
    assert m.db.query(PayrollComplianceDetail).one().days_paid == 30
    assert m.db.query(LaborOperation).one().status == "Entregado"
    assert not m.db.query(IntegrationBatch).count()
    rei, errors = m.export("REI")
    assert not errors and rei[0][6:8] == [30, 3294000]
    reop, errors = m.export("REOP")
    assert not errors and reop[0][9:11] == [3044000, 250000]
    close = m.client.post(f"/app/payrolls/{line.payroll_id}/status", data={"csrf_token": m.csrf, "status": "Cerrada"},
                          headers={"X-CSRF-Token": m.csrf}, follow_redirects=False)
    assert close.status_code == 303
    assert m.preview()["guards"] and m.db.query(CalculationRecord).count() == 1


def test_stale_row_rejects_whole_selection_and_search_is_scoped(month):
    m = month
    second = Employee(company_id=m.company.id, full_name="Zeta", document_number="1000003",
                      admission_date=date(2021, 1, 1), base_salary=4000000, ips_contributor=False)
    m.db.add(second)
    m.db.flush()
    m.db.add(EmployeeComplianceProfile(employee_id=second.id, salary_type="Mensual", shift="Diurno",
                                       daily_hours=8, weekly_hours=44))
    m.db.commit()
    all_rows = m.preview()
    assert len(all_rows["rows"]) == 2 and all_rows["rows"][1]["net"] == 4000000
    assert m.preview(search="zeta")["count"] == 1
    second.base_salary += 1
    m.db.commit()
    assert m.send("save", selection=select_rows(all_rows)).status_code == 409
    assert not m.db.query(CalculationRecord).count()
    assert m.send("save", selection=select_rows(m.preview(search="zeta"))).status_code == 200
    assert m.db.query(CalculationRecord).one().employee_id == second.id
    assert m.preview()["rows"][0]["status"] == "new"


def test_replacement_keeps_history_rechecks_old_record_and_late_changes(month):
    from app.main import _revalidate_calculation_before_approval
    m = month
    old = m.operate(commissions="200000")
    inputs = old.input_json
    stale = select_rows(m.preview())
    advance(m)
    assert m.send("approve", selection=stale).status_code == 409
    with pytest.raises(HTTPException):
        _revalidate_calculation_before_approval(old, m.db)
    row, = m.preview()["rows"]
    assert row["status"] == "update" and row["net"] == old.amount - 125000
    new = m.operate()
    assert new.id != old.id and old.status == "Rectificado" and old.input_json == inputs
    assert json.loads(new.input_json)["rectifies_record_id"] == str(old.id)
    old.input_json = "{}"
    m.db.commit()
    assert m.send("approve", selection=select_rows(m.preview())).status_code == 409
    old.input_json = inputs
    m.db.commit()
    assert m.operate("approve").id == new.id
    ready = m.preview()
    m.worker.base_salary += 20000
    m.db.commit()
    assert m.send("payroll", payroll_token=ready["payroll_token"]).status_code == 409
    assert not m.db.query(Payroll).count()
    assert m.export("REI")[1]
    assert m.export("REOP")[1]


def test_current_month_forecast_only_and_role_guards(month):
    m = month
    m.period = "2026-12"
    m.user.role = "auxiliar"
    m.db.commit()
    item = m.operate()
    info = m.preview()
    assert not info["can_approve"]
    assert m.send("approve", selection=select_rows(info)).status_code == 403
    assert m.send("payroll").status_code == 403
    m.user.role = "administrador"
    m.db.commit()
    assert m.send("approve", selection=select_rows(info)).status_code == 409
    assert item.status == "Borrador" and not m.db.query(Payroll).count()
    assert m.send(period="2027-01").status_code == 422


def test_anti_tampering_and_scope(month):
    m = month
    assert m.client.post(URL, data={"company_id": m.company.id, "period": m.period}).status_code == 403
    assert m.send(company_id=m.other.company_id).status_code in (403, 404)
    assert m.send("save", confirmed="", selection=select_rows(m.preview())).status_code == 422
    assert m.send("save", selection=json.dumps({m.other.id: "b" * 64})).status_code == 409
    assert m.send(options=json.dumps({m.other.id: {}})).status_code == 409
    for bad in ('{"1":{"net":"0"}}', '{"1":{"ips_rate":"1"}}', '{"1":{},"1":{}}',
                '{"1":{"days_worked":"32"}}', '{"1":{"commissions":"-1"}}', '[]'):
        assert m.send(options=bad).status_code == 422
    assert not m.db.query(CalculationRecord).count()


@pytest.mark.parametrize("kind", ["payroll", "official", "manual", "pending", "duplicates", "partial", "edited"])
def test_never_overwrite_protected_or_incomplete_cases(month, kind):
    m = month
    before = m.preview()
    if kind == "payroll":
        m.db.add(Payroll(company_id=m.company.id, period=m.period, status="Cerrada"))
    elif kind == "official":
        m.db.add(IntegrationBatch(studio_id=m.company.studio_id, batch_type="Salarios", company_id=m.company.id, authority="REOP", period=m.period, status="Presentado"))
    elif kind == "manual":
        m.db.add(CalculationRecord(company_id=m.company.id, employee_id=m.worker.id, calculation_type="suite_salary",
                                   reference_period=m.period, status="Borrador", amount=100, source="Centro laboral",
                                   input_json="{}", result_json="{}"))
    elif kind == "edited":
        m.operate().notes = "Conservar ajuste manual"
    elif kind == "partial":
        m.worker.admission_date = date(2026, 11, 15)
    elif kind == "pending":
        advance(m, "Pendiente")
    else:
        advance(m)
        advance(m)
    m.db.commit()
    row, = m.preview()["rows"]
    assert "token" not in row and row["status"] in ("review", "protected", "existing"), row
    assert m.send("save", selection=select_rows(before)).status_code == 409


def test_reposo_correct_paid_days_and_ambiguous_31_day_month(month):
    m = month
    add_reposo(m.db, m.company, m.worker, date(2026, 11, 9), date(2026, 11, 13))
    row, = m.preview()["rows"]
    assert row["paid"] == "25" and row["gross"] == 2536666 and row["unpaid"] == 5, row
    m.operate()
    m.operate("approve")
    m.period = "2026-10"
    add_reposo(m.db, m.company, m.worker, date(2026, 10, 9), date(2026, 10, 13))
    row, = m.preview()["rows"]
    assert row["status"] == "review" and "REI" in row["issues"][0]


@pytest.mark.parametrize("credit", [True, False])
def test_split_vacation_credit_only_once_and_no_duplicate_discount(month, monkeypatch, credit):
    m = month
    m.period = "2026-12"
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2027, 1, 5))
    monkeypatch.setattr("app.salary_month_defaults.current_date", lambda: date(2027, 1, 5))
    add_vacation(m.db, m.company, m.worker, with_credit=credit)
    row, = m.preview()["rows"]
    assert row["vacation"] == 913200 and row["ips"] == (191772 if credit else 273960), row
    m.operate()
    item = m.operate("approve")
    assert m.send("payroll", payroll_token=m.preview()["payroll_token"]).status_code == 200
    line = m.db.query(PayrollLine).one()
    assert line.net == item.amount == 3044000 - row["ips"] - row["vacation"]
    assert line.other_discount == row["vacation"]
    rows, errors = m.export("REOP")
    assert not errors and rows[0][9] == 2130800 and rows[0][25] == row["ips"]


def test_daily_requires_approved_hours_and_explicit_rate(month):
    m = month
    m.profile.salary_type = m.worker.payment_frequency = "Jornal"
    for day in (3, 4):
        m.db.add(LaborOperation(company_id=m.company.id, employee_id=m.worker.id, operation_type="hours",
                 title="Jornada", status="Aprobado", effective_date=date(2026, 11, day),
                 payload_json=json.dumps({"regular_hours": 8})))
    m.db.commit()
    assert m.preview()["rows"][0]["status"] == "review"
    m.operate(daily_rate="130000")
    item = m.operate("approve")
    assert item.amount == 236600 and json.loads(item.input_json)["days_paid"] == "2"
    assert m.send("payroll", payroll_token=m.preview()["payroll_token"]).status_code == 200


def test_overtime_bonuses_special_ips_and_attendance_change(month):
    m = month
    assert m.preview(options=json.dumps({m.worker.id: {"bonuses": "50000"}}))["rows"][0]["status"] == "review"
    assert m.preview(options=json.dumps({m.worker.id: {"ips_regime": "ande"}}))["rows"][0]["status"] == "review"
    m.operate(bonuses="50000", reop_bonuses_category="premios", day_extra_hours="1,5",
              ips_regime="ande", ips_reason="Prueba registrada")
    m.operate("approve")
    assert m.send("payroll", payroll_token=m.preview()["payroll_token"]).status_code == 200
    line = m.db.query(PayrollLine).one()
    assert line.overtime > 0 and line.ips_rate == 6 and line.bonuses == 50000
    from app.salary_reconciliation import verify_rei_line
    detail = m.db.query(PayrollComplianceDetail).one()
    detail.days_worked -= 1
    m.db.commit()
    with pytest.raises(ValueError):
        verify_rei_line(m.db, line, m.db.query(CalculationRecord).one())


def test_monthly_admission_bounded_and_confirmed_before_automation(month):
    m = month
    m.worker.admission_date = date(2026, 11, 16)
    m.db.commit()
    row, = m.preview()["rows"]
    assert row["status"] == "review" and row["maximum_paid"] == 15 and row["editable"]
    values = dict(entry_evidence="Planilla de asistencia 16 al 30", days_worked="13", hours_worked="104")
    assert m.preview(options=json.dumps({m.worker.id: dict(values, entry_paid="16")}))["rows"][0]["status"] == "review"
    item = m.operate(entry_paid="15", **values)
    assert json.loads(item.result_json)["gross"] == 1522000
    m.operate("approve")
    assert m.send("payroll", payroll_token=m.preview()["payroll_token"]).status_code == 200
    detail = m.db.query(PayrollComplianceDetail).one()
    assert detail.period_start == m.worker.admission_date and detail.days_paid == 15 and detail.days_worked == 13


def test_non_contributor_and_paginated_employee_review(month, monkeypatch):
    m = month
    m.worker.ips_contributor = False
    m.db.commit()
    m.operate()
    m.operate("approve")
    assert m.send("payroll", payroll_token=m.preview()["payroll_token"]).status_code == 200
    line = m.db.query(PayrollLine).one()
    assert line.net == line.gross and not (line.ips_employee or line.ips_base)
    assert not m.export("REI")[0] and not m.export("REOP")[0]
    m.period = "2026-12"
    monkeypatch.setattr("app.salary_automation.PAGE_SIZE", 1)
    m.db.add(Employee(company_id=m.company.id, full_name="Zeta", document_number="1000030",
                      admission_date=date(2022, 1, 1), base_salary=4500000))
    m.db.commit()
    first = m.preview()
    assert first["pages"] == 2 and first["rows"][0]["previous"] == line.net
    assert m.preview(page=2)["rows"][0]["name"] == "Zeta"
    assert m.send("save", page=2, selection=select_rows(first)).status_code == 409
