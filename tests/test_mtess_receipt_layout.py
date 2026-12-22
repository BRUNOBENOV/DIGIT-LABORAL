"""Regresiones del recibo construido sobre la plantilla exacta aportada."""
from __future__ import annotations

import base64
import io
import zlib
from pathlib import Path

import fitz
from pypdf import PdfReader

from app.salary_receipt_mtess_style import BASE, build_mtess_style_salary_pdf


def _model(**extra):
    model = {
        "code": "DL-LS-000021",
        "employer_name": "EMPRESA DE PRUEBA S.A.",
        "employer_ruc": "1234567-0",
        "employee_name": "TRABAJADOR DE PRUEBA",
        "employee_ci": "1234567",
        "period_from_mtess_display": "01 de noviembre de 2026",
        "period_to_mtess_display": "30 de noviembre de 2026",
        "payment_date_display": "05/12/2026",
        "payment_method": "Transferencia",
        "hours_worked_display": "208",
        "days_worked_display": "30",
        "pieces_or_tasks_display": "0",
        "earnings": [{"label": "Salario Básico", "amount": 3144000}],
        "deductions": [{"label": "Aporte Seg. Social", "amount": 273960}],
        "gross": 3144000,
        "discounts": 273960,
        "net": 2870040,
        "is_annulled": False,
    }
    model.update(extra)
    return model


def test_template_is_identical_to_validated_sanitized_source():
    raw = base64.b64decode(BASE.read_text(encoding="ascii"), validate=True)
    assert len(raw) == 10037
    assert zlib.crc32(raw) == 0x22D8DF2C
    assert raw.startswith(b"%PDF")


def test_receipt_a4_two_copies_with_employer_letterhead_and_no_qr():
    data = build_mtess_style_salary_pdf(_model())
    assert data.startswith(b"%PDF")
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 2
    for idx, page in enumerate(reader.pages):
        text = page.extract_text()
        assert round(float(page.mediabox.width)) == 595
        assert round(float(page.mediabox.height)) == 842
        for fragment in [
            "DL-LS-000021",
            "LIQUIDACIÓN DE SALARIO", "FIRMA DEL EMPLEADOR",
            "FIRMA DEL EMPLEADO", "3.144.000", "273.960",
            "2.870.040", "DIGIT-LABORAL",
        ]:
            assert fragment in text
        assert "RECIBO NO OFICIAL" not in text
        assert "MODELO MTESS · DOCUMENTO INTERNO NO OFICIAL" not in text
        assert "Este recibo fue generado por DIGIT-LABORAL" not in text
        assert "No es comprobante emitido por el MTESS" not in text
        assert "pago efectivo" not in text
        assert "ORIGINAL" in text if idx == 0 else "DUPLICADO" in text
        assert "MINISTERIO DE TRABAJO" not in text
        assert "Luis A. de Herrera" not in text
        assert "729 – 0100" not in text
        # The only image is the employer's monogram.
        assert len(page.images) == 1

    with fitz.open(stream=data, filetype="pdf") as document:
        for page in document:
            for item in page.get_images(full=True):
                assert all(box.y1 < 108 for box in page.get_image_rects(item[0]))
        assert "ORIGINAL" not in document[1].get_text()


def test_missing_payment_date_is_hidden_but_recorded_payment_date_is_kept():
    for value in (None, "", "No registrada", "05/12/2026"):
        with fitz.open(stream=build_mtess_style_salary_pdf(
                _model(payment_date_display=value)), filetype="pdf") as doc:
            assert len(doc) == 2
            for page in doc:
                text = page.get_text()
                if value == "05/12/2026":
                    assert "Fecha efectiva de pago: 05/12/2026" in text
                else:
                    assert "Fecha efectiva de pago:" not in text
                assert "FIRMA DEL EMPLEADOR" in text


def test_annulled_record_is_marked_on_both_copies():
    doc = PdfReader(io.BytesIO(build_mtess_style_salary_pdf(_model(is_annulled=True))))
    assert len(doc.pages) == 2
    for page in doc.pages:
        assert "ANULADO" in page.extract_text()


def test_multiple_saved_concepts_appear_inside_both_receipts_without_annex():
    model = _model(
        issued_datetime_display="2026-12-05 10:31",
        earnings=[
            {"label": "Salario Básico", "amount": 3044000},
            {"label": "Horas extras diurnas (50%)", "amount": 100000},
            {"label": "Comisiones", "amount": 200000},
        ],
        gross=3344000, net=3070040,
    )
    with fitz.open(stream=build_mtess_style_salary_pdf(model),filetype="pdf") as doc:
        assert len(doc) == 2
        for page in doc:
            table = page.get_text(clip=fitz.Rect(20,313,574,414))
            for fragment in ("Salario Básico","Horas extras diurnas (50%)","Comisiones",
                             "Aporte Seg. Social","3.044.000","100.000","200.000","273.960"):
                assert fragment in table
            text = page.get_text()
            assert "3.344.000" in text and "3.070.040" in text
            assert "detalle en anexo" not in text.lower()
            assert "FIRMA DEL EMPLEADOR" in text and "FIRMA DEL EMPLEADO" in text
            assert "DIGIT-LABORAL" in text
            assert "RECIBO NO OFICIAL" not in text


