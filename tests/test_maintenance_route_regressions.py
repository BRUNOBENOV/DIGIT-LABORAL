from datetime import date
from sqlalchemy import select
from app.models import Company, CompanyComplianceProfile, Employee, EmployeeComplianceProfile, CompanySection, SalaryHistory
from app.main import ruc_check_digit
from tests.test_labor_suite import web_case, token


def test_active_company_form_saves_complete_profile(web_case):
    client, db, box, _, _, _ = web_case
    base = "80000519"
    result = client.post("/app/companies", data={
        "csrf_token":token(client), "company_code":"8192", "legal_name":"Empresa QA completa",
        "ruc":f"{base}-{ruc_check_digit(base)}", "owner_name":"Titular QA",
        "city":"Ciudad del Este", "department":"Alto Paraná", "work_sector":"Comercio",
        "work_location":"Casa central", "economic_activity":"Pruebas",
        "contact_name":"Contacto QA", "legal_representative_document":"1234567",
        "ips_employer_number":"123456", "mtess_employer_number":"654321",
    }, follow_redirects=False)
    assert result.status_code == 303, result.text
    company = db.scalar(select(Company).where(Company.studio_id == box["user"].studio_id, Company.company_code == 8192))
    assert company is not None, result.headers.get("location")
    assert company.owner_name == "Titular QA" and company.contact_name == "Contacto QA"
    profile = db.scalar(select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id == company.id))
    assert profile.department == "Alto Paraná" and profile.legal_representative_document == "1234567"
    assert profile.economic_activity == "Pruebas"
    assert "Empresa QA completa" in client.get("/app/companies?q=654321").text


def test_active_employee_form_preserves_legajo_section_and_profile(web_case):
    client, db, _, company, _, _ = web_case
    section = CompanySection(company_id=company.id, section_code=91, name="Sección QA")
    db.add(section)
    db.commit()
    result = client.post("/app/employees", data={
        "csrf_token":token(client), "company_id":str(company.id), "employee_code":"8261",
        "full_name":"Funcionario QA completo", "document_number":"8.765.432",
        "position":"Auxiliar", "admission_date":"2026-01-02", "birth_date":"1998-01-01",
        "base_salary":"3500000", "section_id":str(section.id), "nationality":"Paraguaya",
        "marital_status":"Soltero", "position_category":"Administrativo", "work_schedule":"Horario QA",
        "shift":"Diurno", "weekly_hours":"40", "daily_hours":"8", "ips_number":"123456",
        "salary_type":"Mensual", "ips_contributor":"on",
    }, follow_redirects=False)
    assert result.status_code == 303, result.text
    employee = db.scalar(select(Employee).where(Employee.company_id == company.id, Employee.employee_code == 8261))
    assert employee is not None, result.headers.get("location")
    assert employee.document_number == "8765432" and employee.section_id == section.id
    assert employee.birth_date == date(1998,1,1)
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee.id))
    assert profile.weekly_hours == 40 and profile.ips_number == "123456"
    assert profile.position_category == "Administrativo" and profile.work_schedule == "Horario QA"
    assert db.scalar(select(SalaryHistory).where(SalaryHistory.employee_id == employee.id)).new_salary == 3500000
    assert "Funcionario QA completo" in client.get("/app/employees?q=8.765.432").text


def test_archived_codes_are_reserved_not_available(web_case):
    client, db, _, company, employee, _ = web_case
    employee.employee_code = 8321
    employee.status = "Archivado"
    db.commit()
    result = client.get(f"/api/employees/by-code/8321?company_id={company.id}")
    assert result.status_code == 409
    assert "archivado" in result.json()["detail"]
    assert client.get(f"/api/employees/by-code/8322?company_id={company.id}").status_code == 404
    company.company_code = 8323
    company.status = "Archivada"
    db.commit()
    result = client.get("/api/companies/by-code/8323")
    assert result.status_code == 409
    assert "archivada" in result.json()["detail"]
    result = client.get(f"/api/employees/by-code/8322?company_id={company.id}")
    assert result.status_code == 409
    assert "archivada" in result.json()["detail"]


def test_duplicate_document_api_rejects_without_changing_existing_legajo(web_case):
    client, db, _, company, employee, _ = web_case
    employee.contract_type = "Contrato histórico QA"
    employee.position = "Auxiliar QA"
    db.commit()
    csrf = token(client)
    headers = {"X-CSRF-Token": csrf, "Accept": "application/json"}
    result = client.post("/api/employees", headers=headers, json={
        "company_id":company.id, "employee_code":8324, "full_name":"QA duplicado",
        "document_number":employee.document_number, "position":"Auxiliar",
        "admission_date":"2026-01-02", "base_salary":3500000})
    assert result.status_code == 409
    result = client.put(f"/api/employees/{employee.id}", headers=headers, json={"phone":"0981000000"})
    assert result.status_code == 200, result.text
    assert result.json()["contract_type"] == "Contrato histórico QA"


def test_new_employee_form_and_api_assign_one_company_sequence(web_case):
    from bs4 import BeautifulSoup
    client, db, _, company, employee, other = web_case
    employee.employee_code = 8321
    employee.status = "Archivado"
    other.employee_code = 99000
    db.commit()
    page = client.get(f"/app/employees?company_id={company.id}")
    assert page.status_code == 200
    code = BeautifulSoup(page.text, "html.parser").select_one("#employeeForm #employeeCode")
    assert code is not None and not code.has_attr("required")
    assert code["placeholder"] == "Automático"
    csrf = token(client)
    headers = {"X-CSRF-Token": csrf, "Accept": "application/json"}
    payload = {"company_id":company.id, "full_name":"Funcionario QA automático",
               "document_number":"8765432", "position":"Auxiliar",
               "admission_date":"2026-01-02", "base_salary":3500000}
    first = client.post("/api/employees", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    assert first.json()["employee_code"] == 8322
    second = client.post("/api/employees", headers=headers,
                         json={**payload,"employee_code":"","document_number":"8765433"})
    assert second.status_code == 201, second.text
    assert second.json()["employee_code"] == 8323
    duplicate = client.post("/api/employees", headers=headers, json=payload)
    assert duplicate.status_code == 409
    db.expire_all()
    assert employee.employee_code == 8321 and employee.status == "Archivado"
    assert other.employee_code == 99000
    assert db.scalar(select(Employee).where(Employee.id == first.json()["id"])).employee_code == 8322
    assert db.scalar(select(Employee).where(Employee.id == second.json()["id"])).employee_code == 8323
