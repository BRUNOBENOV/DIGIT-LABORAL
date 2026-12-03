from app.models import Payroll
from tests.test_labor_suite import web_case


def test_payroll_workspace_filters_summary_and_tenant_scope(web_case):
    client, db, _, company, _, outsider = web_case
    db.add_all([
        Payroll(company_id=company.id, period="2026-09", status="Cerrada",
                total_gross=1000000, total_ips_employee=90000, total_net=910000),
        Payroll(company_id=company.id, period="2026-10", status="Borrador",
                total_gross=2000000, total_ips_employee=180000, total_net=1820000),
        Payroll(company_id=outsider.company_id, period="2026-10", status="Cerrada",
                total_gross=9000000, total_ips_employee=810000, total_net=8190000),
    ])
    db.commit()
    page = client.get("/app/payrolls")
    assert page.status_code == 200, page.text
    assert 'data-payroll-summary data-count="2"' in page.text
    assert "Gs. 3.000.000" in page.text
    assert "Gs. 2.730.000" in page.text
    assert "Gs. 9.000.000" not in page.text
    filtered = client.get("/app/payrolls?period=2026-10")
    assert filtered.status_code == 200, filtered.text
    assert 'data-payroll-summary data-count="1"' in filtered.text
    assert 'name="period" value="2026-10"' in filtered.text
    assert "Gs. 2.000.000" in filtered.text
    assert "Gs. 1.000.000" not in filtered.text
    empty = client.get("/app/payrolls?period=2026-10&status=Cerrada")
    assert empty.status_code == 200
    assert 'data-payroll-summary data-count="0"' in empty.text
    assert "No se encontraron nóminas con estos filtros." in empty.text
    assert db.query(Payroll).count() == 3


def test_payroll_workspace_empty_actions(web_case):
    client, *_ = web_case
    response = client.get("/app/payrolls")
    assert response.status_code == 200, response.text
    assert "No hay liquidaciones creadas." in response.text
    assert "Crear primera nómina" in response.text
    assert "Consultar historial" in response.text
