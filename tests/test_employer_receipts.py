"""Synthetic employer receipts, no live data, emails, payments or REOP calls."""
import base64
from datetime import date
from io import BytesIO
import json

import fitz
from PIL import Image

from app.models import AguinaldoReceiptDetail, CompanyBranding, EmployeeComplianceProfile, Vacation
from app.receipt_brand import initials, receipt_logo
from app.vacation_planning import event_for_vacation
from app.salary_receipt_mtess_style import build_mtess_style_salary_pdf
from tests.test_aguinaldo_receipt_report import ROOT, create_records
from tests.test_labor_suite import web_case, token
from tests.test_mtess_receipt_layout import _model


def _png(color):
    data = BytesIO()
    Image.new("RGB", (230, 80), color).save(data, format="PNG")
    return data.getvalue()


def test_letterhead_fallback_and_replacement():
    name = "Río del Norte S.R.L."
    assert initials(name) == "RN"
    assert initials("Ñandutí S.A.") == "NA"
    assert initials("Industrias de la Frontera EAS") == "IF"
    mark = receipt_logo(name)
    assert mark and mark == receipt_logo(name, b"invalid") == receipt_logo(name, _png("white"))
    real = receipt_logo(name, _png("#D33569"))
    assert real and mark != real
    with Image.open(BytesIO(real)) as png:
        assert png.getpixel((300, 105)) == (211, 53, 105)
    data = build_mtess_style_salary_pdf(_model(company_logo=base64.b64encode(real).decode()))
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            assert "MINISTERIO" not in page.get_text() and "Paraguarí" not in page.get_text()
            assert len(page.get_image_info()) == 1


