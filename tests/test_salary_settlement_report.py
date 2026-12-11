from __future__ import annotations

import io
import json
import re
import uuid

from pypdf import PdfReader

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import hash_password
from app.config import settings
from app.database import SessionLocal
from app.main import app
from app.models import (
    AuditLog, BranchComplianceProfile, CalculationRecord, Company, CompanyComplianceProfile,
    Employee, EmployeeComplianceProfile, IntegrationBatch, Studio, User, UserSecurity,
)


def _login(client: TestClient, email: str = "admin@digitlaboral.com.py", password: str | None = None) -> None:
    page = client.get("/login")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert page.status_code == 200 and match
    response = client.post(
        "/login",
        data={
            "email": email,
            "password": password or settings.demo_admin_password,
            "csrf_token": match.group(1),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def _create_salary_record(*, company_id: int | None = None, employee_id: int | None = None):
    marker = f"salary-report-{uuid.uuid4().hex[:12]}"
    with SessionLocal() as db:
        company = db.get(Company, company_id) if company_id else db.scalar(select(Company).order_by(Company.id))
        assert company is not None
        employee = db.get(Employee, employee_id) if employee_id else db.scalar(
            select(Employee).where(Employee.company_id == company.id).order_by(Employee.id)
        )
        assert employee is not None and employee.company_id == company.id
        result = {
            "kind": "salary",
            "title": "Liquidación de salario",
            "engine_version": "test",
            "identity": {
                "employer": company.legal_name,
                "ruc": company.ruc,
                "employee": employee.full_name,
                "ci": employee.document_number,
                "position": employee.position or "Auxiliar",
                "payment_method": "Transferencia",
            },
            "issued_date": "29/10/2026",
            "period": "2026-10",
            "earnings": [
                {"label": "Salario base", "amount": 2500000, "formula": "Base mensual", "legal": ""},
                {"label": "Horas extraordinarias", "amount": 200000, "formula": "Según horas registradas", "legal": "Art. 234"},
            ],
            "deductions": [
                {"label": "Aporte IPS trabajador", "amount": 243000, "formula": "Base de aporte revisada", "legal": ""},
            ],
            "gross": 2700000,
            "discounts": 243000,
            "net": 2457000,
            "net_label": "Neto a percibir",
            "warnings": [],
            "notes": marker,
            "partial": False,
        }
        item = CalculationRecord(
            company_id=company.id,
            employee_id=employee.id,
            calculation_type="suite_salary",
            reference_period="2026-10",
            input_json=json.dumps({"kind": "salary", **result["identity"], "month": "2026-10"}, ensure_ascii=False),
            result_json=json.dumps(result, ensure_ascii=False),
            amount=2457000,
            status="Aprobado",
            source="Centro laboral",
            notes=marker,
            created_by="test-salary-report",
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item.id, company.id, employee.id, marker


def _assert_receipt_branding_without_qr(pdf_bytes, record_id):
    import fitz
    from app.vacation_receipt import company_logo
    with SessionLocal() as db:
        record = db.get(CalculationRecord, record_id)
        logo = company_logo(db.get(Company, record.company_id))
    reader = PdfReader(io.BytesIO(pdf_bytes))
    expected = 2 if logo else 1
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        for pdf_page, page in zip(reader.pages, doc):
            assert len(pdf_page.images) == expected
            if logo:
                # A separate corporate image must appear inside the header,
                # rather than being mistaken for a QR in the signature area.
                images = page.get_image_info()
                assert any(8 <= im["bbox"][1] < 49 and im["bbox"][3] <= 50
                           and im["bbox"][0] >= 19 and im["bbox"][2] <= 139
                           for im in images)
            assert not page.get_links()


def _verify_reop_profiles(company_id: int, employee_id: int, patronal_number: str) -> None:
    with SessionLocal() as db:
        company = db.get(Company, company_id)
        employee = db.get(Employee, employee_id)
        assert company is not None and employee is not None
        company.mtess_employer_number = patronal_number

        company_profile = db.scalar(
            select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id == company_id)
        )
        if not company_profile:
            company_profile = CompanyComplianceProfile(company_id=company_id)
            db.add(company_profile)
        company_profile.department = "Alto Paraná"
        company_profile.district = "Ciudad del Este"
        company_profile.locality = "Ciudad del Este"
        company_profile.economic_activity = "Servicios profesionales"
        company_profile.reop_status = "Verificado"

        employee_profile = db.scalar(
            select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee_id)
        )
        if not employee_profile:
            employee_profile = EmployeeComplianceProfile(employee_id=employee_id)
            db.add(employee_profile)
        employee_profile.sex = "Masculino"
        employee_profile.nationality = "Paraguaya"
        employee_profile.marital_status = "Soltero"
        employee_profile.occupation_code = "OCUP-TEST"
        employee_profile.reop_status = "Verificado"

        if employee.branch_id:
            branch_profile = db.scalar(
                select(BranchComplianceProfile).where(BranchComplianceProfile.branch_id == employee.branch_id)
            )
            if not branch_profile:
                branch_profile = BranchComplianceProfile(branch_id=employee.branch_id)
                db.add(branch_profile)
            branch_profile.mtess_employer_number = patronal_number
            branch_profile.department = "Alto Paraná"
            branch_profile.district = "Ciudad del Este"
            branch_profile.locality = "Ciudad del Este"
            branch_profile.economic_activity = "Servicios profesionales"
            branch_profile.reop_status = "Verificado"
        db.commit()


def test_existing_report_center_entry_opens_enhanced_salary_report_without_duplicate_navigation():
    with TestClient(app) as client:
        _login(client)
        catalog = client.get("/app/reports")
        assert catalog.status_code == 200, catalog.text[:300]
        assert 'href="/app/reports/liquidacion-salario"' in catalog.text
        assert "Liquidación de Salarios" in catalog.text
        assert catalog.text.count("Liquidación de Salarios") == 1
        assert "INFORME DEDICADO" not in catalog.text
        assert 'href="/app/reports/liquidaciones-salarios"' not in catalog.text

        legacy_entry = client.get(
            "/app/reports/liquidacion-salario?period=2026-10",
            follow_redirects=False,
        )
        assert legacy_entry.status_code == 303
        assert legacy_entry.headers["location"] == "/app/reports/liquidaciones-salarios?period=2026-10"


def test_salary_liquidation_report_shows_saved_records_and_filters():
    with TestClient(app) as client:
        _login(client)
        record_id, company_id, employee_id, marker = _create_salary_record()
        response = client.get(
            "/app/reports/liquidaciones-salarios",
            params={"company_id": company_id, "employee_id": employee_id, "period": "2026-10", "q": marker},
        )
        assert response.status_code == 200, response.text[:300]
        assert f"/app/reports/liquidaciones-salarios/{record_id}" in response.text
        assert "Liquidación de Salarios" in response.text
        assert "Salario bruto registrado" in response.text
        assert "Gs. 2.700.000" in response.text
        assert "Gs. 2.457.000" not in response.text
        assert "origen: módulo cálculo" in response.text.lower()


def test_ver_from_salary_traceability_opens_own_liquidation_not_work_certificate():
    with TestClient(app) as client:
        _login(client)
        record_id, company_id, employee_id, _ = _create_salary_record()
        url = f"/app/reports/liquidaciones-salarios/{record_id}"
        for origin in ("Centro laboral", "Importación Excel REOP"):
            with SessionLocal() as db:
                record = db.get(CalculationRecord, record_id)
                record.source = origin
                record.status = "Borrador" if origin == "Importación Excel REOP" else "Aprobado"
                db.commit()
            history = client.get("/app/liquidaciones", params={
                "tipo": "salary", "company_id": company_id,
                "employee_id": employee_id,
            })
            assert history.status_code == 200, history.text[:400]
            assert f'href="{url}"' in history.text
            assert f'href="/app/calculations/{record_id}/certificate"' not in history.text
            old_ver = client.get(f"/app/calculations/{record_id}/certificate",
                                 follow_redirects=False)
            assert old_ver.status_code == 303
            assert old_ver.headers["location"] == url
            receipt = client.get(url)
            assert receipt.status_code == 200
            assert "Liquidación de Salarios" in receipt.text
            assert 'id="salary-mtess-pdf"' in receipt.text


def test_report_list_hides_approved_superseded_original_but_preserves_audit_link():
    original_id, company_id, employee_id, marker = _create_salary_record()
    with SessionLocal() as db:
        original = db.get(CalculationRecord, original_id)
        amended = json.loads(original.input_json)
        amended["rectifies_record_id"] = str(original.id)
        revision = CalculationRecord(
            company_id=company_id, employee_id=employee_id,
            calculation_type="suite_salary", reference_period="2026-10",
            input_json=json.dumps(amended, ensure_ascii=False),
            result_json=original.result_json, amount=original.amount,
            status="Aprobado", source="Centro laboral",
            notes=marker, created_by="test-salary-report",
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        revision_id = revision.id

    with TestClient(app) as client:
        _login(client)
        route = "/app/reports/liquidaciones-salarios"
        params = {"company_id": company_id, "employee_id": employee_id,
                  "period": "2026-10", "q": marker}
        normal = client.get(route, params=params)
        assert normal.status_code == 200
        assert f'href="{route}/{revision_id}"' in normal.text
        assert f'href="{route}/{original_id}"' not in normal.text
        assert "Ver versiones anteriores" in normal.text

        full = client.get(route, params={**params, "history_all": "1"})
        assert full.status_code == 200
        assert f'href="{route}/{original_id}"' in full.text
        assert f'href="{route}/{revision_id}"' in full.text
        # El historial se consulta, pero el original nunca se elimina.
        assert client.get(f"{route}/{original_id}").status_code == 200


def test_salary_liquidation_detail_pdf_history_and_reprint_audit():
    with TestClient(app) as client:
        _login(client)
        record_id, company_id, employee_id, marker = _create_salary_record()
        detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        assert detail.status_code == 200, detail.text[:300]
        assert "Liquidación" in detail.text
        assert 'id="salary-mtess-pdf"' in detail.text
        assert "No es un formulario oficial" in detail.text
        # No se deben utilizar URL blob: (bloqueadas por el CSP default-src self).
        assert f'src="/app/reports/liquidaciones-salarios/{record_id}/pdf?vista=1' in detail.text
        assert "createObjectURL" not in detail.text
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(detail.text, "html.parser")
        metrics = soup.select_one(".salary-slip-metrics")
        assert metrics and "2.700.000" in metrics.get_text() and "243.000" in metrics.get_text() and "2.457.000" in metrics.get_text()
        viewer = soup.select_one("#salary-mtess-pdf")
        reop = soup.select_one("details#salary-slip-reop")
        assert viewer and reop and not reop.has_attr("open")
        assert detail.text.index('id="salary-mtess-pdf"') < detail.text.index('id="salary-slip-reop"')
        assert reop.select_one('a[href*="/app/compliance/salary-import"]')
        assert soup.select_one('form[action$="/reop/prepare"]')
        assert soup.select_one('form[action$="/datos-recibo"]')
        assert soup.select_one('form[action$="/reimprimir"]')
        assert soup.select_one('details.salary-slip-more form[action$="/delete"]')
        assert soup.select_one('details.salary-slip-history')

        with SessionLocal() as db:
            audit_before = list(db.scalars(select(AuditLog.id).where(
                AuditLog.entity == "liquidacion_salario",
                AuditLog.entity_id == str(record_id),
            )))
        preview = client.get(f"/app/reports/liquidaciones-salarios/{record_id}/pdf?vista=1")
        assert preview.status_code == 200
        assert preview.headers["content-type"].startswith("application/pdf")
        assert preview.headers["content-disposition"].startswith("inline;")
        assert preview.content.startswith(b"%PDF")
        with SessionLocal() as db:
            audit_after = list(db.scalars(select(AuditLog.id).where(
                AuditLog.entity == "liquidacion_salario",
                AuditLog.entity_id == str(record_id),
            )))
        assert audit_after == audit_before  # Una vista previa NO es descarga o reimpresión.

        pdf = client.get(f"/app/reports/liquidaciones-salarios/{record_id}/pdf")
        assert pdf.headers["content-disposition"].startswith("attachment;")
        assert pdf.status_code == 200
        assert pdf.headers["content-type"].startswith("application/pdf")
        assert pdf.content.startswith(b"%PDF")
        receipt = PdfReader(io.BytesIO(pdf.content))
        assert len(receipt.pages) == 2  # Cada copia contiene el detalle de conceptos.
        first, duplicate = (page.extract_text() for page in receipt.pages[:2])
        for text in (first, duplicate):
            assert f"DL-LS-{record_id:06d}" in text
            assert "DIGIT-LABORAL" in text
            assert "LIQUIDACIÓN DE SALARIO" in text
            assert "2.700.000" in text
            assert "243.000" in text
            assert "2.457.000" in text
            assert "FIRMA DEL EMPLEADOR" in text
            assert "Fecha efectiva de pago:" not in text  # No inventar fecha real de pago.
        assert "ORIGINAL" in first
        assert "DUPLICADO" in duplicate
        assert "MINISTERIO DE TRABAJO" in first
        assert "Horas extraordinarias" in first and "Horas extraordinarias" in duplicate
        _assert_receipt_branding_without_qr(pdf.content, record_id)

        token = re.search(r'name="csrf_token" value="([^"]+)"', detail.text)
        assert token
        printed = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/reimprimir",
            data={"csrf_token": token.group(1)},
            follow_redirects=False,
        )
        assert printed.status_code == 303
        assert printed.headers["location"].endswith(f"/app/reports/liquidaciones-salarios/{record_id}?imprimir=1")

        with SessionLocal() as db:
            events = list(db.scalars(select(AuditLog).where(
                AuditLog.entity == "liquidacion_salario",
                AuditLog.entity_id == str(record_id),
                AuditLog.action.in_(("reimpresion_pdf_liquidacion_salario", "reimpresion_liquidacion_salario")),
            )))
            assert len(events) >= 2


def test_cancelled_salary_download_is_clearly_archival_not_blocked():
    with TestClient(app) as client:
        _login(client)
        record_id, _, _, _ = _create_salary_record()
        with SessionLocal() as db:
            record = db.get(CalculationRecord, record_id)
            record.status = "Anulado"
            db.commit()
        route = f"/app/reports/liquidaciones-salarios/{record_id}"
        response = client.get(route)
        assert response.status_code == 200
        assert "Descargar copia histórica" in response.text
        assert "ANULADO · COPIA HISTÓRICA" in response.text
        pdf = client.get(route + "/pdf")
        assert pdf.status_code == 200, pdf.text[:150] if not pdf.content.startswith(b"%PDF") else ""
        reader = PdfReader(io.BytesIO(pdf.content))
        assert len(reader.pages) == 2  # Original y duplicado con todos los conceptos.
        for page_number, page in enumerate(reader.pages):
            extracted = page.extract_text()
            assert "ANULADO" in extracted
            assert "DIGIT-LABORAL" in extracted
            assert f"DL-LS-{record_id:06d}" in extracted
        _assert_receipt_branding_without_qr(pdf.content, record_id)
        token = re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)
        assert client.post(route + "/reimprimir", data={"csrf_token": token}).status_code == 409
        assert client.post(route + "/datos-recibo", data={
            "csrf_token": token,
            "period_start": "2026-10-01", "period_end": "2026-10-31",
            "days_worked": "21", "hours_worked": "168", "payment_method": "Efectivo",
        }).status_code == 409