def test_many_concepts_continue_inside_each_receipt_without_annex():
    rows=[{"label":f"Haber {i:02d}","amount":1000} for i in range(13)]
    model = _model(earnings=rows, gross=13000, discounts=500, net=12500,
                   deductions=[{"label":"Descuento QA","amount":500}],
                   issued_datetime_display="2026-12-05 10:31",
                   overtime_hours_pending=True, payroll_receipt_status="Nómina cerrada",
                   is_annulled=True)
    with fitz.open(stream=build_mtess_style_salary_pdf(model), filetype="pdf") as doc:
        assert len(doc)==4
        for offset, label in ((0,"ORIGINAL"),(2,"DUPLICADO")):
            first, last = doc[offset], doc[offset+1]
            texts = [p.get_text() for p in (first,last)]
            combined = "\n".join(texts)
            assert all(combined.count(row["label"])==1 for row in rows)
            assert combined.count("Descuento QA")==1
            assert "13.000" in texts[1] and "12.500" in texts[1]
            assert "MONTO TOTAL A COBRAR" not in texts[0]
            assert "MONTO TOTAL A COBRAR" in texts[1]
            assert "FIRMA DEL EMPLEADOR" not in texts[0]
            assert "FIRMA DEL EMPLEADOR" in texts[1]
            for page, content in zip((first,last), texts):
                assert label in content and "ANULADO" in content
                assert "ANEXO" not in content.upper()
                assert model["code"] in content
                assert "2026-12-05 10:31" in content
                for word in page.get_text("words"):
                    assert word[0]>=0 and word[1]>=0
                    assert word[2]<=page.rect.width+1 and word[3]<=page.rect.height+1
            assert "Fecha efectiva de pago: 05/12/2026" in texts[1]


def test_long_concept_labels_are_wrapped_without_losing_words():
    from app.salary_receipt_mtess_style import _concept_lines, _receipt_pages
    label = "Complemento salarial con descripción extensa y detalle del concepto individual reconocido por la empresa"
    assert " ".join(_concept_lines(label)) == label
    assert len(_concept_lines(label)) > 1
    rows = [{"label":label,"amount":1000} for _ in range(20)]
    pages = _receipt_pages(_model(earnings=rows))
    assert sum(len(page) for page in pages) == 21
    assert all(sum(row[3] for row in page)<=240 for page in pages)




def test_browser_uses_pdf_not_a_separate_html_replica():
    html = (Path(__file__).resolve().parents[1] /
            "app/templates/salary_settlement_detail.html").read_text(encoding="utf-8")
    assert 'id="salary-mtess-pdf"' in html
    assert 'src="/app/reports/liquidaciones-salarios/{{ item.id }}/pdf?vista=1' in html
    assert "createObjectURL" not in html  # CSP default-src self impide blob: en iframe.
    assert "Abrir visor en otra pestaña" in html
    assert "ANULADO · COPIA HISTÓRICA" in html


def test_payroll_receipt_defaults_saved_detail_pieces_to_zero():
    from datetime import date, datetime
    from types import SimpleNamespace
    from app.salary_report_service import build_payroll_salary_report_model

    payroll = SimpleNamespace(id=17, period="2026-12", status="Borrador",
                              company=None, closed_at=None, created_at=datetime(2026, 12, 18))
    line = SimpleNamespace(id=1)
    detail = SimpleNamespace(period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
                             days_paid=30, days_worked=30, hours_worked=192,
                             payment_method="Efectivo")
    result = dict(identity=dict(employer="EMPRESA", ruc="1234567-0", employee="TRABAJADOR", ci="1234567"),
                  earnings=[dict(label="Salario Básico", amount=3044000)],
                  deductions=[dict(label="IPS", amount=273960)],
                  gross=3044000, discounts=273960, net=2770040)
    model = build_payroll_salary_report_model(payroll, line, detail, result)
    assert model["pieces_or_tasks_display"] == "0"
    assert model["net"] == result["net"]
    detail.pieces_or_tasks = 12
    assert build_payroll_salary_report_model(payroll, line, detail, result)["pieces_or_tasks_display"] == "12"
    assert build_payroll_salary_report_model(payroll, line, None, result)["pieces_or_tasks_display"] == "No registrado"
