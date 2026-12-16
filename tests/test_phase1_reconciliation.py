"""Real endpoints, synthetic salaries and receipts only."""
import io
import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook

from app.labor_calculator import calculate, CalculationError
from app.models import (CalculationRecord, LaborOperation, Vacation, ComplianceEvent,
                        Payroll, PayrollLine, PayrollComplianceDetail)
from app.official_salary_import import prepare_import, build_reop_xlsx, build_rei_txt
from app.payroll_automatic_adjustments import sync_line
from app.reop_salary_service import build_reop_salary_payload, validate_reop_salary_payload
from app.salary_report_service import build_salary_report_model
from app.vacation_payment_offset import allocate, salary_offsets
from tests.test_phase1_salary_integrity import add_reposo
from tests.test_rei_pdf_salary import HEADER, pdf
from tests.test_labor_suite import salary, token, web_case  # noqa: F401

URL = "/app/compliance/portal-reconciliation/importar-pdf"
VACATIONS = "/app/compliance/salary-import/vacaciones.xlsx"


@pytest.fixture
def payroll_case(web_case, monkeypatch):
    client, db, _, company, worker, _ = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 16))
    monkeypatch.setattr("app.salary_month_defaults.current_date", lambda: date(2026, 12, 16))
    company.ips_employer_number = "0101-01-00001"
    company.mtess_employer_number = "123456"
    worker.admission_date = date(2020, 1, 1)
    worker.payment_frequency = "Mensual"
    worker.base_salary = 3044000
    worker.ips_contributor = True
    db.commit()
    return client, db, company, worker


def import_row(client, days, real, movement="REPOSO", review=None, fingerprint=None):
    header = HEADER.replace("NOVIEMBRE", "OCTUBRE").replace("Can.Asegur: 2", "Can.Asegur: 1")
    header = header.replace("3.449.866", str(real))
    raw = pdf(header + f"123456 1000001 PERSONA SINTETICA {real} {days} {real} {movement}\n")
    # fitz can generate a fresh PDF ID each time, so reuse the analyzed file.
    if fingerprint:
        raw = client.last_pdf
    client.last_pdf = raw
    fields = {"salary_reviews": json.dumps({"1000001": review} if review else {})}
    if fingerprint:
        fields.update(confirm="yes", fingerprint=fingerprint)
    return client.post(URL, data=fields, headers={"X-CSRF-Token": token(client, URL)},
                       files={"upload": ("planilla.pdf", raw, "application/pdf")})


@pytest.mark.parametrize("days,real", [(25, 2536666), (26, 2638133)])
def test_month31_rei_replays_only_the_exact_evidence(payroll_case, days, real):
    from app.main import _revalidate_calculation_before_approval
    client, db, company, worker = payroll_case
    op = add_reposo(db, company, worker, date(2026, 10, 10), date(2026, 10, 14))
    preview = import_row(client, days, real).json()
    assert preview["ready"] == 1, preview
    assert preview["rows"][0]["reconciliation"] == "month31"
    saved = import_row(client, days, real, fingerprint=preview["fingerprint"]).json()
    item = db.get(CalculationRecord, saved["created"][0])
    assert item.status == "Borrador"
    _revalidate_calculation_before_approval(item, db)
    op.effective_date, op.end_date = date(2026, 10, 11), date(2026, 10, 15)
    db.commit()
    with pytest.raises(HTTPException) as exc:
        _revalidate_calculation_before_approval(item, db)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("days,real,movement", [(25, 2536665, "REPOSO"), (24, 2435200, "REPOSO"),
                                               (30, 3044000, "NORMAL")])
def test_month31_blocks_near_misses(payroll_case, days, real, movement):
    client, db, company, worker = payroll_case
    add_reposo(db, company, worker, date(2026, 10, 10), date(2026, 10, 14))
    assert import_row(client, days, real, movement).json()["ready"] == 0