def test_salary_receipt_supplement_is_audited_without_mutating_calculation():
    from app.models import SalaryImportDetail
    from app.salary_report_service import build_salary_report_model
    from app.reop_salary_service import build_reop_salary_payload

    with TestClient(app) as client:
        _login(client)
        record_id, company_id, employee_id, _ = _create_salary_record()
        with SessionLocal() as db:
            record = db.get(CalculationRecord, record_id)
            original = (record.input_json, record.result_json, record.amount)
        detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', detail.text).group(1)
        response = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/datos-recibo",
            data={
                "csrf_token": csrf, "period_start": "2026-10-01",
                "period_end": "2026-10-31", "days_worked": "21",
                "hours_worked": "168", "payment_method": "Transferencia",
                "payment_date": "2026-11-04", "pieces_or_tasks": "0",
            }, follow_redirects=False,
        )
        assert response.status_code == 303, response.text[:250]
        assert "datos_guardados=1" in response.headers["location"]
        with SessionLocal() as db:
            record = db.get(CalculationRecord, record_id)
            assert (record.input_json, record.result_json, record.amount) == original
            extra = db.scalar(select(SalaryImportDetail).where(
                SalaryImportDetail.calculation_record_id == record_id
            ))
            assert extra is not None
            assert extra.payment_date.isoformat() == "2026-11-04"
            assert extra.pieces_or_tasks == 0
            model = build_salary_report_model(
                db, record, db.get(Company, company_id), db.get(Employee, employee_id)
            )
            assert model["days_worked_display"] == "21"
            assert model["hours_worked_display"] == "168"
            assert model["payment_date_display"] == "04/11/2026"
            assert model["pieces_or_tasks_display"] == "0"
            payload = build_reop_salary_payload(
                db, record, db.get(Company, company_id), db.get(Employee, employee_id), model
            )
            assert payload["payment_date"] == "2026-11-04"
            assert payload["pieces_or_tasks"] == "0"
        pdf = client.get(f"/app/reports/liquidaciones-salarios/{record_id}/pdf")
        assert pdf.status_code == 200
        contents = PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
        assert "04/11/2026" in contents
        assert "168" in contents


