"""Regresiones de Aguinaldo, vista moderna y base anual sin extrapolaciones."""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import settings
from app.database import SessionLocal
from app.labor_calculator import amount as round_gs
from app.main import app, company_ids_for_user
from app.models import Employee, User
from tests.test_labor_suite import web_case  # noqa: F401
from sqlalchemy import select


def _login(client):
    page = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert page.status_code == 200 and token
    response = client.post(
        "/login",
        data={"email": "admin@digitlaboral.com.py",
              "password": settings.demo_admin_password,
              "csrf_token": token.group(1)},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_original_annual_bonus_sample_uses_twelfth_not_daily_divisor():
    # Captura histórica: total anual Gs. 15.353.468,29.
    annual = Decimal("15353468.29")
    exact = annual / Decimal(12)
    assert exact.quantize(Decimal("0.01")) == Decimal("1279455.69")
    assert round_gs(exact) == 1_279_456
    # El valor por día que muestra el sistema antiguo es orientativo.
    assert round_gs(exact) != round_gs(exact / Decimal(365))


def test_aguinaldo_screen_shows_employment_fields_and_no_fictitious_months():
    with TestClient(app) as client:
        anonymous = client.get("/app/aguinaldo", follow_redirects=False)
        assert anonymous.status_code in {302, 303, 307, 401, 403}
        _login(client)
        page = client.get("/app/aguinaldo?year=2026")
        assert page.status_code == 200, page.text[:600]
        for fragment in (
            "Cálculo de aguinaldo",
            "Seleccionar empresa, funcionario y ejercicio",
            "Ejercicio",
            "Historial de aguinaldos guardados",
            "÷ 12",
            "Guardar cálculo en Borrador",
        ):
            assert fragment in page.text
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == "admin@digitlaboral.com.py"))
            ids = company_ids_for_user(db, user) if user else []
            worker = db.scalar(
                select(Employee).where(Employee.company_id.in_(ids))
                .order_by(Employee.id).limit(1)
            ) if ids else None
            if not worker:
                return  # App demo may not contain employees.
            worker_id = worker.id
            company_id = worker.company_id
        detail = client.get("/app/aguinaldo", params={
            "company_id": company_id, "employee_id": worker_id, "year": 2026
        })
        assert detail.status_code == 200, detail.text[:600]
        for label in (
            "Código de trabajador", "Código empresa", "Fecha de ingreso",
            "Cálculo desde", "Cálculo hasta", "Salario actual registrado",
            "Remuneraciones brutas documentadas (nóminas y recibos individuales)",
            "Días calendario del ejercicio (referencia)",
            "Detalle mensual y trazabilidad salarial",
            "No se extrapolan salarios ni se completan meses faltantes",
        ):
            assert label in detail.text


def test_aguinaldo_ui_keeps_amount_separate_from_days_and_remuneration_reference():
    path = Path(__file__).resolve().parents[1] / "app/templates/aguinaldo.html"
    content = path.read_text(encoding="utf-8")
    assert "annual.value" in content
    assert "Math.round(amount / 12)" in content
    assert "Días calendario del ejercicio (referencia)" in content
    assert "Los días calendario no son un divisor legal" in content
    assert "Sin aporte IPS" in content
    assert "data-suggested-employee" in content
    assert "data-suggested-year" in content


