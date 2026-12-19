"""Synthetic receipts only. No employee or portal information from production."""

from hashlib import sha256
from io import BytesIO
import json

import fitz
import pytest
import qrcode
from pypdf import PdfReader

from app import main as core
from app.labor_calculator import CalculationError, calculate
from app.models import CalculationRecord, Document
from app.settlement_receipt_pdf import build_settlement_receipt_pdf
from tests.test_labor_suite import web_case, token
from tests.test_settlement_legal_cases import settlement_data

REFERENCE = "synthetic-final-00001"
URL = f"https://regobpat.mtess.gov.py/qr_consultor/qr_global/index.php?m=24&t=l&q={REFERENCE}"


def inputs(**edit):
    data = settlement_data(
        start_date="2023-08-01",
        end_date="2026-09-27",
        issued_date="2026-09-27",
        salary="3044000",
        days_paid="7",
        average_salary="5200000",
        notice_served="45",
        annual_remuneration="48000000",
        pending_days="12",
        proportional_calendar="on",
        proportional_days="",
        ips_base="9918013",
        ips_reason="Salario, vacaciones e indemnización",
        payment_method="Efectivo",
        reference=REFERENCE,
    )
    data.update(edit)
    return data


def test_calendar_preserves_precision_and_manual_mode():
    data = inputs()
    result = calculate(data)
    assert not result["partial"]
    assert result["settlement_projection"]["notice_payable"] == 0
    assert [row["amount"] for row in result["earnings"]] == [710267, 7800000, 1217600, 190146, 4000000]
    assert "12 × 57/365" in result["earnings"][3]["formula"]
    assert (result["gross"], result["discounts"], result["net"]) == (13918013, 892621, 13025392)
    manual = calculate(inputs(proportional_calendar="", proportional_days="1.87"))
    assert manual["earnings"][3]["amount"] == 189743
    assert calculate(inputs(proportional_calendar=""))["partial"]
    with pytest.raises(CalculationError, match="sin combinar"):
        calculate(inputs(proportional_days="1.87"))
    with pytest.raises(CalculationError, match="causal"):
        calculate(inputs(reason="resignation"))


def test_cycle_leap_and_anniversary():
    leap = calculate(inputs(start_date="2023-08-01", end_date="2024-03-01", notice_served="30"))
    assert "12 × 213/366" in next(r["formula"] for r in leap["earnings"] if r["label"] == "Vacaciones proporcionales")
    exact = calculate(inputs(end_date="2026-08-01"))
    assert not any(r["label"] == "Vacaciones proporcionales" for r in exact["earnings"])
    assert not exact["partial"]
    assert "18 × 57/365" in calculate(inputs(start_date="2021-08-01"))["earnings"][-2]["formula"]


def save(web_case):
    client, db, _, company, employee, _ = web_case
    data = inputs(csrf_token=token(client), company_id=str(company.id), employee_id=str(employee.id))
    response = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    item = db.query(CalculationRecord).filter_by(employee_id=employee.id).one()
    core._revalidate_calculation_before_approval(item, db)
    return item, response.headers["location"], data


def test_saved_preview_report_download_and_tenant_guard(web_case, monkeypatch):
    client, db, box, company, employee, other = web_case
    item, url, data = save(web_case)
    form = client.get(f"/app/liquidaciones?tipo=settlement&company_id={company.id}&employee_id={employee.id}")
    assert 'name="proportional_calendar"' in form.text
    assert url + "/recibo.pdf" in form.text
    report = client.get(f"/app/reports/liquidacion-haberes?company_id={company.id}&employee_id={employee.id}")
    assert url + "/recibo.pdf" in report.text
    assert "Descargar recibo PDF" in client.get(url).text
    draft = client.post("/app/liquidaciones/exportar/recibo", data=data)
    assert draft.status_code == 200 and "SIN GUARDAR" in PdfReader(BytesIO(draft.content)).pages[0].extract_text()
    assert db.query(CalculationRecord).count() == 1
    # A reprint uses only the financial snapshot, even if the salary changes.
    employee.base_salary = 1000000
    db.commit()
    monkeypatch.setattr("app.calculator_routes.calculate", lambda *a, **kw: pytest.fail("recalculated saved data"))
    preview = client.get(url + "/recibo.pdf?vista=1")
    pdf = client.get(url + "/recibo.pdf")
    assert pdf.status_code == preview.status_code == 200
    assert pdf.content == preview.content
    assert "no-store" in pdf.headers["cache-control"]
    assert "inline" in preview.headers["content-disposition"]
    assert 'attachment; filename="Persona sintetica.pdf"' == pdf.headers["content-disposition"]
    pages = PdfReader(BytesIO(pdf.content)).pages
    assert len(pages) == 2
    for page, name in zip(pages, ("ORIGINAL", "COPIA")):
        assert tuple(page.mediabox[2:]) == (595, 1000)
        text = page.extract_text()
        for expected in (
            name,
            "BORRADOR",
            "LIQUIDACIÓN FINAL DE HABERES",
            "27 de septiembre de 2026",
            "Persona sintética",
            "Efectivo",
            "VACACIONES CAUSADAS",
            "190.146",
            "892.621",
            "13.025.392",
        ):
            assert expected in text
        assert "Consulta REOP" not in text and "MINISTERIO" not in text
    assert client.get(url + "/exportar/pdf").status_code == 200
    item.amount += 1
    db.commit()
    assert client.get(url + "/recibo.pdf").status_code == 409
    box["user"].studio_id = other.company.studio_id
    assert client.get(url + "/recibo.pdf").status_code == 404