def test_receipt_uses_real_attendance_and_payment_dates_without_modifying_snapshot():
    from app.salary_report_service import build_salary_report_model, build_salary_report_pdf

    record_id, company_id, employee_id, _ = _create_salary_record()
    with SessionLocal() as db:
        item = db.get(CalculationRecord, record_id)
        inputs = json.loads(item.input_json)
        inputs.update(days_paid="30", days_worked="21", hours_worked="168",
                      period_start="2026-10-01", period_end="2026-10-31",
                      payment_date="2026-11-04", pieces_or_tasks="0")
        item.input_json = json.dumps(inputs)
        db.commit()
        original_input, original_result = item.input_json, item.result_json
        company = db.get(Company, company_id)
        employee = db.get(Employee, employee_id)
        model = build_salary_report_model(db, item, company, employee)
        assert model["period_from_display"] == "01/10/2026"
        assert model["period_to_display"] == "31/10/2026"
        assert model["days_worked_display"] == "30"
        assert model["actual_days_worked_display"] == "21"
        from app.reop_salary_service import build_reop_salary_payload
        payload = build_reop_salary_payload(db, item, company, employee, model)
        assert payload["days_worked"] == "30"
        assert payload["effective_days_worked"] == "21"
        assert payload["hours_worked"] == "168"
        assert model["hours_worked_display"] == "168"
        assert model["payment_date_display"] == "04/11/2026"
        assert model["pieces_or_tasks_display"] == "0"
        assert model["code"] == f"DL-LS-{record_id:06d}"
        pdf = PdfReader(io.BytesIO(build_salary_report_pdf(model)))
        extracted = pdf.pages[0].extract_text()
        assert "30" in extracted and "168" in extracted
        assert "04/11/2026" in extracted
        db.refresh(item)
        assert (item.input_json, item.result_json) == (original_input, original_result)