def test_aguinaldo_page_links_an_individual_salary_receipt_without_closed_payroll(monkeypatch):
    """Integración: un recibo en Informes debe constar en Aguinaldo aunque no exista nómina cerrada."""
    import json
    import uuid
    from datetime import date
    from app.models import Company, CalculationRecord

    # Fix the reference month; the production coverage evolves with the calendar.
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 11, 30))
    suffix = uuid.uuid4().hex[:10]
    with TestClient(app) as client:
        _login(client)
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == "admin@digitlaboral.com.py"))
            assert user and user.studio_id
            company = Company(studio_id=user.studio_id,
                              legal_name="Prueba aguinaldo recibo " + suffix,
                              ruc="99990000-0")
            db.add(company)
            db.flush()
            worker = Employee(company_id=company.id, employee_code=int(suffix[:6], 16) % 9_000_000 + 1,
                              full_name="Funcionario prueba aguinaldo " + suffix,
                              document_number=str(int(suffix, 16) % 9_000_000 + 1),
                              admission_date=date(2023, 1, 13), base_salary=3_044_000)
            db.add(worker)
            db.flush()
            calc = CalculationRecord(
                company_id=company.id, employee_id=worker.id,
                calculation_type="suite_salary", reference_period="2026-10",
                input_json=json.dumps({"kind": "salary", "month": "2026-10"}),
                result_json=json.dumps({
                    "kind": "salary", "period": "2026-10",
                    "earnings": [{"label": "Salario del periodo", "amount": 3_044_000}],
                    "deductions": [], "gross": 3_044_000,
                    "discounts": 0, "net": 3_044_000,
                }),
                amount=3_044_000, source="Centro laboral", status="Borrador",
            )
            db.add(calc)
            db.commit()
            company_id, employee_id, calc_id = company.id, worker.id, calc.id
        detail = client.get("/app/aguinaldo", params={
            "company_id": company_id, "employee_id": employee_id, "year": 2026,
        })
        assert detail.status_code == 200, detail.text[:600]
        assert "1 / 11" in detail.text
        assert "3.044.000" in detail.text
        assert "Recibo pendiente de revisión" in detail.text
        assert f"/app/reports/liquidaciones-salarios/{calc_id}" in detail.text
        assert "No se extrapolan salarios ni se completan meses faltantes" in detail.text
        # Cambiar solo estado, sin recalcular importes; ya puede entrar en base preliminar.
        with SessionLocal() as db:
            item = db.get(CalculationRecord, calc_id)
            item.status = "Aprobado"
            db.commit()
        approved = client.get("/app/aguinaldo", params={
            "company_id": company_id, "employee_id": employee_id, "year": 2026,
        })
        assert approved.status_code == 200
        assert "Recibo aprobado" in approved.text
        assert "253.667" in approved.text


def test_company_aguinaldo_batch_scope_and_duplicate_guard(monkeypatch):
    import uuid
    from datetime import date
    from app.models import Company, Aguinaldo

    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 9))
    suffix = uuid.uuid4().hex[:10]
    with TestClient(app) as client:
        _login(client)
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == "admin@digitlaboral.com.py"))
            company = Company(studio_id=user.studio_id, legal_name="Aguinaldo colectivo " + suffix,
                              ruc="99990000-0")
            other = Company(studio_id=user.studio_id, legal_name="Otra empresa " + suffix,
                            ruc="99990001-8")
            db.add_all([company, other])
            db.flush()
            workers = [Employee(company_id=c.id, employee_code=i+1, full_name=f"Colectivo {i} {suffix}",
                                document_number=f"{suffix}{i}", admission_date=date(2026, 1, 1),
                                base_salary=3_000_000, ips_contributor=(i != 1))
                       for i,c in enumerate([company, company, other])]
            db.add_all(workers)
            db.flush()
            company_id = company.id
            ids = [worker.id for worker in workers]
            db.commit()
        page = client.get("/app/aguinaldo", params={"company_id": company_id, "year": 2026})
        assert page.status_code == 200
        assert "Aguinaldo por empresa" in page.text
        assert f'name="base_{ids[0]}"' in page.text and f'name="base_{ids[1]}"' in page.text
        assert f'name="base_{ids[2]}"' not in page.text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        data = {"csrf_token": token, "company_id": str(company_id), "year": "2026",
                "employee_ids": [str(ids[0]), str(ids[1])], "review_confirmed": "yes",
                f"base_{ids[0]}": "36000000", f"base_{ids[1]}": "24000000",
                f"note_{ids[0]}": "Planillas anuales revisadas", f"note_{ids[1]}": "Planillas anuales revisadas"}
        cross = dict(data, employee_ids=[str(ids[0]), str(ids[2])])
        assert client.post("/app/aguinaldo/empresa", data=cross, follow_redirects=False).status_code == 404
        missing = dict(data)
        missing.pop(f"note_{ids[1]}")
        assert client.post("/app/aguinaldo/empresa", data=missing, follow_redirects=False).status_code == 422
        response = client.post("/app/aguinaldo/empresa", data=data, follow_redirects=False)
        assert response.status_code == 303, response.text[:500]
        assert "batch_saved=2" in response.headers["location"]
        assert client.post("/app/aguinaldo/empresa", data=data, follow_redirects=False).status_code == 409
        with SessionLocal() as db:
            records = list(db.scalars(select(Aguinaldo).where(Aguinaldo.employee_id.in_(ids))))
            assert len(records) == 2
            assert {item.calculated_amount for item in records} == {3_000_000, 2_000_000}
            assert {item.status for item in records} == {"Borrador"}


