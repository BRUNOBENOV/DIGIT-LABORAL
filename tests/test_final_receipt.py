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


def synthetic_receipt(result, url=URL, doc_number="1000001", *, swapped=False, copies=2, second=None, extra=False):
    from app.settlement_receipt_pdf import LABELS

    def money(n):
        return f"{n:,}".replace(",", ".")

    with fitz.open() as doc:
        for i in range(copies):
            page = doc.new_page()
            entries = [r for k in ("earnings", "deductions") for r in result[k]]
            amounts = [row["amount"] for row in entries]
            if swapped:
                amounts[0], amounts[1] = amounts[1], amounts[0]
            text = [
                "MINISTERIO DE TRABAJO",
                "LIQUIDACION FINAL DE HABERES",
                REFERENCE,
                "COPIA" if i else "ORIGINAL",
                "EMPLEADOR",
                "80000001-0",
                "Persona sintetica " + doc_number,
                "27 de septiembre de 2026 Efectivo 7",
                "CONCEPTO INGRESO EGRESO",
                *[f"{LABELS.get(r['label'], r['label'])} {money(n)}" for r, n in zip(entries, amounts)],
                "TOTAL INGRESO " + money(result["gross"]),
                "TOTAL EGRESO " + money(result["discounts"]),
                "TOTAL A COBRAR " + money(result["net"]),
            ]
            page.insert_text((40, 50), "\n".join(text))
            image = BytesIO()
            qrcode.make(second if second and i else url).save(image, format="PNG")
            page.insert_image(fitz.Rect(335, 300, 475, 440), stream=image.getvalue())
            if extra:
                image = BytesIO()
                qrcode.make("https://example.invalid/other").save(image, format="PNG")
                page.insert_image(fitz.Rect(40, 300, 180, 440), stream=image.getvalue())
        return doc.tobytes()


def test_document_qr_requires_link_digest_and_scope(web_case, monkeypatch):
    client, db, _, company, employee, other = web_case
    item, url, _ = save(web_case)
    monkeypatch.setattr("app.settlement_portal.check_portal", lambda *args: "verified")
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
        with fitz.open(stream=client.get(url + "/recibo.pdf?vista=1&digit=1").content, filetype="pdf") as pdf:
            return [[x.get("uri") for x in page.get_links()] for page in pdf]

    assert link(original) == [[URL], [URL]]
    assert client.get(url + "/recibo.pdf?vista=1").content == original
    assert client.get(url + "/recibo.pdf").content == original
    assert f"/app/documents/{doc.id}/download" in client.get(url).text
    assert link(original + b" ", True) == [[], []]
    assert link(synthetic_receipt(dict(result, net=result["net"] + 1))) == [[], []]
    assert link(synthetic_receipt(dict(result, gross=result["gross"] - 1))) == [[], []]
    assert link(synthetic_receipt(result, doc_number="1000002")) == [[], []]
    assert link(synthetic_receipt(result, url=URL.replace("m=24", "m=19"))) == [[], []]
    assert link(synthetic_receipt(result, url=URL.replace("regobpat.mtess.gov.py", "example.invalid"))) == [[], []]
    assert link(synthetic_receipt(result, swapped=True)) == [[], []]
    assert link(synthetic_receipt(result, copies=1)) == [[], []]
    assert link(synthetic_receipt(result, second=URL + "X")) == [[], []]
    assert link(synthetic_receipt(result, extra=True)) == [[], []]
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


def portal_page(receipt=REFERENCE, employer="1.234", day="2026-09-27"):
    return (
        f"<html><head><title>Datos válidos</title></head><body><h1>✅ Datos válidos</h1>"
        f"<b>Nro. Liquidación Terminación:</b> {receipt} <br>"
        f"<b>Número Patronal:</b> {employer} <br><b>Período Año:</b> {day}</body></html>"
    )


def test_public_check_only_confirms_one_reference_employer_and_date(monkeypatch):
    from app import settlement_portal as service

    service._status.cache_clear()
    calls = []

    def lookup(ref):
        calls.append(ref)
        return portal_page()

    monkeypatch.setattr(service, "_download", lookup)

    def verify(url=URL, number="1234", day="2026-09-27"):
        return service.check_portal(url, number, day)

    assert verify(URL.replace("m=24", "m=19")) == "missing"
    assert verify(URL.replace("mtess.gov.py", "mtess.gov.py.example.invalid")) == "missing"
    assert verify(URL + "&x=1") == "missing"
    assert verify(number="") == "no_employer" and not calls
    assert verify() == verify() == "verified" and calls == [REFERENCE]
    assert verify(number="1334") == "conflict"
    assert verify(day="2026-09-28") == "conflict"
    assert verify(URL.upper().replace("HTTPS://", "https://")) == "missing"
    assert verify(URL.replace("synthetic", "Synthetic")) == "conflict"
    for html, expected in [
        ("<html>Ingresar</html>", "unavailable"),
        ("<h1>Datos inválidos</h1>", "conflict"),
        (portal_page() * 2, "conflict"),
        ("<script>" + portal_page() + "</script>", "unavailable"),
        (portal_page() + " Anulado", "conflict"),
    ]:
        assert service.compare_portal(html, REFERENCE, "1234", "2026-09-27") == expected

    def timeout(_):
        raise TimeoutError

    monkeypatch.setattr(service, "_download", timeout)
    service._status.cache_clear()
    assert verify() == "unavailable"
    service._status.cache_clear()