def test_reop_salary_handoff_validation_submission_and_official_receipt_archive():
    with TestClient(app) as client:
        _login(client)
        record_id, company_id, employee_id, _marker = _create_salary_record()
        _verify_reop_profiles(company_id, employee_id, "MTESS-TEST-01")

        detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        assert detail.status_code == 200, detail.text[:300]
        token = re.search(r'name="csrf_token" value="([^"]+)"', detail.text)
        assert token

        prepared = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/reop/prepare",
            data={
                "csrf_token": token.group(1),
                "payment_date": "2026-10-31",
                "payment_method": "Transferencia",
                "days_worked": "30",
                "hours_worked": "240",
                "pieces_or_tasks": "No aplica",
            },
            follow_redirects=False,
        )
        assert prepared.status_code == 303, prepared.text[:300]
        assert "reop_batch=" in prepared.headers["location"]
        batch_match = re.search(r"reop_batch=(\d+)", prepared.headers["location"])
        assert batch_match
        batch_id = int(batch_match.group(1))

        with SessionLocal() as db:
            batch = db.get(IntegrationBatch, batch_id)
            assert batch is not None
            assert batch.authority == "REOP"
            assert batch.calculation_record_id == record_id
            assert batch.status == "Generado"
            assert batch.file_sha256 and len(batch.file_sha256) == 64
            assert batch.file_bytes and batch.file_bytes.startswith(b"PK")
            assert '"integration_mode":"manual_assisted"' in batch.payload_json
            assert batch.error_message == ""

        validated = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/reop/{batch_id}/validate",
            data={"csrf_token": token.group(1)},
            follow_redirects=False,
        )
        assert validated.status_code == 303
        with SessionLocal() as db:
            batch = db.get(IntegrationBatch, batch_id)
            assert batch is not None and batch.status == "Validado"
            assert batch.approved_by == "admin@digitlaboral.com.py"

        submitted = client.post(
            f"/app/compliance/batches/{batch_id}/receipt",
            data={
                "csrf_token": token.group(1),
                "status": "Presentado",
                "external_reference": "REOP-TEST-123",
            },
            follow_redirects=False,
        )
        assert submitted.status_code == 303
        assert f"/app/reports/liquidaciones-salarios/{record_id}" in submitted.headers["location"]

        fake_pdf = b"%PDF-1.4\nSynthetic test receipt fixture\n%%EOF"
        accepted = client.post(
            f"/app/compliance/batches/{batch_id}/receipt",
            data={
                "csrf_token": token.group(1),
                "status": "Aceptado",
                "external_reference": "REOP-TEST-123",
            },
            files={"receipt": ("reop-test.pdf", fake_pdf, "application/pdf")},
            follow_redirects=False,
        )
        assert accepted.status_code == 303
        with SessionLocal() as db:
            batch = db.get(IntegrationBatch, batch_id)
            assert batch is not None and batch.status == "Aceptado"
            assert bytes(batch.receipt_bytes or b"") == fake_pdf
            assert batch.external_reference == "REOP-TEST-123"
        final_detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        assert final_detail.status_code == 200
        assert "Intentos y comprobantes" in final_detail.text
        assert "REOP-TEST-123" in final_detail.text
        assert "no se verifica automáticamente" in final_detail.text.lower()
        assert f"/app/compliance/batches/{batch_id}/receipt" in final_detail.text


