"""Pruebas contractuales de importación: columnas, importes, controles y TXT."""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from xml.etree import ElementTree

from app import official_salary_import as service
from tests.test_labor_suite import web_case


def fixture_records(monkeypatch, *, override=None):
    # Explicitly model legacy workers with no persisted employment periods.
    from app import employment_period_service
    monkeypatch.setattr(employment_period_service, "periods_for_employee", lambda db, employee_id: [])
    values = dict(
        base_salary=3000000, overtime=0, commissions=0, bonuses=0, other_income=0,
        absences_discount=0, advances=0, other_discount=0, ips_employee=270000,
        ips_base=3000000, ips_rate=Decimal("9.00"),
        other_discount_note="", gross=3000000, total_discounts=270000, net=2730000,
    )
    values.update(override or {})
    line = SimpleNamespace(**values)
    employee = SimpleNamespace(
        id=3, employee_code=9, company_id=1, branch_id=None,
        full_name="PEREZ GOMEZ JUAN LUIS", document_number="1234567",
        payment_frequency="Mensual", admission_date=date(2020, 1, 1),
        termination_date=None, status="Activo", ips_contributor=True,
    )
    detail = SimpleNamespace(
        days_worked=30, hours_worked=Decimal("176"), payment_method="Transferencia",
        period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
        overtime_day=0, overtime_night=0, night_surcharge=0,
        holidays=0, family_allowance=0, other_income_detail=0, vacation_pay=0,
    )
    company = SimpleNamespace(id=1, ruc="80000000-1",
                              mtess_employer_number="0000123", ips_employer_number="0000456")
    monkeypatch.setattr(service, "_source", lambda db, company, period:
                        (SimpleNamespace(status="Cerrada"), [(line, employee, detail)]))
    monkeypatch.setattr(service, "_patronal", lambda db, company, employee, authority:
                        company.mtess_employer_number if authority == "REOP" else company.ips_employer_number)
    return company, line, employee, detail


def test_reop_32_exact_columns_and_excel_dates(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert not errors
    assert len(rows) == 1 and len(rows[0]) == 32
    assert rows[0][0] == "0000123" and rows[0][1] == "1234567"
    assert rows[0][9] == 3000000 and rows[0][25] == 270000
    data = service.build_reop_xlsx(rows)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        result = xml.findall("m:sheetData/m:row", ns)
        assert len(result) == 2
        header = [cell.find("m:is/m:t", ns).text for cell in result[0]]
        assert header == list(service.REOP_HEADERS)
        cells = {c.attrib["r"]: c for c in result[1]}
        assert cells["A2"].find("m:is/m:t", ns).text == "0000123"
        assert cells["C2"].attrib["s"] == "1"
        assert int(cells["C2"].find("m:v", ns).text) > 46000


def test_reop_export_accepts_dotted_patronal_and_reports_truly_missing_numbers(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    company.mtess_employer_number = "45.815"
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert not errors and rows[0][0] == "45815"
    assert company.mtess_employer_number == "45.815"

    company.mtess_employer_number = ""
    _, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert any("falta número patronal del organismo" in error for error in errors)

    company.mtess_employer_number = "45.A15"
    _, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert any("debe contener hasta 20 dígitos" in error for error in errors)
    assert all("falta número patronal" not in error for error in errors)


def test_reop_automatic_payment_preserves_each_workers_recorded_method(monkeypatch):
    company, line, employee, detail = fixture_records(monkeypatch)
    other = SimpleNamespace(**vars(employee))
    other.id, other.document_number, other.full_name = 4, "7654321", "OTRO TRABAJADOR"
    cash = SimpleNamespace(**vars(detail))
    cash.payment_method = "Efectivo"
    monkeypatch.setattr(service, "_source", lambda *args: (
        SimpleNamespace(status="Cerrada"), [(line, employee, detail), (line, other, cash)],
    ))
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="auto")
    assert not errors
    assert [row[4] for row in rows] == [3, 1]
    assert detail.payment_method == "Transferencia" and cash.payment_method == "Efectivo"
    cash.payment_method = ""
    _, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="auto")
    assert any("falta una forma de pago reconocida" in error for error in errors)


