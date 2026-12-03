from datetime import date
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app.models import ComplianceEvent, Payroll, PayrollLine
from tests.test_labor_suite import token, web_case  # noqa: F401


def test_monthly_list_filters_status_counts_and_preserves_context(web_case):
    client, db, _, company, employee, foreign_employee = web_case
    company.company_code = 87421
    employee.employee_code = 73592
    for period, status in (("2025-02", "Cerrada"), ("2025-03", "Borrador")):
        db.add(Payroll(company_id=company.id, period=period, status=status,
                       lines=[PayrollLine(employee_id=employee.id)]))
    db.add(Payroll(company_id=foreign_employee.company_id, period="2025-03", status="En revisión"))
    db.commit()

    def listing(**params):
        response = client.get("/app/payrolls", params=params)
        assert response.status_code == 200
        return BeautifulSoup(response.text, "html.parser")

    assert [row.get_text() for row in listing().select(".payroll-month")] == ["2025-03", "2025-02"]
    assert [row.get_text() for row in listing(direction="asc").select(".payroll-month")] == ["2025-02", "2025-03"]
    for term in (str(company.company_code), str(employee.employee_code)):
        assert len(listing(q=term).select("#payrollTable tbody tr")) == 2
    params = dict(period="2025-03", employee_id=employee.id, q=employee.full_name)
    soup = listing(**params, status="Cerrada")
    assert soup.select_one(".payroll-empty")
    tabs = soup.select(".payroll-statuses a")
    assert [link.span.get_text() for link in tabs] == ["1", "1", "0", "0"]
    assert tabs[-1]["aria-current"] == "page"
    response = client.get(tabs[1]["href"])
    assert response.status_code == 200
    populated = BeautifulSoup(response.text, "html.parser")
    assert populated.select_one(".payroll-row-action a").get_text(strip=True).startswith("Continuar")
    assert populated.select_one("#payroll-create select option[selected]")["value"] == str(company.id)
    assert populated.select_one('#payroll-create [name="period"]')["value"] == "2025-03"
    for link in populated.select(".payroll-related a"):
        query = parse_qs(urlsplit(link["href"]).query)
        assert query["company_id"] == [str(company.id)] and query["employee_id"] == [str(employee.id)]
        assert (query.get("month") or query.get("period")) == ["2025-03"]
    assert client.get("/app/payrolls", params={"period": "2025-13"}).status_code == 400


def test_empty_draft_can_be_corrected_and_retries_open_saved_payroll(web_case):
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2025, 3, 1)
    db.commit()
    path = "/app/payrolls"
    initial = BeautifulSoup(client.get(path).text, "html.parser")
    assert "Todavía no hay nóminas" in initial.select_one(".payroll-empty").get_text()
    assert initial.select_one(".payroll-pager").has_attr("hidden")
    data = dict(csrf_token=token(client, path), company_id=company.id, period="2025-02", notes="Revisar anticipos")
    denied = client.post(path, data=data)
    assert denied.status_code == 409
    form = BeautifulSoup(denied.text, "html.parser").select_one("#payroll-create[open] form")
    assert form.select_one('[role="alert"]') and form.textarea.string == data["notes"]
    assert form.select_one('[name="period"]')["value"] == "2025-02"
    assert db.scalar(select(func.count(Payroll.id))) == 0
    assert db.scalar(select(func.count(ComplianceEvent.id))) == 0

    data["period"] = "2025-03"
    created = client.post(path, data=data, follow_redirects=False)
    assert created.status_code == 303
    saved = db.scalars(select(Payroll)).one()
    assert created.headers["location"] == f"{path}/{saved.id}"
    saved.status = "Cerrada"
    db.commit()
    old_notes, old_gross, old_net = saved.notes, saved.total_gross, saved.total_net
    assert data["notes"] in old_notes
    event_count = db.scalar(select(func.count(ComplianceEvent.id)))
    repeated = client.post(path, data={**data, "notes": "Otro intento"})
    assert repeated.status_code == 200 and "Se abrió la nómina guardada" in repeated.text
    db.expire_all()
    assert db.scalars(select(Payroll)).one().id == saved.id
    assert (saved.status, saved.notes, saved.total_gross, saved.total_net) == ("Cerrada", old_notes, old_gross, old_net)
    assert db.scalar(select(func.count(PayrollLine.id))) == 1
    assert db.scalar(select(func.count(ComplianceEvent.id))) == event_count


def test_company_account_sees_only_its_payrolls_and_consultation_actions(web_case):
    client, db, box, company, _, foreign_employee = web_case
    user = box["user"]
    user.role, user.company_id = "empresa", company.id
    db.add_all([Payroll(company_id=company.id, period="2025-05"),
                Payroll(company_id=foreign_employee.company_id, period="2025-05")])
    db.commit()
    page = BeautifulSoup(client.get("/app/payrolls").text, "html.parser")
    assert page.select_one(".payroll-statuses a span").string == "1"
    assert page.select_one(".payroll-row-action a").get_text(strip=True).startswith("Ver nómina")
    assert not page.select_one("#payroll-create")
    assert [a["href"].split("?")[0] for a in page.select(".payroll-related a")] == ["/app/reports/liquidaciones-salarios"]


def test_draft_uses_employment_dates_and_scopes_due_exits_to_the_chosen_company(web_case):
    from app.models import Employee, EmployeeExit

    client, db, _, company, employee, other = web_case
    employee.admission_date = date(2024, 1, 1)
    employee.status, employee.termination_date = "Desvinculado", date(2025, 7, 1)
    for number, (hired, left) in enumerate([
        (date(2024, 1, 1), date(2025, 5, 31)),  # Ended before June.
        (date(2025, 7, 1), None),               # Starts after June.
        (date(2024, 1, 1), None),               # Undated legacy departure.
    ]):
        db.add(Employee(company_id=company.id, full_name=f"Prueba {number}", document_number=f"30000{number}",
                        admission_date=hired, termination_date=left, status="Activo" if number == 1 else "Desvinculado"))
    other_exit = EmployeeExit(company_id=other.company_id, employee_id=other.id, effective_date=date(2025, 1, 1),
                              reason="renuncia", initiated_by="Trabajador", status="Programado")
    db.add(other_exit)
    db.commit()
    data = dict(company_id=company.id, period="2025-06", csrf_token=token(client, "/app/payrolls"))
    assert client.post("/app/payrolls", data=data, follow_redirects=False).status_code == 303
    assert db.scalars(select(PayrollLine.employee_id)).all() == [employee.id]
    db.refresh(other_exit)
    assert other_exit.status == "Programado" and other_exit.constancia_certificate_id is None