def test_reop_salary_handoff_blocks_validation_when_required_data_is_missing():
    with TestClient(app) as client:
        _login(client)
        record_id, company_id, _employee_id, _marker = _create_salary_record()
        _verify_reop_profiles(company_id, _employee_id, "MTESS-TEST-02")

        detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        token = re.search(r'name="csrf_token" value="([^"]+)"', detail.text)
        assert token
        prepared = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/reop/prepare",
            data={
                "csrf_token": token.group(1),
                "payment_date": "",
                "payment_method": "",
                "days_worked": "",
                "hours_worked": "",
                "pieces_or_tasks": "",
            },
            follow_redirects=False,
        )
        assert prepared.status_code == 303
        match = re.search(r"reop_batch=(\d+)", prepared.headers["location"])
        assert match
        batch_id = int(match.group(1))
        with SessionLocal() as db:
            batch = db.get(IntegrationBatch, batch_id)
            assert batch is not None and batch.status == "Generado"
            assert "Fecha de pago" in batch.error_message
            assert "Cantidad de horas trabajadas" in batch.error_message
        validation = client.post(
            f"/app/reports/liquidaciones-salarios/{record_id}/reop/{batch_id}/validate",
            data={"csrf_token": token.group(1)},
            follow_redirects=False,
        )
        assert validation.status_code == 303
        assert "reop_validation_error=1" in validation.headers["location"]
        with SessionLocal() as db:
            batch = db.get(IntegrationBatch, batch_id)
            assert batch is not None and batch.status == "Generado"
            assert "Cantidad de días trabajados" in batch.error_message