def test_reop_preview_uses_total_income_without_changing_basic_salary():
    """Aníbal: el resumen visual no debe confundir básico con ingreso total."""
    from app.salary_import_view import reviewed_workers
    row = [0] * 32
    row[1] = "3595031"
    row[4] = 1
    row[5] = 25
    row[7] = 184
    row[9] = 2_536_666  # Salario Básico, se conserva para el Excel oficial.
    row[21] = 101_467  # Complemento Salarial, columna oficial REOP.
    employee = SimpleNamespace(
        id=6977, document_number="3595031", full_name="ANIBAL DUARTE",
        employee_code="2226015",
    )
    [worker] = reviewed_workers([row], [employee], [], "REOP")
    assert worker["salary"] == 2_536_666
    assert worker["total_income"] == 2_638_133
    assert worker["additional_income"] == 101_467
    assert worker["days"] == 25
    assert worker["hours"] == 184
    assert worker["payment"] == "Efectivo"
    assert row[9] == 2_536_666 and row[21] == 101_467

    # Sin otros haberes, el total visual coincide con el básico.
    row[21] = 0
    [worker] = reviewed_workers([row], [employee], [], "REOP")
    assert worker["total_income"] == 2_536_666
    assert worker["additional_income"] == 0

    # Valor inválido: no se muestra un falso ingreso total.
    row[21] = "incorrecto"
    [worker] = reviewed_workers([row], [employee], [], "REOP")
    assert worker["total_income"] is None


def test_rei_preview_still_shows_salary_real_not_reop_gross():
    from app.salary_import_view import reviewed_workers
    row = [0] * 11
    row[2] = "3595031"
    row[6] = 25
    row[10] = 2_536_666
    employee = SimpleNamespace(
        id=6977, document_number="3595031", full_name="ANIBAL DUARTE",
        employee_code="2226015",
    )
    [worker] = reviewed_workers([row], [employee], [], "REI")
    assert worker["salary"] == 2_536_666
    assert worker["total_income"] is None
    assert worker["days"] == 25


def test_patronal_observations_are_grouped_with_the_affected_workers():
    from app.salary_import_view import group_import_errors
    grouped = group_import_errors([
        "PRIMER TRABAJADOR (legajo 4): falta número patronal del organismo.",
        "SEGUNDO TRABAJADOR (legajo 5): falta número patronal del organismo.",
    ], 12)
    assert len(grouped) == 1 and len(grouped[0]["workers"]) == 2
    assert grouped[0]["url"] == "/app/companies/12?open=editCompanyModal"


def test_reop_blank_unused_discount_pairs_in_export(monkeypatch):
    """REOP rejects numeric 0 with a blank concept (CONCEPTO_VACIO)."""
    company, _, _, _ = fixture_records(monkeypatch)
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert not errors
    assert [rows[0][i] for i in (26, 28, 30)] == [0, 0, 0]

    # Replicate the eight records / twenty-four errors returned by REOP.
    data = service.build_reop_xlsx(rows * 8)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    xmlrows = root.findall("m:sheetData/m:row", ns)
    assert len(xmlrows) == 9
    for i, xmlrow in enumerate(xmlrows[1:], start=2):
        cells = {c.attrib["r"]: c for c in xmlrow}
        for column in ("AA", "AB", "AC", "AD", "AE", "AF"):
            assert f"{column}{i}" not in cells, f"{column}{i} must be blank"
        assert cells[f"Z{i}"].find("m:v", ns).text == "270000"
        assert cells[f"J{i}"].find("m:v", ns).text == "3000000"
    # No changes to source salary calculations in memory.
    assert rows[0][26] == 0


