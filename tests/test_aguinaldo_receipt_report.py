"""Aguinaldo report: original/copy preview, scoped reads, audited payment fields."""
import io
from datetime import date

from pypdf import PdfReader
from sqlalchemy import func, select

from app.models import Aguinaldo, AguinaldoReceiptDetail, AuditLog, CalculationRecord
from tests.test_labor_suite import token, web_case

ROOT = "/app/reports/liquidaciones-aguinaldo"


def test_saved_aguinaldo_without_remunerations_uses_the_regular_history_and_receipt(web_case):
    client, db, _, company, employee, _ = web_case
    record = Aguinaldo(employee_id=employee.id, year=2024, total_remunerations=None,
                       calculated_amount=1420313, status="Borrador")
    db.add_all([record] + [
        Aguinaldo(employee_id=employee.id, year=year, total_remunerations=36000000,
                  calculated_amount=3000000, status="Borrador")
        for year in range(1991, 2024)
    ])
    db.commit()
    first = client.get("/app/aguinaldo", params={"company_id": company.id, "page_size": 25})
    second = client.get("/app/aguinaldo", params={"company_id": company.id, "page_size": 25, "page": 2})
    assert first.status_code == 200 and second.status_code == 200
    assert 'data-total="34"' in first.text
    receipt = f"{ROOT}/registro/{record.id}"
    receipt_link = f'href="{receipt}"'
    assert receipt_link in first.text and receipt_link not in second.text
    year = client.get("/app/aguinaldo", params={"company_id": company.id, "year": 2024})
    assert 'data-total="1"' in year.text and receipt_link in year.text
    assert "No informadas" in year.text and "1.420.313" in year.text
    detail = client.get(receipt)
    assert detail.status_code == 200 and "No informadas" in detail.text and "1.420.313" in detail.text
    assert client.get(receipt + "/pdf").content.startswith(b"%PDF")
    update = client.patch(f"/api/aguinaldos/{record.id}", json={"notes": "Revisión"},
                          headers={"X-CSRF-Token": token(client)})
    assert update.status_code == 200, update.text
    assert update.json()["total_remunerations"] is None
    assert update.json()["calculated_amount"] == 1420313


def create_records(db, company, employee, other):
    annual = Aguinaldo(employee_id=employee.id, year=2026, total_remunerations=36000000,
                       calculated_amount=3000000, status="Aprobado", notes="Registro sintético")
    calc = CalculationRecord(company_id=company.id, employee_id=employee.id, calculation_type="aguinaldo",
                             reference_period="2026", amount=1000000, status="Borrador",
                             source="Calculadora", input_json='{"total_remunerations":12000000}',
                             result_json='{"total_remunerations":12000000,"aguinaldo":1000000}')
    outsider = Aguinaldo(employee_id=other.id, year=2025, total_remunerations=1200000,
                         calculated_amount=100000, status="Aprobado")
    db.add_all([annual, calc, outsider])
    db.commit()
    return annual, calc, outsider


def test_aguinaldo_report_index_and_existing_catalog_link(web_case):
    client, db, _, company, employee, other = web_case
    annual, calc, outsider = create_records(db, company, employee, other)
    redirect = client.get("/app/reports/liquidacion-aguinaldo?year=2026", follow_redirects=False)
    assert redirect.status_code == 303
    assert redirect.headers["location"] == ROOT + "?year=2026"
    page = client.get(ROOT)
    assert page.status_code == 200
    assert page.headers["cache-control"] == "private, no-store"
    assert f"DL-AG-A{annual.id:06d}" in page.text
    assert f"DL-AG-C{calc.id:06d}" in page.text
    assert "3.000.000" in page.text
    assert "1.000.000" in page.text
    assert f"DL-AG-A{outsider.id:06d}" not in page.text or outsider.id == annual.id
    assert client.get(ROOT + "?year=2025").text.count("/calculo/") == 0
    assert f"/app/reports/liquidaciones-aguinaldo/registro/{annual.id}" in client.get("/app/aguinaldo").text