def synthetic_receipt(result, url=URL, doc_number="1000001"):
    with fitz.open() as doc:
        for _ in range(2):
            page = doc.new_page()
            amounts = [result[k] for k in ("gross", "discounts", "net")]
            amounts += [r["amount"] for key in ("earnings", "deductions") for r in result[key]]
            text = [
                "MINISTERIO DE TRABAJO",
                "LIQUIDACION FINAL DE HABERES",
                REFERENCE,
                "EMPLEADOR",
                "80000001-0",
                doc_number,
                "27 de septiembre de 2026",
                *map(str, amounts),
            ]
            page.insert_text((40, 50), "\n".join(text))
            image = BytesIO()
            qrcode.make(url).save(image, format="PNG")
            page.insert_image(fitz.Rect(335, 300, 475, 440), stream=image.getvalue())
        return doc.tobytes()


def test_document_qr_requires_link_digest_and_scope(web_case):
    client, db, _, company, employee, other = web_case
    item, url, _ = save(web_case)
    result = json.loads(item.result_json)
    original = synthetic_receipt(result)
    doc = Document(
        company_id=company.id,
        employee_id=employee.id,
        title="Respaldo",
        stored_name="test",
        original_name="test.pdf",
        content_type="application/pdf",
        content_bytes=original,
    )
    db.add(doc)
    db.flush()

    def link(raw, mismatch=False):
        doc.content_bytes = raw
        result["settlement_reop_provenance"] = {
            "document_id": doc.id,
            "sha256": sha256(original if mismatch else raw).hexdigest(),
        }
        item.result_json = json.dumps(result)
        db.commit()
        with fitz.open(stream=client.get(url + "/recibo.pdf?vista=1").content, filetype="pdf") as pdf:
            return [[x.get("uri") for x in page.get_links()] for page in pdf]

    assert link(original) == [[URL], [URL]]
    assert f"/app/documents/{doc.id}/download" in client.get(url).text
    assert link(original + b" ", True) == [[], []]
    assert link(synthetic_receipt(dict(result, net=result["net"] + 1))) == [[], []]
    assert link(synthetic_receipt(dict(result, gross=result["gross"] - 1))) == [[], []]
    assert link(synthetic_receipt(result, doc_number="1000002")) == [[], []]
    assert link(synthetic_receipt(result, url=URL.replace("m=24", "m=19"))) == [[], []]
    assert link(synthetic_receipt(result, url=URL.replace("regobpat.mtess.gov.py", "example.invalid"))) == [[], []]
    doc.employee_id = other.id
    assert link(original) == [[], []]
    assert "Descargar original REOP" not in client.get(url).text


def test_partial_and_annulled_cannot_be_presented_as_final_payments():
    model = calculate(inputs())
    for modified, label in (
        (dict(model, partial=True), "SUBTOTAL PARCIAL"),
        (dict(model, document_state={"state": "Anulado"}), "ANULADO"),
    ):
        pdf = PdfReader(BytesIO(build_settlement_receipt_pdf(modified)))
        for page in pdf.pages:
            text = page.extract_text()
            assert label in text and "FIRMA DEL EMPLEADOR" not in text


def test_long_receipt_keeps_all_concepts_on_both_copies():
    result = calculate(inputs())
    result["earnings"] = [dict(label=f"Concepto adicional {i}", amount=10) for i in range(35)]
    result.update(gross=350, discounts=0, net=350, deductions=[])
    pdf = PdfReader(BytesIO(build_settlement_receipt_pdf(result)))
    assert len(pdf.pages) == 4
    text = " ".join(p.extract_text() for p in pdf.pages)
    assert text.count("CONCEPTO ADICIONAL 34") == 2
    assert text.count("TOTAL A COBRAR") == 2


def test_save_with_existing_pdf_pins_only_verified_reference(web_case):
    client, db, _, company, employee, other = web_case
    data = inputs(csrf_token=token(client), company_id=str(company.id), employee_id=str(employee.id), reference="")
    original = synthetic_receipt(calculate(data))
    doc = Document(
        company_id=company.id,
        employee_id=employee.id,
        title="Recibo de prueba",
        stored_name="test",
        original_name="test.pdf",
        content_type="application/pdf",
        content_bytes=original,
    )
    db.add(doc)
    db.commit()
    path = f"/app/liquidaciones?tipo=settlement&company_id={company.id}&employee_id={employee.id}"
    assert "Recibo de prueba" in client.get(path).text
    data["settlement_receipt_id"] = str(doc.id)
    wrong = client.post("/app/liquidaciones/guardar", data=dict(data, reference="other"))
    assert wrong.status_code == 422 and "no coincide" in wrong.text
    assert not db.query(CalculationRecord).count()
    response = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert response.status_code == 303
    item = db.query(CalculationRecord).one()
    saved = json.loads(item.result_json)
    assert saved["identity"]["reference"] == REFERENCE
    assert saved["settlement_reop_provenance"] == {"document_id": doc.id, "sha256": sha256(original).hexdigest()}
    assert REFERENCE not in client.get(response.headers["location"] + "/copiar").text
    core._revalidate_calculation_before_approval(item, db)