def _vacation(web_case, monkeypatch, **changes):
    client, db, _, company, worker, _ = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 21))
    worker.admission_date = date(2012, 9, 4)
    worker.payment_frequency = "Mensual"
    worker.base_salary = 3044000
    worker.ips_contributor = True
    db.add(EmployeeComplianceProfile(employee_id=worker.id, shift="Diurno", salary_type="Mensual",
                                     daily_hours=8, weekly_hours=48, work_schedule=""))
    db.commit()
    data = {"csrf_token": token(client), "employee_id": str(worker.id), "period_year": "2026",
            "entitled_days": "10", "start_date": "2026-12-21", "end_date": "2027-01-02",
            "notice_date": "2026-12-01", "status": "Aprobada", "applicant": "Empleador",
            "payment_method": "Efectivo", "notes": "Referencia privada del estudio"}
    response = client.post("/app/vacations", data=data | changes, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response.headers["location"], db.query(Vacation).filter_by(employee_id=worker.id).one()


def test_documents_automatic_dates_separate_payment_and_batch_access(web_case, monkeypatch):
    client, db, box, company, worker, other = web_case
    url, item = _vacation(web_case, monkeypatch)
    event = event_for_vacation(db, item)
    saved = event.payload_json
    assert json.loads(saved)["vacation_document"] == dict(return_date="2027-01-04", planned_payment_date="2026-12-19",
                                                         annual_days=30, monthly_salary=3044000)
    assert not item.payment_date and not item.paid_amount
    assert "04/01/2027" in client.get(url).text
    for kind, count in (("notificacion", 1), ("recibo", 1), ("documentos", 2)):
        path = f"{url}/{kind}.pdf"
        result = client.get(path + "?vista=1")
        assert result.status_code == 200 and result.content == client.get(path).content
        assert result.headers["content-disposition"].startswith("inline") and "no-store" in result.headers["cache-control"]
        with fitz.open(stream=result.content, filetype="pdf") as pdf:
            assert len(pdf) == count
            assert all(round(page.rect.height) == 842 for page in pdf)
            assert not any("Referencia privada" in page.get_text() for page in pdf)
            if kind != "recibo":
                text = pdf[0].get_text()
                for phrase in ["NOTIFICACIÓN DE VACACIONES", "2025/2026", "30 días hábiles", "10 (diez)",
                               "lunes 4 de enero de 2027", "19 de diciembre de 2026", "recepción efectiva"]:
                    assert phrase in text
            if kind != "notificacion":
                text = pdf[-1].get_text()
                for phrase in ["No acredita pago", "04/01/2027", "1.014.667", "3.044.000"]:
                    assert text.count(phrase) >= 2
                assert len(pdf[-1].get_image_info()) == 2
                assert "Recibí" not in text and "19/12/2026" not in text
    db.refresh(event)
    assert event.payload_json == saved
    foreign = Vacation(employee_id=other.id, period_year=2026, entitled_days=10, status="Aprobada")
    db.add(foreign)
    db.commit()
    box["user"].role = "empresa"
    box["user"].company_id = company.id
    db.commit()
    batch = f"/app/vacations/documentos.pdf?company_id={company.id}&ids={item.id}"
    assert client.get(batch).content == client.get(url + "/documentos.pdf").content
    assert client.get(batch + f",{foreign.id}").status_code == 404
    assert client.get(batch + f",{item.id}").status_code == 404
    for kind in ("notificacion", "recibo", "documentos"):
        assert client.get(f"/app/vacations/{foreign.id}/{kind}.pdf").status_code == 404
    item.status = "Anulada"
    db.commit()
    assert client.get(batch).status_code == 404
    with fitz.open(stream=client.get(url + "/documentos.pdf").content, filetype="pdf") as pdf:
        assert all("ANULADA" in page.get_text() for page in pdf)


def test_payment_retention_and_special_schedule(web_case, monkeypatch):
    client, db, _, company, worker, _ = web_case
    url, item = _vacation(web_case, monkeypatch, return_date="2027-01-05", planned_payment_date="2026-12-18")
    response = client.post(url + "/payment", data={"csrf_token": token(client), "payment_date": "2026-12-19",
        "paid_amount": "1014667", "payment_allocation": "included", "ordinary_ips_withheld": "91320",
        "ips_evidence": "Referencia interna protegida"}, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    with fitz.open(stream=client.get(url + "/documentos.pdf").content, filetype="pdf") as pdf:
        assert "18 de diciembre de 2026" in pdf[0].get_text()
        text = pdf[1].get_text()
        for term in ("91.320", "923.347", "19/12/2026", "05/01/2027", "Recibí"):
            assert text.count(term) >= 2
        assert "Referencia interna" not in text
    item.paid_amount += 1
    db.commit()
    with fitz.open(stream=client.get(url + "/recibo.pdf").content, filetype="pdf") as pdf:
        text = pdf[0].get_text()
        assert "Retención sin conciliar" in text and "91.320" not in text and "Recibí" not in text


def test_annual_print_batch_uses_only_ready_records_and_company_image(web_case, monkeypatch):
    client, db, box, company, employee, other = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 21))
    annual, calc, _ = create_records(db, company, employee, other)
    company.mtess_employer_number = "12345"
    db.add(CompanyBranding(company_id=company.id, logo_bytes=_png("#D33569"), logo_content_type="image/png"))
    db.add(AguinaldoReceiptDetail(source_kind="registro", source_id=annual.id, company_id=company.id,
        employee_id=employee.id, payment_date=date(2026, 12, 18), payment_method="Efectivo"))
    box["user"].role = "empresa"
    box["user"].company_id = company.id
    db.commit()
    path = ROOT + "/recibos.pdf"
    params = {"company_id": company.id, "year": 2026}
    assert client.get(path, params=params | {"company_id": other.company_id}).status_code == 404
    response = client.get(path, params=params)
    assert response.status_code == 200
    with fitz.open(stream=response.content, filetype="pdf") as doc:
        assert len(doc) == 1 and round(doc[0].rect.height) == 842
        text = doc[0].get_text()
        assert text.count("Recibí Gs. 3.000.000") == 2 and "1.000.000" not in text
        assert text.count("18/12/2026") == 2 and "DUPLICADO" in text
        assert len(doc[0].get_image_info()) == 2 and not doc[0].get_links()
        pix = doc[0].get_pixmap()
        assert pix.pixel(102, 96) == (211, 53, 105)


def test_api_date_changes_refresh_only_the_draft_document(web_case, monkeypatch):
    client, db, _, company, employee, _ = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: date(2026, 12, 21))
    employee.admission_date = date(2015, 11, 17)
    db.commit()
    headers = {"X-CSRF-Token": token(client)}
    data = dict(employee_id=employee.id, period_year=2026, entitled_days=10, start_date="2026-12-21",
                end_date="2027-01-02", notice_date="2026-12-01", status="Aprobada")
    created = client.post("/api/vacations", json=data, headers=headers)
    assert created.status_code == 201, created.text
    item = db.get(Vacation, created.json()["id"])
    event = event_for_vacation(db, item)
    assert json.loads(event.payload_json)["vacation_document"]["return_date"] == "2027-01-04"
    changed = client.patch(f"/api/vacations/{item.id}", json={"end_date": "2027-01-05"}, headers=headers)
    assert changed.status_code == 200
    db.refresh(event)
    paper = json.loads(event.payload_json)
    assert paper["vacation_document"]["return_date"] == "2027-01-06"
    assert not paper["notice_date"] and not paper["payment_date"] and not paper["paid_amount"]