def test_import_final_reop_after_save_is_immutable_and_scoped(web_case, monkeypatch):
    client, db, box, company, employee, other = web_case
    item, url, data = save(web_case)
    original = synthetic_receipt(json.loads(item.result_json))
    before = (item.input_json, item.result_json, item.status, item.amount)

    def post(raw=original, csrf=True):
        return client.post(
            url + "/reop-original",
            files={"file": ("terminacion.pdf", raw, "application/pdf")},
            headers={"X-CSRF-Token": data["csrf_token"]} if csrf else {},
            follow_redirects=False,
        )

    assert post(csrf=False).status_code == 403
    assert post(b"no pdf").status_code == 422
    assert post(b"%PDF" + b"x" * 2097152).status_code == 413
    assert post(synthetic_receipt(json.loads(item.result_json), doc_number="1000002")).status_code == 422
    assert client.get(url + "/reop-estado").json()["status"] == "missing"
    screen = client.get(url).text
    assert "Traer PDF de REOP" in screen
    # v20.js registers a global submit handler before the file importer.
    assert 'data-keep-enabled="1">Verificar y vincular PDF' in screen
    state = ["conflict"]
    monkeypatch.setattr("app.settlement_portal.check_portal", lambda *args: state[0])
    assert post().status_code == 409 and db.query(Document).count() == 0
    state[0] = "verified"
    response = client.post(
        url + "/reop-original",
        files={"file": ("terminacion.pdf", original, "application/pdf")},
        headers={"X-CSRF-Token": data["csrf_token"], "Accept": "application/json"},
    )
    assert response.status_code == 200 and response.json() == {"linked": True}
    assert post().status_code == 303 and db.query(Document).count() == 1
    assert post(original + b"\n").status_code == 409
    db.refresh(item)
    assert (item.input_json, item.result_json, item.status, item.amount) == before
    assert client.get(url + "/reop-estado").json()["status"] == "verified"
    assert client.get(url + "/recibo.pdf").content == original
    assert client.get(url + "/recibo.pdf?vista=1").content == original
    assert "Consultar QR en REOP" in client.get(url).text
    state[0] = "unavailable"
    assert client.get(url + "/recibo.pdf").content == original
    offline = client.get(url + "/recibo.pdf?digit=1")
    assert offline.headers["x-reop-status"] == "unavailable"
    assert b"qr_consultor" not in offline.content
    state[0] = "conflict"
    response = client.get(url + "/recibo.pdf")
    assert response.headers["x-receipt-source"] == "Digit"
    assert b"qr_consultor" not in response.content
    state[0] = "verified"
    doc = db.query(Document).one()
    doc.content_bytes = original + b"\n"
    db.commit()
    assert client.get(url + "/recibo.pdf").headers["x-receipt-source"] == "Digit"
    box["user"].studio_id = other.company.studio_id
    assert post().status_code == 404
    assert client.get(url + "/reop-estado").status_code == 404


def test_automatic_unique_pdf_and_draft_preview(web_case, monkeypatch):
    client, db, box, company, employee, other = web_case
    data = inputs(company_id=str(company.id), employee_id=str(employee.id), reference="", csrf_token=token(client))
    original = synthetic_receipt(calculate(data))

    def archive(worker, number):
        d = Document(
            company_id=worker.company_id,
            employee_id=worker.id,
            stored_name=f"d/{number}.pdf",
            title="Liquidación final",
            original_name="Terminacion.pdf",
            content_type="application/pdf",
            content_bytes=original,
        )
        db.add(d)
        db.commit()
        return d

    monkeypatch.setattr("app.settlement_portal.check_portal", lambda *args: "verified")
    archive(other, 1)
    preview = "/app/liquidaciones/exportar/recibo"
    assert client.post(preview, data=data).headers["x-receipt-source"] == "Digit"
    local = archive(employee, 2)
    assert client.post(preview, data=data).content == original
    assert db.query(CalculationRecord).count() == 0
    assert client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False).status_code == 303
    item = db.query(CalculationRecord).one()
    assert json.loads(item.result_json)["settlement_reop_provenance"]["document_id"] == local.id
    archive(employee, 3)
    assert client.post(preview, data=data).headers["x-receipt-source"] == "Digit"
    assert client.post(preview, data=dict(data, settlement_receipt_id=str(local.id))).content == original