def test_daily_exact_contract_and_attendance_only(payroll_case):
    from app.main import _revalidate_calculation_before_approval
    client, db, company, worker = payroll_case
    worker.payment_frequency = "Jornal"
    add_reposo(db, company, worker, date(2026, 10, 10), date(2026, 10, 14))
    review = dict(jornal="130000", confirmed="yes")
    assert not import_row(client, 2, 260000, review=review).json()["ready"]
    for day in (5, 6):
        op = LaborOperation(employee_id=worker.id, company_id=company.id, operation_type="hours",
                            effective_date=date(2026, 10, day), title="Turno", status="Aprobado",
                            payload_json=json.dumps({"regular_hours": 8}))
        db.add(op)
    db.commit()
    assert not import_row(client, 2, 260000).json()["ready"]
    assert not import_row(client, 2, 260000, review=dict(review, jornal="129999")).json()["ready"]
    assert not import_row(client, 3, 390000, review=review).json()["ready"]
    preview = import_row(client, 2, 260000, review=review).json()
    assert preview["ready"] == 1, preview
    stale = import_row(client, 2, 260000, review=dict(review, confirmed="no"), fingerprint=preview["fingerprint"])
    assert stale.status_code == 409
    saved = import_row(client, 2, 260000, review=review, fingerprint=preview["fingerprint"]).json()
    item = db.get(CalculationRecord, saved["created"][0])
    assert item.amount == 236600
    assert json.loads(item.input_json)["hours_worked"] == "16"
    op.status = "Anulado"
    db.commit()
    with pytest.raises(HTTPException):
        _revalidate_calculation_before_approval(item, db)
    op.status = "Aprobado"
    db.commit()
    _revalidate_calculation_before_approval(item, db)
    item.status = "Aprobado"
    db.commit()
    path = "/app/payrolls"
    csrf = token(client, path)
    create = client.post(path, data=dict(company_id=company.id, period="2026-10", csrf_token=csrf),
                         follow_redirects=False)
    assert create.status_code == 303, create.text
    line = db.query(PayrollLine).one()
    detail = db.query(PayrollComplianceDetail).one()
    assert (detail.days_worked, detail.hours_worked, line.net) == (2, 16, 236600)
    close = client.post(f"{path}/{line.payroll_id}/status", data={"csrf_token": csrf, "status": "Cerrada"},
                        follow_redirects=False)
    assert close.status_code == 303, close.text
    for authority, column in (("REOP", 5), ("REI", 6)):
        rows, errors = export(db, company, "2026-10", authority, source="payroll")
        assert not errors, errors
        assert rows[0][column] == 2
    op.status = "Anulado"
    db.commit()
    assert export(db, company, "2026-10", source="payroll")[1]


@pytest.mark.parametrize("days", [list(range(1, 28)), [3, 3]])
def test_daily_blocks_excessive_or_duplicate_attendance(payroll_case, days):
    client, db, company, worker = payroll_case
    worker.payment_frequency = "Jornal"
    for day in days:
        db.add(LaborOperation(employee_id=worker.id, company_id=company.id, operation_type="hours",
                             effective_date=date(2026, 10, day), title="Turno", status="Aprobado",
                             payload_json=json.dumps({"regular_hours": 4})))
    db.commit()
    count = len(set(days))
    res = import_row(client, count, 130000 * count, "NORMAL", dict(jornal="130000", confirmed="yes"))
    assert res.status_code == 200, res.text
    assert not res.json()["ready"]


@pytest.mark.parametrize("regime,personal,employer", [
    ("magisterio", 167420, 76100), ("ande", 182640, 365280), ("ministerio_publico", 91320, 197860)])
def test_special_ips_selected_for_one_worker(payroll_case, regime, personal, employer):
    from app.main import _revalidate_calculation_before_approval
    client, db, _, worker = payroll_case
    review = dict(regime=regime, reference="Afiliación sintética 404")
    assert not import_row(client, 30, 3044000, "NORMAL", {"regime": regime}).json()["ready"]
    preview = import_row(client, 30, 3044000, "NORMAL", review).json()
    assert preview["ready"] == 1, preview
    row = preview["rows"][0]
    assert (row["preview_ips"], row["preview_employer_ips"]) == (personal, employer)
    assert row["net"] == 3044000 - personal
    saved = import_row(client, 30, 3044000, "NORMAL", review, preview["fingerprint"]).json()
    item = db.get(CalculationRecord, saved["created"][0])
    _revalidate_calculation_before_approval(item, db)
    assert json.loads(item.result_json)["employer_contribution"] == employer
    assert worker.base_salary == 3044000
    worker.document_number = "1112223"
    db.commit()
    with pytest.raises(HTTPException, match="evidencia"):
        _revalidate_calculation_before_approval(item, db)


@pytest.mark.parametrize("regime", ["desconocido", "ande", "magisterio", "ministerio_publico"])
def test_mismatched_rates_are_never_silently_used(regime):
    with pytest.raises(CalculationError, match="régimen"):
        calculate(salary(ips_regime=regime, ips_reason="Constancia registrada"))


def add_vacation(db, company, worker, *, double=False, with_credit=True):
    item = Vacation(employee_id=worker.id, period_year=2026, entitled_days=12, used_days=0, status="Aprobada",
                    start_date=date(2026, 12, 21), end_date=date(2027, 1, 5), payment_date=date(2026, 12, 10),
                    paid_amount=2435200 if double else 1217600, notes="=1+2")
    db.add(item)
    db.flush()
    snapshot = dict(vacation_id=item.id, start="2026-12-21", end="2027-01-05", factor=2 if double else 1,
                    ordinary_amount=1217600, paid_amount=item.paid_amount, payment_date="2026-12-10",
                    allocation=allocate(1217600, item.start_date, item.end_date))
    if with_credit:
        snapshot.update(ordinary_ips_withheld=109584, ips_evidence="Recibo sintético",
                        ips_allocation=allocate(109584, item.start_date, item.end_date))
    event = ComplianceEvent(company_id=company.id, employee_id=worker.id, authority="REOP",
                            event_type="Vacaciones", event_date=item.start_date, status="Borrador",
                            source_key=f"vacation:{item.id}:reop", payload_json=json.dumps(
                                dict(salary_payment_allocation=snapshot, notice_date="2026-11-23")))
    db.add(event)
    db.commit()
    return item, event


