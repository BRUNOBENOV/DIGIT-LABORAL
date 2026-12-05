"""Synthetic fixtures: no live REOP token or actual worker data."""
from datetime import date
from io import BytesIO

import fitz
import qrcode

from app.reop_receipt_qr import recover_reop_qr, valid_reop_qr_url
from app.salary_receipt_mtess_style import build_mtess_style_salary_pdf

URL = "https://regobpat.mtess.gov.py/qr_consultor/qr_global/index.php?m=19&q=synthetic-test-token-only-12345"


def fixture_pdf(url=URL, ci="9876543", net="2.730.000"):
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 50), "MINISTERIO DE TRABAJO - LIQUIDACION DE SALARIO")
        page.insert_text((40, 80), f"RUC 12345678-9 CI {ci}")
        page.insert_text((40, 110), "01/11/2026 AL 30/11/2026")
        page.insert_text((40, 140), f"3.000.000 270.000 {net}")
        stream = BytesIO()
        qrcode.make(url).save(stream, format="PNG")
        page.insert_image(fitz.Rect(400, 200, 530, 330), stream=stream.getvalue())
        return doc.tobytes()


def model():
    return dict(code="DL-LS-QA", employer_name="Empresa QA", employer_ruc="12345678-9",
                employee_name="Persona QA", employee_ci="9876543",
                period_start=date(2026,11,1), period_end=date(2026,11,30),
                gross=3000000, discounts=270000, net=2730000,
                earnings=[{"label":"Salario","amount":3000000}],
                deductions=[{"label":"IPS","amount":270000}])


def test_extract_matching_qr_and_reject_wrong_identity_amount_or_domain():
    assert valid_reop_qr_url(URL)
    assert recover_reop_qr(fixture_pdf(), model()) == URL
    assert recover_reop_qr(fixture_pdf(ci="1234567"), model()) is None
    assert recover_reop_qr(fixture_pdf(net="2.700.000"), model()) is None
    assert recover_reop_qr(fixture_pdf(url=URL.replace("regobpat.mtess.gov.py","example.com")), model()) is None
    assert recover_reop_qr(fixture_pdf(), dict(model(),is_annulled=True)) is None
    assert recover_reop_qr(b"not a PDF", model()) is None
    assert not valid_reop_qr_url(URL.replace("m=19","m=20"))


def test_consultation_qr_in_both_copies_only_when_supplied():
    for data, expected in ((model(), False),
                           (dict(model(),reop_consultation_url=URL), True),
                           (dict(model(),reop_consultation_url=URL,is_annulled=True), False)):
        with fitz.open(stream=build_mtess_style_salary_pdf(data),filetype="pdf") as doc:
            assert len(doc)==2
            for page in doc:
                assert ("Consulta REOP" in page.get_text()) is expected
                assert any(link.get("uri")==URL for link in page.get_links()) is expected
                assert "2.730.000" in page.get_text()
