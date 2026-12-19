from tests.test_labor_suite import web_case
from app import main as core, calculator_routes


def test_calculation_menu_skips_unused_history(web_case, monkeypatch):
    client, *_ = web_case
    def unexpected(*args, **kwargs):
        raise AssertionError("Index must not query history")
    monkeypatch.setattr(core, "calculation_history_page", unexpected)
    response = client.get("/app/calculations")
    assert response.status_code == 200
    assert "tipo=salary&amp;fast=1" in response.text


def test_fast_salary_context_defers_history_but_keeps_explicit_history(web_case, monkeypatch):
    client, db, _, company, employee, other = web_case
    calls = []
    original = calculator_routes.calculation_history_page
    def counted(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)
    monkeypatch.setattr(calculator_routes, "calculation_history_page", counted)
    path = f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}&month=2026-11&fast=1"
    page = client.get(path)
    assert page.status_code == 200
    assert not calls
    assert "Consultar historial" in page.text
    assert 'data-salary-context' in page.text
    assert 'name="fast" value="1"' in page.text
    assert employee.full_name in page.text
    response = client.get(path + "&history_page=1")
    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["employee_id"] == employee.id
    assert "Paginación de trazabilidad" in response.text
    foreign = client.get(f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={other.id}&fast=1")
    assert foreign.status_code in (400, 404)


def test_lazy_traceability_link_opens_existing_history_and_preserves_salary_month(web_case):
    from bs4 import BeautifulSoup
    from urllib.parse import urlsplit, parse_qs
    client, db, _, company, employee, *_ = web_case
    path = f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}&month=2026-11&fast=1"
    page = client.get(path)
    assert page.status_code == 200
    soup = BeautifulSoup(page.text, "html.parser")
    root = soup.select_one("[data-lazy-salary-history]")
    assert root is not None
    assert root.select_one("[data-salary-history-status]").has_attr("hidden")
    assert soup.select_one('script[src*="salary-inline-history.js"]')
    link = root.select_one("[data-load-salary-history]")["href"]
    assert parse_qs(urlsplit(link).query)["month"] == ["2026-11"]
    history = client.get(link.split("#")[0])
    assert history.status_code == 200
    detail = BeautifulSoup(history.text, "html.parser").select_one("details#labor-history")
    assert detail is not None and detail.has_attr("open")
    form = detail.select_one(".trace-filterbar")
    assert form.select_one('[name="month"]')["value"] == "2026-11"
    assert form.select_one('[name="company_id"]')["value"] == str(company.id)
    assert form.select_one('[name="employee_id"]')["value"] == str(employee.id)
    for item in detail.select("a[href*='history_page=']"):
        assert parse_qs(urlsplit(item["href"]).query)["month"] == ["2026-11"]
