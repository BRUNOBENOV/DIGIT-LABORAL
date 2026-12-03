from datetime import date
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook
from app.models import Employee, Payroll, PayrollLine
from app.approved_salary_import import salary_export_employee_eligible
from tests.test_labor_suite import web_case


def test_company_documents_include_ips_no_and_export_scope(web_case):
    client, db, _, company, worker, outsider = web_case
    worker.ips_contributor = True
    internal = Employee(company_id=company.id, full_name="Persona sin aporte", document_number="1000003",
                        admission_date=date(2020,1,1), ips_contributor=False)
    db.add(internal)
    db.flush()
    payroll = Payroll(company_id=company.id, period="2026-10", status="Cerrada")
    foreign = Payroll(company_id=outsider.company_id, period="2026-10", status="Cerrada")
    db.add_all([payroll, foreign])
    db.flush()
    for person in (worker, internal):
        db.add(PayrollLine(payroll_id=payroll.id, employee_id=person.id, base_salary=1000000,
                           gross=1000000, net=1000000))
    db.commit()
    assert salary_export_employee_eligible(worker, "REOP")
    assert not salary_export_employee_eligible(internal, "REOP")
    assert not salary_export_employee_eligible(internal, "REI")
    page = client.get(f"/app/payrolls/{payroll.id}")
    assert page.status_code == 200, page.text
    assert 'data-reop-count="1"' in page.text
    assert "2 funcionarios en documentos internos" in page.text
    assert client.get(f"/app/payrolls/{foreign.id}/documentacion.zip").status_code == 404
    response = client.get(f"/app/payrolls/{payroll.id}/documentacion.zip")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    with ZipFile(BytesIO(response.content)) as archive:
        assert len([name for name in archive.namelist() if name.startswith("recibos/")]) == 2
        assert "costo-laboral-mensual.pdf" in archive.namelist()
        workbook = load_workbook(BytesIO(archive.read("orden-pago-salarial.xlsx")), read_only=True)
        cells = [str(value) for sheet in workbook for row in sheet.values for value in row]
        assert "Persona sin aporte" in cells
        assert worker.full_name in cells
        assert outsider.full_name not in cells
        workbook.close()
    payroll.status = "Borrador"
    db.commit()
    assert client.get(f"/app/payrolls/{payroll.id}/documentacion.zip").status_code == 409
