from pathlib import Path
from bs4 import BeautifulSoup
from tests.test_labor_suite import web_case  # noqa: F401


def test_authenticated_quick_navigation_is_accessible(web_case):
    client, *_ = web_case
    response=client.get("/app")
    assert response.status_code==200
    page=BeautifulSoup(response.text,"html.parser")
    assert page.select_one("[data-workspace-quick]")["aria-controls"]=="workspaceQuickDialog"
    assert page.select_one("dialog#workspaceQuickDialog [data-workspace-query]")
    assert page.select_one("[data-workspace-density]")
    assert "workspace-polish-2744.js" in response.text


def test_shared_table_search_avoids_conflicting_filters():
    root=Path(__file__).resolve().parents[1]/"app/static"
    experience=(root/"experience.js").read_text()
    ui=(root/"ui-system-264.js").read_text()
    assert "tables.length === 1" in experience
    assert 'table.closest("[data-server-search]")' in ui
    assert "delete form.dataset.experienceBusy" in experience