def save_salary(db, company, worker, period="2026-12"):
    rows = salary_offsets(db, worker, period)
    data = salary(month=period, salary="3044000", days_worked="15", hours_worked="120", payment_method="Efectivo",
                  payment_date="2026-12-31", pieces_or_tasks="0", pay_basis="monthly", vacation_paid_offset=str(rows[0]["amount"]),
                  vacation_ips_withheld=str(rows[0].get("ips_withheld", 0)), other_discount="12000",
                  discount_reason="Autorización de prueba")
    result = calculate(data)
    result["vacation_payment_provenance"] = rows
    item = CalculationRecord(company_id=company.id, employee_id=worker.id, calculation_type="suite_salary",
                             reference_period=period, input_json=json.dumps(data), result_json=json.dumps(result),
                             status="Aprobado", source="Centro laboral", amount=result["net"])
    db.add(item)
    db.commit()
    return item


def export(db, company, period, authority="REOP", source="approved"):
    return prepare_import(db, company, period, authority, source_type=source, payment_code="1",
                          rei_category="1", name_order="nombre_primero")


@pytest.mark.parametrize("with_credit", [False, True])
def test_vacation_split_preserves_net_and_monthly_rei(payroll_case, with_credit):
    _, db, company, worker = payroll_case
    _, event = add_vacation(db, company, worker, with_credit=with_credit)
    item = save_salary(db, company, worker)
    original = (item.input_json, item.result_json, item.amount)
    rows, errors = export(db, company, item.reference_period)
    assert not errors, errors
    row = rows[0]
    assert len(row) == 32 and row[5] == 21 and row[9] == 2130800
    assert row[25] == (191772 if with_credit else 273960)
    assert row[28] == 12000 and sum(row[9:24]) - sum(row[k] for k in (24, 25, 26, 28, 30)) == item.amount
    book = load_workbook(io.BytesIO(build_reop_xlsx(rows)))
    assert book.active["J2"].value == 2130800
    model = build_salary_report_model(db, item, company, worker)
    handoff = build_reop_salary_payload(db, item, company, worker, model)
    assert not validate_reop_salary_payload(handoff), handoff
    assert handoff["gross"] == 2130800 and handoff["days_worked"] == "21"
    assert handoff["net"] == item.amount
    rows, errors = export(db, company, item.reference_period, "REI")
    assert not errors, errors
    assert rows[0][6:8] == [30, 3044000] and rows[0][10] == 3044000
    assert "3044000" in build_rei_txt(rows).decode("cp1252")
    assert original == (item.input_json, item.result_json, item.amount)
    from app.reop_salary_service import check_salary_evidence
    assert not check_salary_evidence(db, item, worker, handoff)
    event.status = "Anulado"
    db.commit()
    assert check_salary_evidence(db, item, worker, handoff)
    assert export(db, company, item.reference_period)[1]


def test_separate_vacation_file_counts_double_pay_once(payroll_case):
    client, db, company, worker = payroll_case
    vacation, _ = add_vacation(db, company, worker, double=True)
    for period in ("2026-12", "2027-01"):
        save_salary(db, company, worker, period)
    def workbook(period):
        response = client.get(VACATIONS, params=dict(company_id=company.id, period=period, source_type="approved"))
        assert response.status_code == 200, response.text[:200]
        return load_workbook(io.BytesIO(response.content))
    december, january = workbook("2026-12"), workbook("2027-01")
    assert december.worksheets[0]["L2"].value == 2435200
    assert december.worksheets[0]["M2"].data_type != "f"
    assert january.worksheets[0].max_row == 1
    assert december.worksheets[1]["F2"].value + january.worksheets[1]["F2"].value == 1217600
    assert december.worksheets[1]["G2"].value + january.worksheets[1]["G2"].value == 109584
    assert export(db, company, "2027-01")[0][0][5] == 27
    assert client.get(VACATIONS, params=dict(company_id=99999, period="2026-12", source_type="approved")).status_code == 404
    vacation.payment_date = date(2026, 12, 18)
    db.commit()
    assert client.get(VACATIONS, params=dict(company_id=company.id, period="2026-12", source_type="approved")).status_code == 422