def test_reop_positive_discount_requires_concept(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert not errors
    row = list(rows[0])
    row[26] = 125000
    row[27] = "Descuento justificado"
    data = service.build_reop_xlsx([row])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    cells = {c.attrib["r"]: c for c in xml.findall("m:sheetData/m:row", ns)[1]}
    assert cells["AA2"].find("m:v", ns).text == "125000"
    assert cells["AB2"].find("m:is/m:t", ns).text == "Descuento justificado"
    row[27] = None
    import pytest
    with pytest.raises(service.SalaryImportError, match="Concepto descuentos 1"):
        service.build_reop_xlsx([row])


def test_reop_payment_codes_export_as_official_numeric_values(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    from openpyxl import load_workbook

    for code, label in (
        ("1", "Efectivo"),
        ("2", "Cheque"),
        ("3", "Banco"),
        ("4", "Giro"),
    ):
        rows, errors = service.prepare_import(
            None, company, "2026-10", "REOP", payment_code=code
        )
        assert not errors, f"{label}: {errors}"
        assert rows[0][4] == int(code)
        workbook = load_workbook(io.BytesIO(service.build_reop_xlsx(rows)), read_only=True)
        assert workbook.active.cell(2, 5).value == int(code)
        workbook.close()


def test_reop_payment_selector_names_are_visible_to_accountant():
    from pathlib import Path
    template = (Path(__file__).resolve().parents[1] / "app/templates/salary_import.html").read_text(
        encoding="utf-8"
    )
    for option in ("('1','Efectivo')", "('2','Cheque')",
                   "('3','Banco (depósito o transferencia)')", "('4','Giro')"):
        assert option in template
    assert "Código {{ value }} — confirmar significado en REOP" not in template


def test_rei_2016_tabbed_text_no_headers(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    rows, errors = service.prepare_import(SimpleNamespace(scalar=lambda query: None), company, "2026-10", "REI",
                                          name_order="apellido_primero", rei_category="E")
    assert errors == []
    data = service.build_rei_txt(rows)
    assert data.endswith(b"\r\n")
    result = list(csv.reader(io.StringIO(data.decode("cp1252")), delimiter="\t"))
    assert len(result) == 1 and len(result[0]) == 11
    assert result[0] == [
        "0000456", "", "1234567", "PEREZ GOMEZ", "JUAN LUIS", "E",
        "30", "3000000", "102026", "", "3000000",
    ]


def test_inconsistent_ips_base_is_blocked(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch, override={"ips_base": 1000000})
    _, errors = service.prepare_import(SimpleNamespace(scalar=lambda query: None), company, "2026-10", "REI",
                                       name_order="apellido_primero", rei_category="E")
    assert any("base IPS" in item for item in errors)


def test_unclassified_reop_other_income_is_blocked(monkeypatch):
    company, line, _, _ = fixture_records(monkeypatch)
    line.bonuses = 250000
    line.gross += 250000
    line.net += 250000
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP",
                                          payment_code="1")
    assert len(rows) == 1
    assert any("otros ingresos no clasificados" in item for item in errors)
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP",
                                          payment_code="1", other_category="premios")
    assert not errors
    assert rows[0][14] == 250000
    assert rows[0][9] + rows[0][14] == line.gross


def test_missing_details_blocked(monkeypatch):
    company, _, _, _ = fixture_records(monkeypatch)
    monkeypatch.setattr(service, "_source", lambda db, c, period: (
        SimpleNamespace(status="Cerrada"),
        [(SimpleNamespace(
            base_salary=3000000, overtime=0, commissions=0, bonuses=0,
            other_income=0, absences_discount=0, advances=0, other_discount=0,
            ips_employee=270000, ips_base=3000000, ips_rate=Decimal("9"),
            gross=3000000, total_discounts=270000, net=2730000,
            other_discount_note="",
        ), SimpleNamespace(
            id=3, employee_code=3, company_id=company.id, full_name="PEREZ JUAN",
            document_number="1234567", branch_id=None, admission_date=date(2020, 1, 1),
            termination_date=None, payment_frequency="Mensual", ips_contributor=True,
        ), None)]
    ))
    rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
    assert any("falta el detalle" in item for item in errors)
    assert rows[0][1] == "1234567" and rows[0][2] is None
    from app.salary_import_view import reviewed_workers, group_import_errors
    worker = SimpleNamespace(id=3, employee_code=3, document_number="1234567", full_name="PEREZ JUAN")
    [preview] = reviewed_workers(rows, [worker], errors, "REOP")
    assert preview["name"] == "PEREZ JUAN" and preview["document"] == "1234567"
    assert preview["warnings"] and preview["total_income"] is None
    groups = group_import_errors(errors, company.id, payroll_attendance_url="/app/payrolls/9#calendar-assistance")
    assert any(group["url"] == "/app/payrolls/9#calendar-assistance" for group in groups)


def test_invalid_payroll_hours_are_reported_without_crashing(monkeypatch):
    company, _, _, detail = fixture_records(monkeypatch)
    for invalid in ("NaN", "Infinity", "-1", "745"):
        detail.hours_worked = Decimal(invalid)
        rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
        assert any("horas trabajadas inválida" in error for error in errors)
        assert len(rows) == 1 and rows[0][7] == 0


def test_rei_payroll_filters_ips_no_inactive_and_archived_without_blocking(monkeypatch):
    company, line, employee, detail = fixture_records(monkeypatch)
    non_ips = SimpleNamespace(**vars(employee))
    non_ips.id, non_ips.ips_contributor = 4, False
    non_ips.document_number = "2222222"
    inactive = SimpleNamespace(**vars(employee))
    inactive.id, inactive.status = 5, "Desvinculado"
    inactive.document_number = "3333333"
    archived = SimpleNamespace(**vars(employee))
    archived.id, archived.status = 6, "Archivado"
    archived.document_number = "4444444"
    source_lines = [(line, person, detail) for person in (employee, non_ips, inactive, archived)]
    monkeypatch.setattr(service, "_source", lambda db, company, period:
                        (SimpleNamespace(status="Cerrada"), source_lines))
    db = SimpleNamespace(scalar=lambda query: None)
    rei_rows, errors = service.prepare_import(
        db, company, "2026-10", "REI", source_type="payroll",
        name_order="apellido_primero", rei_category="E",
    )
    assert not errors
    assert len(rei_rows) == 1
    assert rei_rows[0][2] == employee.document_number
    assert rei_rows[0][7] == line.ips_base
    reop_rows, reop_errors = service.prepare_import(
        db, company, "2026-10", "REOP", source_type="payroll",
        payment_code="1",
    )
    assert not reop_errors
    assert len(reop_rows) == 3  # REOP también excluye al trabajador IPS No.
    assert all(row[1] != non_ips.document_number for row in reop_rows)


def test_reop_never_exports_payroll_worker_marked_ips_no(monkeypatch):
    company, _line, employee, _detail = fixture_records(monkeypatch)
    employee.ips_contributor = False
    rows, errors = service.prepare_import(
        SimpleNamespace(scalar=lambda query: None), company, "2026-10", "REOP",
        source_type="payroll", payment_code="1",
    )
    assert rows == []
    assert any("IPS marcado Sí" in item for item in errors)


def test_rei_does_not_export_inactive_or_ips_no_employee_even_with_loaded_salary(monkeypatch):
    company, _line, employee, _detail = fixture_records(monkeypatch)
    db = SimpleNamespace(scalar=lambda query: None)
    employee.ips_contributor = False
    rows, errors = service.prepare_import(
        db, company, "2026-10", "REI",
        name_order="apellido_primero", rei_category="E",
    )
    assert rows == []
    assert any("no hay salarios guardados de funcionarios activos con IPS marcado Sí" in e for e in errors)
    employee.ips_contributor = True
    employee.status = "Desvinculado"
    rows, errors = service.prepare_import(
        db, company, "2026-10", "REI",
        name_order="apellido_primero", rei_category="E",
    )
    assert rows == []
    assert any("no hay salarios guardados" in e for e in errors)


def test_rei_never_uses_employee_base_salary_without_saved_salary_record(monkeypatch):
    company, _line, employee, _detail = fixture_records(monkeypatch)
    employee.base_salary = 3044000
    monkeypatch.setattr(service, "_source", lambda db, company, period:
                        (SimpleNamespace(status="Cerrada"), []))
    rows, errors = service.prepare_import(
        None, company, "2026-10", "REI", name_order="apellido_primero",
        rei_category="E", source_type="payroll",
    )
    assert rows == []
    assert any("no hay salarios guardados" in e for e in errors)


def test_reop_preflight_rejects_same_document_across_legajos(monkeypatch):
    company, line, employee, detail = fixture_records(monkeypatch)
    other = SimpleNamespace(**vars(employee))
    other.id, other.employee_code, other.document_number = 4, 10, "0" + employee.document_number
    monkeypatch.setattr(service, "_source", lambda *args: (
        SimpleNamespace(status="Cerrada"), [(line, employee, detail), (line, other, detail)]))
    _, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="auto")
    assert any("documento duplicado para esta patronal y período" in error for error in errors)