def test_company_user_cannot_open_another_company_salary_receipt():
    with SessionLocal() as db:
        studio = db.scalar(select(Studio).order_by(Studio.id))
        assert studio is not None
        own_company = db.scalar(select(Company).where(Company.studio_id == studio.id).order_by(Company.id))
        assert own_company is not None
        own_employee = db.scalar(select(Employee).where(Employee.company_id == own_company.id).order_by(Employee.id))
        assert own_employee is not None
        other_company = Company(
            studio_id=studio.id,
            legal_name=f"Empresa ajena {uuid.uuid4().hex[:6]}",
            ruc=f"99{uuid.uuid4().int % 10**7:07d}-{uuid.uuid4().int % 10}",
            address="Dirección de prueba",
            city="Ciudad del Este",
        )
        db.add(other_company)
        db.flush()
        other_employee = Employee(
            company_id=other_company.id,
            full_name="Funcionario de otra empresa",
            document_number=f"TEST-{uuid.uuid4().hex[:10]}",
            position="Auxiliar",
        )
        db.add(other_employee)
        db.flush()
        user = User(
            studio_id=studio.id,
            company_id=own_company.id,
            full_name="Usuario de empresa - informe salarial",
            email=f"salary-report-company-{uuid.uuid4().hex[:10]}@persona.test",
            password_hash=hash_password("Company-Salary-2026!"),
            role="empresa",
            active=True,
            must_change_password=False,
        )
        db.add(user)
        db.flush()
        db.add(UserSecurity(user_id=user.id))
        db.commit()
        other_company_id, other_employee_id = other_company.id, other_employee.id
        user_email = user.email

    record_id, _, _, _ = _create_salary_record(company_id=other_company_id, employee_id=other_employee_id)
    with TestClient(app) as client:
        _login(client, user_email, "Company-Salary-2026!")
        response = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        assert response.status_code == 404
        listing = client.get(
            "/app/reports/liquidaciones-salarios",
            params={"company_id": other_company_id, "employee_id": other_employee_id},
        )
        assert listing.status_code == 404
        denied = client.get("/app/reports/liquidaciones-salarios/recibos.zip",
            params={"company_id":other_company_id,"period":"2026-10"})
        assert denied.status_code == 404


def test_receipt_refreshes_corrected_company_ruc_without_changing_saved_calculation():
    from app.salary_report_service import build_salary_report_model
    record_id, company_id, employee_id, _ = _create_salary_record()
    with SessionLocal() as db:
        record = db.get(CalculationRecord, record_id)
        company = db.get(Company, company_id)
        old_ruc = company.ruc
        original = (record.input_json, record.result_json, record.amount)
        new_ruc = "89987654-3" if old_ruc != "89987654-3" else "89987655-1"
        company.ruc = new_ruc
        db.commit()
    try:
        with TestClient(app) as client:
            _login(client)
            url = f"/app/reports/liquidaciones-salarios/{record_id}/pdf"
            for suffix in ("?vista=1", ""):
                response = client.get(url + suffix)
                assert response.status_code == 200
                pages = PdfReader(io.BytesIO(response.content)).pages
                for page in pages[:2]:
                    extracted = page.extract_text()
                    assert new_ruc in extracted
                    assert "2.700.000" in extracted and "243.000" in extracted and "2.457.000" in extracted
            with SessionLocal() as db:
                record = db.get(CalculationRecord, record_id)
                assert (record.input_json, record.result_json, record.amount) == original
                model = build_salary_report_model(db, record, db.get(Company, company_id), db.get(Employee, employee_id))
                assert model["employer_ruc"] == new_ruc
                assert model["original_employer_ruc"] == old_ruc
                events = list(db.scalars(select(AuditLog).where(AuditLog.entity == "liquidacion_salario",
                    AuditLog.entity_id == str(record_id), AuditLog.action == "reimpresion_pdf_liquidacion_salario")))
                assert any(new_ruc in event.detail and old_ruc in event.detail for event in events)
                record.status = "Anulado"
                db.commit()
            archived = client.get(url)
            assert archived.status_code == 200
            text = PdfReader(io.BytesIO(archived.content)).pages[0].extract_text()
            assert old_ruc in text and "ANULADO" in text
    finally:
        with SessionLocal() as db:
            db.get(Company, company_id).ruc = old_ruc
            db.commit()


