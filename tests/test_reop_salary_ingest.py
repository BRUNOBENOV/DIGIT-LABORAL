"""Importación no destructiva de planillas REOP en Cálculo → Salarios."""
from __future__ import annotations

import io
import json
import re
import uuid
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.main import app
from app.models import CalculationRecord, Company, Employee, User
from app.official_salary_import import REOP_HEADERS
from app.reop_salary_ingest import parse_reop_workbook, MAX_FILE_BYTES


def _excel_rows(*, start=date(2026, 10, 1), year=2026, duplicate_night=True,
                ci=7654321, patronal=97163, extra_rows=()):
    row = [0] * 32
    row[:9] = [patronal, ci, start, date(year, 10, 31), 1, 30, 0, 216, 12.905545335085414]
    row[9] = 3_000_000
    row[10] = 200_000
    row[11] = 50_000
    row[12] = 3_250_000 if duplicate_night else 100_000
    row[25] = 292500.05
    row[27] = None
    row[29] = None
    row[31] = None
    return [row, *extra_rows]


def _workbook(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Hoja1"
    ws.append(list(REOP_HEADERS))
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def test_reop_preview_blocks_total_duplicated_in_nocturnal_column_by_default():
    blob = _workbook(_excel_rows())
    preview = parse_reop_workbook(blob, "source.xlsx")
    assert preview["source_rows"] == 1
    row = preview["rows"][0]
    assert row["period"] == "2026-10"
    assert any("TOTAL BRUTO duplicado" in issue for issue in row["errors"])
    assert row["gross"] == 6_500_000
    assert row["payment_method"] == "Efectivo"


def test_explicit_duplicate_total_option_prevents_double_count_and_rounds_ips():
    blob = _workbook(_excel_rows())
    row = parse_reop_workbook(blob, "source.xlsx", night_column_is_total=True)["rows"][0]
    assert row["errors"] == []
    assert row["gross"] == 3_250_000
    assert row["discounts"] == 292500
    assert row["net"] == 2_957_500
    assert row["night_total_control"] == 3_250_000
    assert len(row["earnings"]) == 3
    assert all(item["label"] != "Recargo horario Nocturno" for item in row["earnings"])


def test_real_night_surcharge_is_preserved_when_not_duplicate():
    row = parse_reop_workbook(_workbook(_excel_rows(duplicate_night=False)),
                              "source.xlsx")["rows"][0]
    assert row["errors"] == []
    assert row["gross"] == 3_350_000
    assert any(item["label"] == "Recargo horario Nocturno" for item in row["earnings"])


def test_excel_reop_mmdd_swapped_day_month_is_automatic():
    blob = _workbook(_excel_rows(start=date(2026, 1, 10)))
    actual = parse_reop_workbook(blob, "source.xlsx", night_column_is_total=True)["rows"][0]
    assert actual["errors"] == []
    assert actual["period_start"] == "2026-10-01"
    assert actual["source_period_start"] == "2026-01-10"
    assert actual["date_auto_normalized"] is True
    assert actual["period"] == "2026-10"
    assert actual["date_swap_proposal"]["format"] == "REOP MM/DD/YYYY"


def test_reop_text_dates_mmdd_are_understood_without_swapping_a_valid_date():
    text_row = _excel_rows()[0]
    text_row[2] = "10/01/2026"
    text_row[3] = "10/31/2026"
    stored = parse_reop_workbook(
        _workbook([text_row]), "source.xlsx", night_column_is_total=True,
    )["rows"][0]
    assert stored["period_start"] == "2026-10-01"
    assert stored["period_end"] == "2026-10-31"
    assert stored["date_auto_normalized"] is False
    assert stored["errors"] == []
    valid = parse_reop_workbook(
        _workbook(_excel_rows(start=date(2026, 10, 1))),
        "source.xlsx", night_column_is_total=True,
    )["rows"][0]
    assert valid["period_start"] == "2026-10-01"
    assert valid["date_auto_normalized"] is False


def test_mixed_periods_are_supported_without_blending_months():
    second = _excel_rows(start=date(2025, 10, 1), year=2025, ci=7654322)[0]
    result = parse_reop_workbook(_workbook(_excel_rows(extra_rows=[second])),
                                "source.xlsx", night_column_is_total=True)
    assert [row["period"] for row in result["rows"]] == ["2026-10", "2025-10"]


def test_duplicate_ci_period_and_malformed_file_are_rejected():
    row = _excel_rows()[0]
    parsed = parse_reop_workbook(_workbook([row, row]), "source.xlsx",
                                 night_column_is_total=True)
    assert any("duplicado dentro" in x for x in parsed["rows"][1]["errors"])
    with pytest.raises(ValueError, match="5 MB"):
        parse_reop_workbook(b"A" * (MAX_FILE_BYTES + 1), "source.xlsx")
    with pytest.raises(ValueError):
        parse_reop_workbook(b"invalid", "source.xlsx")


def _login(client):
    page = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    response = client.post("/login",
        data={"email":"admin@digitlaboral.com.py","password":settings.demo_admin_password,"csrf_token":token},
        follow_redirects=False)
    assert response.status_code == 303
    return token


def _test_company():
    doc = str(1_000_000 + uuid.uuid4().int % 8_000_000)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == "admin@digitlaboral.com.py"))
        assert user and user.studio_id
        company = Company(studio_id=user.studio_id,
            legal_name="Empresa REOP de prueba " + uuid.uuid4().hex[:7],
            ruc="89999999-0", mtess_employer_number="97163")
        db.add(company)
        db.flush()
        worker = Employee(company_id=company.id, full_name="Funcionario REOP de prueba",
            document_number=doc, admission_date=date(2024, 1, 1),
            base_salary=3_000_000, ips_contributor=True)
        db.add(worker)
        db.commit()
        return company.id, worker.id, int(doc)