def test_aguinaldo_pdf_preview_download_are_same_one_page_two_copies(web_case):
    client, db, _, company, employee, other = web_case
    annual, calc, _ = create_records(db, company, employee, other)
    for kind, record in (("registro", annual), ("calculo", calc)):
        url = f"{ROOT}/{kind}/{record.id}/pdf"
        preview = client.get(url + "?vista=1")
        assert preview.status_code == 200, preview.text
        assert preview.headers["content-type"].startswith("application/pdf")
        assert preview.headers["content-disposition"].startswith("inline;")
        assert preview.content[:4] == b"%PDF"
        pdf = PdfReader(io.BytesIO(preview.content))
        assert len(pdf.pages) == 1
        text = pdf.pages[0].extract_text()
        assert "LIQUIDACIÓN DE AGUINALDO" in text
        assert "ORIGINAL" in text and "COPIA" in text
        assert "NO REGISTRADA" in text
        assert "Persona sintética" in text
        assert "DIGIT-LABORAL" in text
        assert "REOP/MTESS" not in text
        assert "MINISTERIO DE TRABAJO, EMPLEO Y SEGURIDAD SOCIAL" not in text
        assert "Dirección: Luis A. de Herrera" not in text
        assert "DOCUMENTO INTERNO." not in text
        assert "No emitido por el MTESS" not in text
        assert "Este recibo fue generado" not in text
        assert text.count("FECHA Y HORA DE EMISIÓN") == 2
        assert "FECHA DE PAGO" not in text
        assert "Fecha efectiva de pago:" not in text
        assert float(pdf.pages[0].mediabox.width) == 595
        assert float(pdf.pages[0].mediabox.height) == 678
        internal_code = f"DL-AG-{'A' if kind == 'registro' else 'C'}{record.id:06d}"
        assert text.count(internal_code) == 2
        lines = [line.strip() for line in text.splitlines()]
        assert lines.count("FIRMA DEL EMPLEADOR") == 2
        assert lines.count("FIRMA DEL EMPLEADO") == 2
        assert text.count("MONTO TOTAL DE INGRESO") == 2
        assert "QR" not in text
        assert "2.848.679" not in text  # no amounts copied from the user-supplied example
        assert "3.000.000" in text if kind == "registro" else "1.000.000" in text
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "descarga_pdf_liquidacion_aguinaldo")) == 0 if kind == "registro" else 1
        download = client.get(url)
        assert download.status_code == 200
        assert download.headers["content-disposition"].startswith("attachment;")
        assert download.content == preview.content or PdfReader(io.BytesIO(download.content)).pages[0].extract_text() == text


def test_source_model_layout_preserves_qr_area_blank(web_case):
    import fitz

    client, db, _, company, employee, other = web_case
    annual, _, _ = create_records(db, company, employee, other)
    response = client.get(f"{ROOT}/registro/{annual.id}/pdf?vista=1")
    assert response.status_code == 200
    pdf = fitz.open(stream=response.content, filetype="pdf")
    assert len(pdf) == 1
    page = pdf[0]
    assert page.rect == fitz.Rect(0, 0, 595, 678)
    # Real installed Digit Laboral logo, displayed in both header slots.
    brand_images = page.get_image_info()
    assert len(brand_images) >= 2
    # Digit Laboral artwork occupies the original header slot.
    for top in (37, 356):
        assert any(abs(info["bbox"][0] - 40) < 1 and
                   abs(info["bbox"][1] - top) < 1 and
                   abs(info["bbox"][2] - 169.04) < 1
                   for info in brand_images)
    # The source's QR occupied x=460..576; both original and duplicate
    # deliberately keep that white space, with no barcode or replacement art.
    for offset in (0, 319):
        pix = page.get_pixmap(
            matrix=fitz.Matrix(1, 1),
            clip=fitz.Rect(461, 205 + offset, 575, 291 + offset),
            colorspace=fitz.csRGB,
            alpha=False,
        )
        assert all(channel >= 248 for channel in pix.samples), "QR area should remain white"