def test_salary_receipt_issue_datetime_is_distinct_from_payment_date():
    from datetime import UTC, datetime
    from app.salary_report_service import _receipt_issue_datetime, build_salary_report_model, build_salary_report_pdf
    import fitz

    instant = datetime(2026, 12, 5, 13, 41, tzinfo=UTC)
    assert _receipt_issue_datetime(instant) == "2026-12-05 10:41"
    assert _receipt_issue_datetime(instant.replace(tzinfo=None)) == "2026-12-05 10:41"
    record_id, company_id, employee_id, _ = _create_salary_record()
    with SessionLocal() as db:
        item = db.get(CalculationRecord, record_id)
        item.created_at = instant
        company, worker = db.get(Company, company_id), db.get(Employee, employee_id)
        model = build_salary_report_model(db, item, company, worker)
        assert model["issued_datetime_display"] == "2026-12-05 10:41"
        assert model["payment_date_display"] == "No registrada"
        for payment in ("No registrada", "04/12/2026"):
            with fitz.open(stream=build_salary_report_pdf({**model, "payment_date_display":payment}),filetype="pdf") as doc:
                for page in (doc[0],doc[1]):
                    assert "2026-12-05 10:41" in page.get_text(clip=fitz.Rect(319,222,439,244))
                    assert "FECHA DE EMISIÓN" in page.get_text()
                    if payment == "No registrada":
                        assert "Fecha efectiva de pago:" not in page.get_text()
                    else:
                        assert "Fecha efectiva de pago: "+payment in page.get_text()
                    text=page.get_text()
                    assert "2.700.000" in text and "243.000" in text and "2.457.000" in text
        db.rollback()


def test_payroll_receipt_issue_uses_saved_close_or_creation_datetime():
    from datetime import UTC, datetime
    from types import SimpleNamespace as N
    from app.salary_report_service import build_payroll_salary_report_model
    payroll = N(id=12, period="2026-11", status="Cerrada",
                created_at=datetime(2026,12,1,13,0,tzinfo=UTC),
                closed_at=datetime(2026,12,5,13,41,tzinfo=UTC))
    result = {"identity":{"employer":"Empresa","ruc":"123-4","employee":"Persona","ci":"123"},
              "earnings":[],"deductions":[],"gross":0,"discounts":0,"net":0}
    model=build_payroll_salary_report_model(payroll,N(id=1),None,result)
    assert model["issued_datetime_display"]=="2026-12-05 10:41"
    assert model["payment_date_display"]=="No registrada"
    assert model["company_logo"]==""
    assert model["mtess_employer_number"]==""
    payroll.closed_at=None
    assert build_payroll_salary_report_model(payroll,N(id=1),None,result)["issued_datetime_display"]=="2026-12-01 10:00"


def test_receipt_total_hours_preserves_exact_overtime_and_imported_columns():
    from types import SimpleNamespace
    from app.salary_report_service import _salary_receipt_hours, _receipt_worked_hours
    item = SimpleNamespace(source="Centro laboral")
    ordinary = {"hours_worked": "200"}
    earned = [{"label":"Horas extraordinarias diurnas (mínimo 50 %)","amount":211458}]
    assert _salary_receipt_hours(item, {"day_extra_hours":"6.76665","night_premium_hours":"8",
        "holiday_hours":"8"}, ordinary, earned) == ("207",False)
    assert _salary_receipt_hours(item, {"day_extra_hours":"6.76665","night_extra_hours":"1.25"},
        ordinary, earned) == ("208",False)
    assert _salary_receipt_hours(item, {"overtime_manual_type":"day","overtime_manual_hours":"6.76665"},
        ordinary, earned) == ("207",False)
    item.source = "Importación Excel REOP"
    assert _salary_receipt_hours(item, {"extra_hours":"7"},ordinary,earned) == ("207",False)
    assert _salary_receipt_hours(item, {"extra_hours":"7"},
        {"hours_worked":"207","hours_worked_basis":"total"},earned) == ("207",False)
    assert _salary_receipt_hours(item, {},ordinary,earned) == ("200",True)
    assert _receipt_worked_hours(None,["7"],overtime_paid=True) == ("No registrado",True)
    assert _receipt_worked_hours("200",["NaN"],overtime_paid=True) == ("Revisar",True)
    assert _receipt_worked_hours("200",["6.499999"]) == ("206",False)
    assert _receipt_worked_hours("200",["6.500000"]) == ("207",False)
    assert _receipt_worked_hours("200",["0.25","0.25"]) == ("201",False)
    assert _receipt_worked_hours("200.4",["0.4"]) == ("201",False)
    assert _receipt_worked_hours("206.76665",["7"],already_total=True) == ("207",False)


def test_receipt_pdf_total_hours_both_copies_without_recalculation():
    import fitz
    from app.salary_report_service import build_salary_report_model, build_salary_report_pdf
    record_id, company_id, employee_id, _ = _create_salary_record()
    with SessionLocal() as db:
        item = db.get(CalculationRecord,record_id)
        inputs = json.loads(item.input_json)
        inputs.update(hours_worked="200",day_extra_hours="6.76665")
        item.input_json=json.dumps(inputs)
        original=(item.input_json,item.result_json,item.amount)
        model=build_salary_report_model(db,item,db.get(Company,company_id),db.get(Employee,employee_id))
        assert model["hours_worked_display"]=="207"
        assert not model["overtime_hours_pending"]
        with fitz.open(stream=build_salary_report_pdf(model),filetype="pdf") as doc:
            assert len(doc)==2
            for page in doc:
                assert page.get_text(clip=fitz.Rect(106,253,192,303)).strip()=="207"
                assert "2.457.000" in page.get_text()
        assert (item.input_json,item.result_json,item.amount)==original
        db.rollback()