def test_import_provenance_is_not_an_operational_observation():
    from app.aguinaldo_receipt_service import operational_aguinaldo_notes
    raw = ("LSAGU actualizado 09/12/2026 · Copia de lsagu.xlsx · fila 16765 · "
           "CODEMP 2055 · CODTRA 055024 · AGUINA original 287488.89 · "
           "periodo 2026-11-27 a 2026-12-31 · Base anual no informada; no acredita pago.")
    assert operational_aguinaldo_notes(raw) == ""
    assert operational_aguinaldo_notes(raw + " Revisado por contabilidad.") == "Revisado por contabilidad."
    assert operational_aguinaldo_notes("Copia de comprobante entregada al funcionario.") == "Copia de comprobante entregada al funcionario."


def test_workspace_unifies_saved_rows_without_changing_amount_status_or_raw_provenance(web_case, monkeypatch):
    from datetime import date
    from app.models import Aguinaldo
    from bs4 import BeautifulSoup
    client, db, _, company, worker, _ = web_case
    worker.admission_date = date(2020, 1, 1)
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 15))
    raw = ("LSAGU actualizado 09/12/2026 · Copia de lsagu.xlsx · fila 16765 · "
           "CODEMP 2055 · CODTRA 055024 · AGUINA original 287488.89 · "
           "Base anual no informada; no acredita pago.")
    record = Aguinaldo(employee_id=worker.id, year=2026, total_remunerations=None,
        calculated_amount=287489, status="Borrador", notes=raw)
    db.add_all([record, Aguinaldo(employee_id=worker.id, year=2025,
        total_remunerations=12000000, calculated_amount=1000000, status="Aprobado")])
    db.commit()
    params = {"company_id": company.id, "employee_id": worker.id, "year": 2026}
    all_years = client.get("/app/aguinaldo", params={"company_id": company.id, "employee_id": worker.id})
    assert all_years.status_code == 200
    assert len(BeautifulSoup(all_years.text, "html.parser").select("#aguinaldoHistory tbody tr")) == 2
    response = client.get("/app/aguinaldo", params=params)
    assert response.status_code == 200, response.text[:500]
    soup = BeautifulSoup(response.text, "html.parser")
    history = soup.select_one("#aguinaldoHistory")
    assert "287.489" in history.text
    assert "Borrador" in history.text
    assert "No informadas" in history.text
    assert "Copia de lsagu.xlsx" not in response.text
    assert "LSAGU actualizado" not in response.text
    assert len(history.select("tbody tr")) == 1
    assert str(record.id) in history.select_one("a")["href"]
    assert "287.489" in soup.select_one('[aria-labelledby="agu-records-title"] .agu-company-summary').text
    filtered = client.get("/app/aguinaldo", params={**params, "status":"Aprobado"})
    assert filtered.status_code == 200
    assert "287.489" not in BeautifulSoup(filtered.text, "html.parser").select_one("#aguinaldoHistory").text
    db.refresh(record)
    assert (record.notes, record.total_remunerations, record.calculated_amount, record.status) == (raw, None, 287489, "Borrador")