def test_payment_metadata_is_separate_audited_and_can_be_cleared(web_case):
    client, db, box, company, employee, other = web_case
    annual, calc, _ = create_records(db, company, employee, other)
    target = f"{ROOT}/registro/{annual.id}"
    page = client.get(target)
    assert page.status_code == 200
    assert "NO REGISTRADA" in PdfReader(io.BytesIO(client.get(target+"/pdf?vista=1").content)).pages[0].extract_text()
    assert 'name="payment_method"' in page.text
    csrf = token(client)
    invalid = client.post(target + "/payment", data={
        "csrf_token": csrf, "payment_method": "Efectivo", "payment_date": "",
    })
    assert invalid.status_code == 422
    valid = client.post(target + "/payment", data={
        "csrf_token": csrf, "payment_method": "Transferencia bancaria", "payment_date": "2026-10-30",
    }, follow_redirects=False)
    assert valid.status_code == 303
    db.expire_all()
    assert db.get(Aguinaldo, annual.id).calculated_amount == 3000000
    detail = db.scalar(select(AguinaldoReceiptDetail).where(AguinaldoReceiptDetail.source_id == annual.id,
                                                            AguinaldoReceiptDetail.source_kind == "registro"))
    assert detail.payment_date == date(2026,10,30)
    assert detail.payment_method == "Transferencia bancaria"
    text = PdfReader(io.BytesIO(client.get(target+"/pdf?vista=1").content)).pages[0].extract_text()
    assert "Transferencia bancaria" in text and "30/10/2026" in text
    assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "actualizar_datos_recibo_aguinaldo")) == 1
    cleared = client.post(target + "/payment", data={"csrf_token":csrf,"payment_method":"","payment_date":""},follow_redirects=False)
    assert cleared.status_code == 303
    db.expire_all()
    assert db.get(Aguinaldo,annual.id).calculated_amount == 3000000
    assert db.scalar(select(AguinaldoReceiptDetail).where(AguinaldoReceiptDetail.source_id == annual.id)).payment_date is None


def test_pdf_access_is_tenant_scoped_and_annulment_preserved(web_case):
    client, db, box, company, employee, other = web_case
    annual, calc, outsider = create_records(db, company, employee, other)
    assert client.get(f"{ROOT}/registro/{outsider.id}").status_code == 404
    assert client.get(f"{ROOT}/registro/{outsider.id}/pdf").status_code == 404
    assert client.get(f"{ROOT}/tipo-desconocido/{annual.id}").status_code == 404
    assert client.get(f"{ROOT}/registro/{annual.id + 90000}").status_code == 404
    assert client.get(ROOT + "?company_id=9999999").status_code == 404
    db.get(Aguinaldo,annual.id).status="Anulado"
    db.commit()
    text=PdfReader(io.BytesIO(client.get(f"{ROOT}/registro/{annual.id}/pdf?vista=1").content)).pages[0].extract_text()
    assert "ANULADO" in text
    assert client.post(f"{ROOT}/registro/{annual.id}/payment",data={
        "csrf_token":token(client),"payment_method":"Efectivo","payment_date":"2026-10-30"}).status_code == 409
    box["user"].role = "auxiliar"
    db.commit()
    assert client.get(f"{ROOT}/registro/{annual.id}").status_code == 200
    assert client.post(f"{ROOT}/registro/{annual.id}/payment",data={
        "csrf_token":token(client),"payment_method":"Efectivo","payment_date":"2026-10-30"}).status_code == 403


def test_aguinaldo_emission_uses_saved_timestamp_in_paraguay():
    from datetime import datetime, UTC
    from app.aguinaldo_receipt_pdf import _issue_datetime, build_aguinaldo_receipt_pdf
    instant=datetime(2026,12,12,11,3,tzinfo=UTC)
    assert _issue_datetime(instant)=="12/12/2026 08:03"
    assert _issue_datetime(instant.replace(tzinfo=None))=="12/12/2026 08:03"
    assert _issue_datetime(None)=="Sin fecha de emisión registrada"
    model={"code":"DL-AG-A000001","employer_name":"Empresa","employer_ruc":"123-4",
           "employee_name":"Persona","employee_ci":"123","payment_method":"Efectivo",
           "payment_date":None,"created_at":instant,"exercise":2026,"amount":2971524}
    text=PdfReader(io.BytesIO(build_aguinaldo_receipt_pdf(model))).pages[0].extract_text()
    assert text.count("12/12/2026 08:03")==2
    assert "Fecha efectiva de pago:" not in text
    text=PdfReader(io.BytesIO(build_aguinaldo_receipt_pdf(model|{"payment_date":date(2026,12,19)}))).pages[0].extract_text()
    assert text.count("12/12/2026 08:03")==2
    assert text.count("Fecha efectiva de pago: 19/12/2026")==2