def test_monthly_company_receipts_zip_includes_all_operational_records_without_recalculation():
    import zipfile
    marker = uuid.uuid4().hex[:10]
    with SessionLocal() as db:
        studio = db.scalar(select(Studio).order_by(Studio.id))
        company = Company(studio_id=studio.id, legal_name="Empresa ZIP "+marker,
            ruc=f"98{uuid.uuid4().int % 10**7:07d}-0", address="Prueba", city="Ciudad del Este")
        db.add(company); db.flush()
        employees = [Employee(company_id=company.id, full_name=name,
            document_number=f"ZIP-{marker}-{i}", position="Auxiliar", ips_contributor=bool(i))
            for i,name in enumerate(("Ana María ZIP","Pedro ZIP","Eliminado ZIP","Otro mes ZIP","Rectificado ZIP"))]
        db.add_all(employees); db.flush()
        company_id, employee_ids = company.id, [e.id for e in employees]
        db.commit()
    ids = [_create_salary_record(company_id=company_id, employee_id=eid)[0] for eid in employee_ids]
    with SessionLocal() as db:
        db.get(CalculationRecord,ids[0]).status="Borrador"
        db.get(CalculationRecord,ids[2]).status="Anulado"
        db.get(CalculationRecord,ids[3]).reference_period="2026-09"
        db.get(CalculationRecord,ids[4]).status="Rectificado"
        db.commit()
        before={i:(db.get(CalculationRecord,i).input_json,db.get(CalculationRecord,i).result_json,
            db.get(CalculationRecord,i).amount,db.get(CalculationRecord,i).status) for i in ids}
    url="/app/reports/liquidaciones-salarios"
    params={"company_id":company_id,"period":"2026-10"}
    with TestClient(app) as client:
        _login(client)
        listing=client.get(url,params={**params,"page_size":1})
        assert listing.status_code==200
        assert "Descargar recibos del mes (ZIP)" in listing.text
        response=client.get(url+"/recibos.zip",params=params)
        assert response.status_code==200,response.text[:200]
        assert response.headers["content-type"]=="application/zip"
        assert f'Liquidaciones-Empresa-ZIP-{marker}-2026-10.zip' in response.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            names=bundle.namelist()
            assert names==[f"Ana-Maria-ZIP-DL-LS-{ids[0]:06d}.pdf",f"Pedro-ZIP-DL-LS-{ids[1]:06d}.pdf"]
            for name,record_id in zip(names,ids[:2]):
                pages=PdfReader(io.BytesIO(bundle.read(name))).pages
                assert len(pages)==2
                for page in pages:
                    text=page.extract_text()
                    assert f"DL-LS-{record_id:06d}" in text and "2.457.000" in text
                assert "ORIGINAL" in pages[0].extract_text()
                assert "DUPLICADO" in pages[1].extract_text()
        assert client.get(url+"/recibos.zip",params={**params,"period":"2026-13"}).status_code==422
        assert client.get(url+"/recibos.zip",params={**params,"period":"2025-01"}).status_code==404
    with SessionLocal() as db:
        assert {i:(db.get(CalculationRecord,i).input_json,db.get(CalculationRecord,i).result_json,
            db.get(CalculationRecord,i).amount,db.get(CalculationRecord,i).status) for i in ids}==before
        assert db.scalar(select(AuditLog.id).where(AuditLog.entity=="liquidacion_salario_empresa",
            AuditLog.entity_id==str(company_id),AuditLog.action=="descargar_zip"))


def test_mtess_paid_days_mapping_preserves_legacy_and_jornaleros():
    from app.salary_reop_days import declared_days
    attendance={"days_worked":"25"}
    assert declared_days({"pay_basis":"monthly","days_paid":"30"},attendance)==30
    assert declared_days({"pay_basis":"monthly","days_paid":"29"},attendance)==29
    assert declared_days({"pay_basis":"monthly","days_paid":"28"},attendance)==28
    assert declared_days({"pay_basis":"monthly","days_paid":"0"},attendance)==0
    assert declared_days({"pay_basis":"daily","days_paid":"26"},attendance)==25
    assert declared_days({"reop_import_sha256":"source","days_paid":"30"},attendance)==25
    assert declared_days({"reop_liquidation_number":1,"days_paid":"30"},attendance)==25
    assert declared_days({},attendance)==25
    assert declared_days({"pay_basis":"monthly","days_paid":"31"},attendance) is None
    assert declared_days({}, {}) is None