def test_reop_preflight_invalid_extra_hours_and_payment_override(monkeypatch):
    company, _, employee, detail = fixture_records(monkeypatch)
    detail.extra_hours = "NaN"
    _, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="auto",
        payment_overrides={str(employee.id): "99"})
    assert any("horas extraordinarias guardadas fuera" in error for error in errors)
    assert any("forma de pago inválida o sin confirmar" in error for error in errors)


def test_payroll_export_blocks_partial_rehire_and_accepts_full_current_month(monkeypatch):
    from app import employment_period_service
    company, line, employee, detail = fixture_records(monkeypatch)
    old = SimpleNamespace(id=1, status="Cerrado", admission_date=date(2020,1,1),
                          termination_date=date(2026,8,31))
    new = SimpleNamespace(id=2, status="Vigente", admission_date=date(2026,10,15),
                          termination_date=None)
    employee.admission_date=new.admission_date
    detail.period_start=new.admission_date
    detail.days_worked=12
    detail.hours_worked=Decimal("96")
    monkeypatch.setattr(employment_period_service, "periods_for_employee", lambda db, eid: [old,new])
    for authority in ("REOP","REI"):
        _, errors = service.prepare_import(SimpleNamespace(scalar=lambda query: None), company,
            "2026-10", authority, source_type="payroll", payment_code="1",
            name_order="apellido_primero", rei_category="E")
        assert any("mes parcial de reingreso" in e for e in errors)
    new.admission_date=date(2026,10,1)
    employee.admission_date=new.admission_date
    detail.period_start=new.admission_date
    rows, errors=service.prepare_import(None,company,"2026-10","REOP",source_type="payroll",payment_code="1")
    assert len(rows)==1 and not errors