def test_upload_preview_confirm_creates_draft_once_with_correct_provenance():
    company_id, employee_id, ci = _test_company()
    # REOP normaliza fechas automáticamente; solo el total nocturno se confirma.
    blob = _workbook(_excel_rows(start=date(2026, 1, 10), ci=ci))
    url = "/app/liquidaciones/salarios/importar-reop"
    with TestClient(app) as client:
        _login(client)
        before = client.get(url)
        assert before.status_code == 200
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', before.text).group(1)
        assert "Importar planilla salarial desde REOP" in before.text
        assert 'type="checkbox"' not in before.text
        upload = client.post(url + "/previsualizar", data={
            "csrf_token": csrf, "company_id": str(company_id),
        }, files={"file":("reop.xlsx",blob,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        follow_redirects=False)
        assert upload.status_code == 303, upload.text[:400]
        preview_url = upload.headers["location"]
        preview = client.get(preview_url)
        assert preview.status_code == 200
        assert "Fechas REOP interpretadas automáticamente" in preview.text
        assert "Posible total bruto" in preview.text
        assert "2026-10" in preview.text
        assert "Aplicar corrección" not in preview.text
        assert 'type="checkbox"' not in preview.text
        assert "6.500.000" in preview.text  # Antes de revisar el total de control.
        assert client.post(preview_url + "/resolver",
            data={"csrf_token": csrf, "action": "fecha_invertida"},
            follow_redirects=False).status_code == 422  # Ya no hay acción manual de fechas.
        night = client.post(preview_url + "/resolver",
            data={"csrf_token": csrf, "action": "total_nocturno"},
            follow_redirects=False)
        assert night.status_code == 303
        corrected_preview = client.get(preview_url).text
        assert "APTA" in corrected_preview
        assert "3.250.000" in corrected_preview
        with SessionLocal() as db:
            assert not db.scalar(select(CalculationRecord.id).where(
                CalculationRecord.company_id == company_id,
                CalculationRecord.employee_id == employee_id))
        confirmation = client.post(preview_url+"/confirmar",
              data={"csrf_token":csrf,"confirm":"true"},follow_redirects=False)
        assert confirmation.status_code == 303
        with SessionLocal() as db:
            record = db.scalar(select(CalculationRecord).where(
                CalculationRecord.company_id == company_id,
                CalculationRecord.employee_id == employee_id,
                CalculationRecord.reference_period == "2026-10"))
            assert record is not None
            assert record.status == "Borrador"
            assert record.source == "Importación Excel REOP"
            assert record.amount == 2_957_500
            result = json.loads(record.result_json)
            inputs = json.loads(record.input_json)
            assert result["gross"] == 3_250_000
            assert inputs["reop_import_source_row"] == 2
            assert inputs["reop_original_night_total_control"] == 3_250_000
            assert inputs["period_start"] == "2026-10-01"
            assert inputs["reop_original_period_start"] == "2026-01-10"
            assert inputs["reop_date_auto_normalized"] is True
            assert inputs["payment_method"] == "Efectivo"
            record_id = record.id
        detail = client.get(f"/app/reports/liquidaciones-salarios/{record_id}")
        assert detail.status_code == 200, detail.text[:400]
        assert "Liquidación de Salarios" in detail.text
        assert 'id="salary-mtess-pdf"' in detail.text
        assert "Aprobar liquidación revisada" in detail.text
        # Los importados arrancan en borrador y solamente un usuario autorizado
        # puede aprobarlos después de comprobar la integridad financiera.
        approval = client.post(f"/app/calculations/{record_id}/status",
            data={"csrf_token": csrf, "status": "Aprobado"},
            follow_redirects=False)
        assert approval.status_code == 303, approval.text[:400]
        assert approval.headers["location"] == f"/app/reports/liquidaciones-salarios/{record_id}"
        approved_detail = client.get(approval.headers["location"])
        assert approved_detail.status_code == 200
        assert "Aprobado" in approved_detail.text
        assert "Aprobar liquidación revisada" not in approved_detail.text
        with SessionLocal() as db:
            approved = db.get(CalculationRecord, record_id)
            assert approved.status == "Aprobado"
            assert approved.amount == 2_957_500  # Aprobar no recalcula.
            assert json.loads(approved.result_json)["gross"] == 3_250_000
        # Round-trip the actual approved imported calculation, without changing its snapshot.
        from app.official_salary_import import prepare_import
        with SessionLocal() as db:
            approved = db.get(CalculationRecord, record_id)
            company = db.get(Company, company_id)
            original = (approved.input_json, approved.result_json, approved.amount, approved.status)
            rows, errors = prepare_import(db, company, "2026-10", "REOP",
                                         source_type="approved", payment_code="auto")
            assert not errors, errors
            assert len(rows) == 1
            row = rows[0]
            assert row[9:14] == [3000000, 200000, 50000, 0, 0]
            assert row[8] == 13  # Only the exported quantity is rounded.
            assert row[25] == 292500
            assert sum(row[9:24]) == 3250000
            assert (approved.input_json, approved.result_json, approved.amount, approved.status) == original
            _rei_rows, rei_errors = prepare_import(db, company, "2026-10", "REI",
                source_type="approved", name_order="nombre_primero", rei_category="E")
            assert any("sin base ni tasa IPS verificadas" in issue for issue in rei_errors)
        assert client.get(preview_url).status_code == 410
        reupload = client.post(url + "/previsualizar", data={
            "csrf_token": csrf, "company_id": str(company_id),
        }, files={"file":("reop.xlsx",blob,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        follow_redirects=False)
        next_preview = reupload.headers["location"]
        assert client.post(next_preview + "/resolver", data={
            "csrf_token": csrf, "action": "total_nocturno"}, follow_redirects=False).status_code == 303
        check = client.get(next_preview)
        assert "YA EXISTE" in check.text
        assert "No se sobrescribe" in check.text
        assert f'href="/app/reports/liquidaciones-salarios/{record_id}"' in check.text
        assert f"Ver liquidación #{record_id}" in check.text
        assert '<small class="reop-existing-status">Aprobado</small>' in check.text
        assert client.get(f"/app/reports/liquidaciones-salarios/{record_id}").status_code == 200
        with SessionLocal() as db:
            db.get(CalculationRecord, record_id).status = "Anulado"
            db.commit()
        cancelled = client.get(next_preview)
        assert "APTA" in cancelled.text
        assert "Antecedentes anulados" in cancelled.text
        assert "Importar 1 salario apto" in cancelled.text
        assert f'href="/app/reports/liquidaciones-salarios/{record_id}"' in cancelled.text
        assert '<small class="reop-existing-status">Anulado</small>' in cancelled.text
        retry = client.post(next_preview + "/confirmar",
            data={"csrf_token": csrf, "confirm": "true"}, follow_redirects=False)
        assert retry.status_code == 303, retry.text[:400]
        with SessionLocal() as db:
            records = list(db.scalars(select(CalculationRecord).where(
                CalculationRecord.company_id == company_id,
                CalculationRecord.employee_id == employee_id,
                CalculationRecord.reference_period == "2026-10"
            ).order_by(CalculationRecord.id)))
            assert len(records) == 2
            assert records[0].id == record_id
            assert records[0].status == "Anulado"
            assert records[1].status == "Borrador"
            assert records[1].amount == 2_957_500
            new_record_id = records[1].id
        again = client.post(url + "/previsualizar", data={
            "csrf_token": csrf, "company_id": str(company_id),
        }, files={"file":("reop.xlsx",blob,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        follow_redirects=False)
        assert again.status_code == 303
        again_url = again.headers["location"]
        assert client.post(again_url + "/resolver", data={
            "csrf_token": csrf, "action": "total_nocturno"}, follow_redirects=False).status_code == 303
        repeated = client.get(again_url)
        assert "YA EXISTE" in repeated.text
        assert f'href="/app/reports/liquidaciones-salarios/{new_record_id}"' in repeated.text
        assert client.post(again_url + "/confirmar", data={
            "csrf_token": csrf, "confirm": "true"}, follow_redirects=False).status_code == 409


def test_reop_realistic_file_without_nocturnal_surcharge_auto_normalizes_dates():
    first = _excel_rows(start=date(2026, 1, 10), duplicate_night=False)[0]
    first[12] = 0
    second = _excel_rows(start=date(2025, 1, 10), year=2025, ci=7654322, duplicate_night=False)[0]
    second[12] = 0
    payload = parse_reop_workbook(_workbook([first, second]), "octubre.xlsx")
    assert payload["source_rows"] == 2
    assert all(row["date_swap_proposal"] for row in payload["rows"])
    assert all(row["night_total_proposal"] is None for row in payload["rows"])
    assert [row["period_hint"] for row in payload["rows"]] == ["2026-10", "2025-10"]
    assert [row["period"] for row in payload["rows"]] == ["2026-10", "2025-10"]
    assert all(row["date_auto_normalized"] for row in payload["rows"])
    assert all(not row["errors"] for row in payload["rows"])


def test_reop_approval_rejects_tampered_amounts_even_with_explicit_status_request():
    from app.reop_salary_ingest import validate_imported_reop_salary_for_approval

    company_id, employee_id, ci = _test_company()
    with SessionLocal() as db:
        company = db.get(Company, company_id)
        employee = db.get(Employee, employee_id)
        inputs = {
            "kind": "salary", "month": "2026-10",
            "ci": employee.document_number, "period_start": "2026-10-01",
            "period_end": "2026-10-31", "days_worked": "30",
            "hours_worked": "216", "pieces_or_tasks": "0", "payment_method": "Efectivo",
            "reop_import_sha256": "a" * 64, "reop_import_source_row": 2,
            "reop_employer_number": "97163",
            "reop_import_options": {"night_column_is_total": False},
        }
        saved = {
            "kind": "salary", "period": "2026-10",
            "identity": {"ci": employee.document_number},
            "earnings": [{"label": "Salario", "amount": 3044000}],
            "deductions": [{"label": "IPS", "amount": 273960}],
            "gross": 3044000, "discounts": 273960, "net": 2770040,
        }
        item = CalculationRecord(
            company_id=company_id, employee_id=employee_id,
            calculation_type="suite_salary", reference_period="2026-10",
            amount=2770040, source="Importación Excel REOP", status="Borrador",
            input_json=json.dumps(inputs), result_json=json.dumps(saved),
        )
        db.add(item)
        db.flush()
        validate_imported_reop_salary_for_approval(db, item, inputs, saved)
        altered = {**saved, "net": 2770041}
        with pytest.raises(ValueError, match="importe neto"):
            validate_imported_reop_salary_for_approval(db, item, inputs, altered)
        altered = {**saved, "gross": 3045000}
        with pytest.raises(ValueError, match="conceptos"):
            validate_imported_reop_salary_for_approval(db, item, inputs, altered)
        inputs_bad = {**inputs, "reop_employer_number": "000000"}
        with pytest.raises(ValueError, match="patronal"):
            validate_imported_reop_salary_for_approval(db, item, inputs_bad, saved)
        db.rollback()


def test_preview_blocks_all_rows_that_map_to_same_legajo_and_month():
    from app.reop_salary_ingest_routes import _match_rows
    company_id, employee_id, ci = _test_company()
    first = _excel_rows(ci=ci, duplicate_night=False)[0]
    second = list(first)
    second[0] = 97164
    parsed = parse_reop_workbook(_workbook([first, second]), "source.xlsx")
    with SessionLocal() as db:
        rows, stats = _match_rows(db, db.get(Company, company_id), parsed)
        assert all(row["employee_id"] == employee_id for row in rows)
        assert stats["ready"] == 0 and stats["blocked"] == 2
        assert any("mismo legajo y mes" in p for p in rows[0]["problems"])


def test_reop_invalid_excel_time_serial_is_observation_not_exception():
    row = _excel_rows(duplicate_night=False)[0]
    row[2] = 0.5
    result = parse_reop_workbook(_workbook([row]), "invalid-date.xlsx")["rows"][0]
    assert not result["period"]
    assert any("DESDE" in problem for problem in result["errors"])


def test_create_missing_legajo_from_preview_uses_next_company_code_and_keeps_salary_unimported():
    company_id, existing_id, ci = _test_company()
    missing_ci = str(ci) + "1"
    with SessionLocal() as db:
        db.get(Employee, existing_id).employee_code = 59100
        db.commit()
    row = _excel_rows(ci=int(missing_ci), duplicate_night=False)[0]
    url = "/app/liquidaciones/salarios/importar-reop"
    with TestClient(app) as client:
        _login(client)
        page = client.get(url)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        uploaded = client.post(url+"/previsualizar", data={"csrf_token":csrf,"company_id":company_id},
            files={"file":("reop.xlsx",_workbook([row]),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            follow_redirects=False)
        assert uploaded.status_code==303
        preview=uploaded.headers["location"]
        assert "Crear legajo" in client.get(preview).text
        data={"csrf_token":csrf,"source_row":2,"full_name":"Nuevo trabajador QA","position":"Auxiliar",
              "admission_date":"2026-10-01","base_salary":3000000,"ips_contributor":"si",
              "payment_frequency":"Mensual","contract_type":"Tiempo indefinido"}
        response=client.post(preview+"/crear-legajo",data=data,follow_redirects=False)
        assert response.status_code==303,response.text
        assert "legajo_creado=59101" in response.headers["location"]
        assert "APTA" in client.get(preview).text
        assert client.post(preview+"/crear-legajo",data=data,follow_redirects=False).status_code==409
        with SessionLocal() as db:
            employee=db.scalar(select(Employee).where(Employee.company_id==company_id,Employee.document_number==missing_ci))
            assert employee.employee_code==59101 and employee.ips_contributor
            assert employee.base_salary==3000000
            assert not db.scalar(select(CalculationRecord.id).where(CalculationRecord.employee_id==employee.id))
            employee_id=employee.id
        response=client.post(preview+"/confirmar",data={"csrf_token":csrf,"confirm":"true"},follow_redirects=False)
        assert response.status_code==303,response.text
        with SessionLocal() as db:
            record=db.scalar(select(CalculationRecord).where(CalculationRecord.employee_id==employee_id))
            assert record.status=="Borrador" and record.amount==3350000-292500


def test_reimport_after_logical_deletion_keeps_history_and_blocks_new_duplicates():
    company_id, employee_id, ci = _test_company()
    blob = _workbook(_excel_rows(ci=ci, duplicate_night=False))
    url = "/app/liquidaciones/salarios/importar-reop"
    with TestClient(app) as client:
        _login(client)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).text).group(1)
        def preview():
            response = client.post(url+"/previsualizar", data={"csrf_token":csrf,"company_id":company_id},
                files={"file":("reop.xlsx",blob,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                follow_redirects=False)
            assert response.status_code == 303, response.text
            return response.headers["location"]
        def confirm(link):
            return client.post(link+"/confirmar", data={"csrf_token":csrf,"confirm":"true"}, follow_redirects=False)
        first = preview()
        assert confirm(first).status_code == 303
        with SessionLocal() as db:
            record = db.scalar(select(CalculationRecord).where(CalculationRecord.employee_id==employee_id))
            old_id = record.id
            old_snapshot = (record.input_json,record.result_json,record.amount)
        removed = client.post(f"/app/calculations/{old_id}/delete",data={
            "csrf_token":csrf,"reason":"Importación anterior eliminada por error","return_to":"report"},follow_redirects=False)
        assert removed.status_code == 303, removed.text
        second = preview()
        assert "APTA" in client.get(second).text
        assert confirm(second).status_code == 303
        with SessionLocal() as db:
            records = list(db.scalars(select(CalculationRecord).where(CalculationRecord.employee_id==employee_id).order_by(CalculationRecord.id)))
            assert len(records) == 2 and [r.status for r in records] == ["Anulado","Borrador"]
            assert (records[0].input_json,records[0].result_json,records[0].amount) == old_snapshot
            assert records[1].amount == records[0].amount
        third = preview()
        assert "YA EXISTE" in client.get(third).text
        assert confirm(third).status_code == 409


def test_annulled_salary_with_official_evidence_still_blocks_reimport():
    from app.models import IntegrationBatch
    from app.reop_salary_ingest_routes import _match_rows
    company_id, employee_id, ci = _test_company()
    parsed = parse_reop_workbook(_workbook(_excel_rows(ci=ci,duplicate_night=False)),"source.xlsx")
    with SessionLocal() as db:
        company = db.get(Company,company_id)
        record = CalculationRecord(company_id=company_id,employee_id=employee_id,
            calculation_type="suite_salary",reference_period="2026-10",status="Anulado",
            input_json="{}",result_json="{}",amount=100)
        db.add(record); db.flush()
        assert _match_rows(db,company,parsed)[1]["ready"] == 1
        db.add(IntegrationBatch(company_id=company_id,studio_id=company.studio_id,
            calculation_record_id=record.id,authority="REOP",batch_type="Liquidación salarial individual",
            period="2026-10",status="Presentado",external_reference="QA-REOP"))
        db.flush()
        assert _match_rows(db,company,parsed)[1]["existing"] == 1
        db.rollback()


def test_reop_imported_columns_preserve_every_concept_and_three_discounts():
    from types import SimpleNamespace
    from app.approved_salary_import import _imported_reop_line
    row = _excel_rows(duplicate_night=False)[0]
    for idx in range(14,24):
        row[idx] = idx * 1000
    row[6] = 4
    row[24] = 20000
    row[26:32] = [1000,"Cuota A",2000,"Cuota B",3000,"Cuota C"]
    parsed = parse_reop_workbook(_workbook([row]), "original.xlsx")
    data = parsed["rows"][0]
    assert not data["errors"]
    inputs = {**data, "reop_import_sha256":parsed["sha256"],"reop_import_source_row":2,
              "reop_employer_number":data["patronal"]}
    errors = []
    line, complements = _imported_reop_line(SimpleNamespace(),inputs,data,errors,"REOP")
    assert not errors, errors
    columns = complements["reop_import_columns"]
    assert columns[9:24] == row[9:24]
    assert columns[24:32] == [20000,292500,1000,"Cuota A",2000,"Cuota B",3000,"Cuota C"]
    assert line.gross == data["gross"] and line.net == data["net"]
    assert line.ips_base is None and line.ips_rate is None
    assert complements["reop_import_pieces"] == 4
    corrupted = dict(data, gross=data["gross"]+1)
    errors = []
    _imported_reop_line(SimpleNamespace(),inputs,corrupted,errors,"REOP")
    assert any("no concuerdan con el bruto" in issue for issue in errors)
