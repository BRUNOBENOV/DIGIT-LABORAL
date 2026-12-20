from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from tests.test_labor_suite import web_case  # noqa: F401


def page_for(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return BeautifulSoup(response.text, "html.parser")


def test_home_search_and_shortcuts_share_the_chosen_month(web_case):
    client, *_ = web_case
    page = page_for(client, "/app?work_period=2025-10&work_filter=all&work_q=Empresa")
    assert len(page.select("input[name=work_period]")) == 1
    period = page.select_one('input[name=work_period][form=workFilters]')
    assert period["value"] == "2025-10"
    assert page.select_one("#workFilters [name=work_q]")["value"] == "Empresa"
    assert len(page.select("[name=work_filter]")) == 1
    shortcuts = {link.get_text(strip=True): urlsplit(link["href"]) for link in page.select(".home-quick-work a")}
    assert shortcuts["Calcular salario"].path == "/app/liquidaciones"
    assert parse_qs(shortcuts["Calcular salario"].query)["month"] == ["2025-10"]
    assert shortcuts["Ver salarios"].path == "/app/reports/liquidaciones-salarios"
    for key in ("Ver salarios", "Nóminas mensuales", "REOP mensual"):
        assert parse_qs(shortcuts[key].query)["period"] == ["2025-10"]


def test_directory_and_reop_keep_one_server_search_and_named_cells(web_case):
    client, *_ = web_case
    for url in ("/app/employees", "/app/compliance/reop-month"):
        page = page_for(client, url)
        assert len(page.select("main input[name=q]")) == 1
        table = page.select_one("[data-server-search] table[data-mobile-list]")
        assert table and table.select_one("td[data-label=Empresa]")
        assert not table.select("td:not([colspan]):not([data-label])")
        assert "Empresa ajena" not in table.get_text()


def test_report_categories_map_to_the_visible_groups(web_case):
    client, *_ = web_case
    page = page_for(client, "/app/reports")
    groups = {group["data-report-group"]: group.h2.get_text(strip=True)
              for group in page.select("#reportsCatalog [data-report-group]")}
    options = {opt["value"]: opt.get_text(strip=True)
               for opt in page.select("#reportCategory option") if opt["value"]}
    assert options and options == groups
    assert page.select_one("#reportSearchClear[hidden]")