def test_payroll_export_reports_overlapping_periods_without_crashing(monkeypatch):
    from app import employment_period_service
    company, _, employee, _ = fixture_records(monkeypatch)
    old = SimpleNamespace(id=1,status="Cerrado",admission_date=date(2020,1,1),
                          termination_date=date(2026,10,20))
    new = SimpleNamespace(id=2,status="Vigente",admission_date=date(2026,10,15),
                          termination_date=None)
    monkeypatch.setattr(employment_period_service,"periods_for_employee",lambda db,eid:[old,new])
    _, errors = service.prepare_import(None,company,"2026-10","REOP",
                                      source_type="payroll",payment_code="1")
    assert any("superpuestos" in error for error in errors)


def test_preflight_reuses_patronal_lookup_per_branch_without_cross_branch_reuse(monkeypatch):
    company,line,employee,detail=fixture_records(monkeypatch)
    employee.branch_id=7
    other=SimpleNamespace(**vars(employee))
    other.id,other.document_number,other.full_name=4,"7654321","OTRO TRABAJADOR"
    third=SimpleNamespace(**vars(employee))
    third.id,third.document_number,third.full_name,third.branch_id=5,"9999999","TERCER TRABAJADOR",8
    monkeypatch.setattr(service,"_source",lambda *args:(SimpleNamespace(status="Cerrada"),
        [(line,employee,detail),(line,other,detail),(line,third,detail)]))
    calls=[]
    def patronal(db,company,worker,authority):
        calls.append((worker.branch_id,authority))
        return "123" if worker.branch_id==7 else "456"
    monkeypatch.setattr(service,"_patronal",patronal)
    rows,errors=service.prepare_import(None,company,"2026-10","REOP",payment_code="auto")
    assert not errors,errors
    assert [row[0] for row in rows]==["123","123","456"]
    assert calls==[(7,"REOP"),(8,"REOP")]
    rows,errors=service.prepare_import(None,company,"2026-10","REOP",payment_code="auto")
    assert not errors and len(calls)==4  # no cache between requests