def test_closed_payroll_with_ips_credit_yields_same_salary_split(payroll_case):
    client, db, company, worker = payroll_case
    add_vacation(db, company, worker)
    payroll = Payroll(company_id=company.id, period="2026-12")
    db.add(payroll)
    db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=worker.id, base_salary=3044000, gross=3044000,
                       ips_base=3044000, ips_rate=Decimal("9.00"), ips_employee=273960,
                       total_discounts=273960, net=2770040)
    db.add(line)
    db.flush()
    assert sync_line(db, payroll, line)
    db.add(PayrollComplianceDetail(payroll_line_id=line.id, period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                                   days_paid=30, days_worked=15, hours_worked=120, payment_method="Efectivo"))
    payroll.status, payroll.closed_at = "Cerrada", datetime.now(timezone.utc)
    db.commit()
    db.expire_all()
    rows, errors = export(db, company, payroll.period, source="payroll")
    assert not errors, errors
    assert rows[0][5] == 21 and rows[0][9] == 2130800 and rows[0][25] == 191772
    assert rows[0][28] == 0 and rows[0][29] is None and line.other_discount == 913200
    assert client.get(VACATIONS, params=dict(company_id=company.id, period="2026-12", source_type="payroll")).status_code == 200



def test_month31_special_ips_round_trip_into_payroll(payroll_case):
    from app.main import _revalidate_calculation_before_approval
    client, db, company, worker = payroll_case
    add_reposo(db, company, worker, date(2026, 10, 10), date(2026, 10, 14))
    review = {"regime": "ande", "reference": "Afiliación documentada"}
    preview = import_row(client, 25, 2536666, review=review).json()
    saved = import_row(client, 25, 2536666, review=review, fingerprint=preview["fingerprint"]).json()
    item = db.get(CalculationRecord, saved["created"][0])
    _revalidate_calculation_before_approval(item, db)
    item.status = "Aprobado"
    db.commit()
    path = "/app/payrolls"
    csrf = token(client, path)
    create = client.post(path, data=dict(company_id=company.id, period="2026-10", csrf_token=csrf),
                         follow_redirects=False)
    assert create.status_code == 303, create.text
    line = db.query(PayrollLine).one()
    assert (line.base_salary, line.ips_rate, line.net) == (2536666, 6, 2384466)
    path += f"/{line.payroll_id}"
    def close():
        return client.post(path + "/status", data={"csrf_token": csrf, "status": "Cerrada"}, follow_redirects=False)
    assert close().status_code == 409
    response = client.post(path + f"/lines/{line.id}", data=dict(
        csrf_token=csrf, base_salary=line.base_salary, days_paid="25", days_worked="20", hours_worked="160",
        period_start="2026-10-01", period_end="2026-10-31", payment_method="Efectivo"), follow_redirects=False)
    assert response.status_code == 303, response.text
    detail = db.query(PayrollComplianceDetail).one()
    assert detail.employer_ips == 304400
    assert detail.days_paid == 25, (detail.days_paid, detail.days_worked, json.loads(item.result_json)["rei_pdf_evidence"])
    result = close()
    assert result.status_code == 303, result.text
    rows, errors = export(db, company, "2026-10", source="payroll")
    assert not errors, errors
    assert rows[0][5] == 25 and rows[0][25] == 152200
    worker.base_salary += 1
    db.commit()
    assert export(db, company, "2026-10", source="payroll")[1]


def test_month31_rechecks_payroll_before_approval(payroll_case):
    from app.main import _revalidate_calculation_before_approval
    client, db, company, worker = payroll_case
    add_reposo(db, company, worker, date(2026, 10, 31), date(2026, 10, 31))
    preview = import_row(client, 30, 3044000).json()
    assert preview["ready"] == 1
    saved = import_row(client, 30, 3044000, fingerprint=preview["fingerprint"]).json()
    item = db.get(CalculationRecord, saved["created"][0])
    worker.base_salary = 3200000
    db.commit()
    with pytest.raises(HTTPException):
        _revalidate_calculation_before_approval(item, db)


def test_foreign_review_and_invalid_document_are_rejected(payroll_case):
    client, db, company, worker = payroll_case
    raw = pdf(HEADER.replace("Can.Asegur: 2", "Can.Asegur: 1").replace("3.449.866", "3.044.000") +
              "123456 1000001 PERSONA SINTETICA 3044000 30 3044000 NORMAL\n")
    for review in ({"111111": {}}, {"1000001": {"days_ips": "25"}}, {"1000001": {"regime": ["ande"]}}):
        result = client.post(URL, files={"upload": ("planilla.pdf", raw, "application/pdf")},
                             data={"salary_reviews": json.dumps(review)}, headers={"X-CSRF-Token": token(client, URL)})
        assert result.status_code == 422
    assert not db.query(CalculationRecord).count()