def test_reop_rounds_extra_hour_quantity_not_saved_money(monkeypatch):
    company, line, employee, detail = fixture_records(monkeypatch, override={
        "overtime": 211437, "gross": 3211437, "ips_base": 3211437,
        "ips_employee": 289029, "total_discounts": 289029, "net": 2922408,
    })
    detail.overtime_day = 211437
    detail.extra_hours_documented = True
    for exact, rounded in (("6.76665",7),("6.499999",6),("6.500000",7),("6.766651",7)):
        detail.extra_hours = Decimal(exact)
        rows, errors = service.prepare_import(None, company, "2026-10", "REOP", payment_code="1")
        assert not errors, errors
        row = rows[0]
        assert type(row[8]) is int and row[8] == rounded
        assert row[11] == 211437 and row[25] == 289029
        assert sum(row[9:24]) == 3211437
        assert detail.extra_hours == Decimal(exact)
        assert line.overtime == 211437 and line.net == 2922408
        with zipfile.ZipFile(io.BytesIO(service.build_reop_xlsx(rows))) as z:
            root = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
            ns = {"m":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            assert root.find(".//m:c[@r='I2']/m:v",ns).text == str(rounded)
            assert root.find(".//m:c[@r='L2']/m:v",ns).text == "211437"



def test_inline_patronal_update_keeps_scope_and_other_master_fields(web_case):
    from tests.test_labor_suite import token
    from app.models import Branch, BranchComplianceProfile
    client, db, _, company, employee, outsider = web_case
    company.mtess_employer_number = "BAD"
    company.ips_employer_number = "987"
    branch = Branch(company_id=company.id, name="Sucursal de prueba")
    db.add(branch)
    db.flush()
    profile = BranchComplianceProfile(branch_id=branch.id, mtess_employer_number="BAD-B",
                                      ips_employer_number="999")
    db.add(profile)
    employee.branch_id = branch.id
    employee.ips_contributor = True
    db.commit()
    from app.salary_import_view import reop_patronal_review
    groups = reop_patronal_review(db, company, [employee], [], employee.id)
    assert groups[0]["raw"] == "BAD-B" and groups[0]["source"] == "Sucursal"
    assert not groups[0]["valid"]
    path = "/app/compliance/salary-import/patronal"
    data = dict(csrf_token=token(client), company_id=company.id, employee_id=employee.id,
                period="2026-11", branch_id=branch.id, previous="BAD-B", patronal="000123",
                source_type="approved", payment_code="1", confirmed="on")
    assert client.post(path, data={**data, "patronal": "123A"}, follow_redirects=False).status_code == 422
    assert client.post(path, data={**data, "previous": "old"}, follow_redirects=False).status_code == 409
    response = client.post(path, data=data, follow_redirects=False)
    assert response.status_code == 303
    assert "period=2026-11" in response.headers["location"]
    assert "employee_id=" in response.headers["location"]
    db.expire_all()
    assert profile.mtess_employer_number == "000123" and profile.ips_employer_number == "999"
    assert company.mtess_employer_number == "BAD" and company.ips_employer_number == "987"
    data.pop("branch_id")
    response = client.post(path, data={**data, "previous": "BAD", "patronal": "000456"}, follow_redirects=False)
    assert response.status_code == 303
    db.expire_all()
    assert company.mtess_employer_number == "000456" and profile.mtess_employer_number == "000123"
    assert client.post(path, data={**data, "company_id": outsider.company_id}, follow_redirects=False).status_code in (403, 404)


def test_export_layout_prioritizes_selection_and_errors_without_enabling_invalid_download(web_case):
    from bs4 import BeautifulSoup
    client, db, _, company, *_ = web_case
    response = client.get(f"/app/compliance/salary-import?company_id={company.id}&period=2026-12&authority=REOP&source_type=payroll")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    page = soup.select_one(".import-salary-page")
    assert page.select_one("form[data-salary-import-filters] button[type=submit]").get_text(strip=True) == "Verificar archivo"
    assert not page.select_one(".salary-export-tools").has_attr("open")
    assert page.select_one("#observaciones-exportacion")
    assert not page.select_one("[data-download-form]")
    assert not page.select_one("#presentacion-comprobante").has_attr("open")
    assert response.text.index("Seleccionar empresa y período") < response.text.index('id="observaciones-exportacion"') < response.text.index('id="presentacion-comprobante"')
