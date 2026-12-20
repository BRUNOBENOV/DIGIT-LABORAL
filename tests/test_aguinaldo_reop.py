from datetime import date
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from app.models import AguinaldoReceiptDetail, CalculationRecord
from app.aguinaldo_reop import prepare_rows, fill_template
from tests.test_labor_suite import token, web_case
from tests.test_aguinaldo_receipt_report import create_records, ROOT


def blank_template(headers=("nro_ci","fecha_pago","monto_aguinaldo")):
    wb=Workbook()
    wb.active.append(headers)
    out=BytesIO()
    wb.save(out)
    return out.getvalue()


def test_prepare_and_export_approved_paid_aguinaldo(web_case, monkeypatch):
    client,db,_,company,employee,other=web_case
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,12))
    annual,calc,outsider=create_records(db,company,employee,other)
    company.mtess_employer_number="12.345"
    employee.document_number="1234567"
    employee.ips_contributor=False
    db.commit()
    rows=prepare_rows(db,company,2026,date(2026,12,12))
    assert len(rows)==2 and not any(r["ready"] for r in rows)
    db.add(AguinaldoReceiptDetail(source_kind="registro",source_id=annual.id,company_id=company.id,
        employee_id=employee.id,payment_date=date(2026,12,11),payment_method="Efectivo"))
    db.commit()
    rows=prepare_rows(db,company,2026,date(2026,12,12))
    ready=[r for r in rows if r["ready"]]
    assert len(ready)==1 and ready[0]["amount"]==3000000
    params={"company_id":company.id,"year":2026}
    compliance=client.get("/app/compliance",params={"company_id":company.id})
    assert "/app/compliance/aguinaldo-import" in compliance.text
    response=client.get("/app/compliance/aguinaldo-import",params=params)
    assert response.status_code==200,response.text
    assert "1 de 2 registros" in response.text
    assert client.get(ROOT+"/reop",params=params|{"employee_id":other.id}).status_code==404
    form={"csrf_token":token(client),"company_id":str(company.id),"year":"2026","patronal":"12345"}
    file={"template":("modelo.xlsx",blank_template(),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    result=client.post(ROOT+"/reop/excel",data=form,files=file)
    assert result.status_code==200,result.text
    sheet=load_workbook(BytesIO(result.content)).active
    assert sheet["A2"].value=="1234567"
    assert sheet["B2"].value.date()==date(2026,12,11)
    assert sheet["C2"].value==3000000
    import base64
    from hashlib import sha256
    direct=client.post(ROOT+"/reop/excel",data=form|{"handoff":"reop"},files=file)
    assert direct.status_code==200,direct.text
    data=direct.json()
    assert data["rows"]==1 and data["patronal"]=="12345"
    assert sha256(base64.b64decode(data["base64"])).hexdigest()==data["sha256"]
    assert client.post(ROOT+"/reop/excel",data=form|{"patronal":"999"},files=file).status_code==422
    calc.status="Aprobado"
    db.commit()
    assert not any(r["ready"] for r in prepare_rows(db,company,2026,date(2026,12,12)))
    assert client.post(ROOT+"/reop/excel",data=form,files=file).status_code==422


def test_unknown_template_rejected():
    rows=[{"ready":True,"patronal":"123","employee_ci":"1234","payment_date":date(2026,12,1),
           "amount":3000000,"employee_name":"Persona"}]
    with pytest.raises(ValueError,match="Encabezados"):
        fill_template(blank_template(("nro_ci","fecha_pago","monto_aguinaldo","campo desconocido")),rows,"123",2026)


def test_export_cash_payment_column():
    rows=[{"ready":True,"patronal":"123","employee_ci":"1234","payment_date":date(2026,12,1),
           "amount":3000000,"employee_name":"Persona","payment_method":"Efectivo"}]
    headers=("numero_patronal","nro_ci","fecha_pago","monto_aguinaldo","forma_de_pago")
    sheet=load_workbook(BytesIO(fill_template(blank_template(headers),rows,"123",2026))).active
    assert sheet["E2"].value == 1
    assert sheet["A2"].value == "123"
    with pytest.raises(ValueError,match="no homologado"):
        fill_template(blank_template(headers),[dict(rows[0],payment_method="Cheque")],"123",2026)


def bonus_file(*rows, headers=("numero_patronal","nro_ci","fecha_pago","monto_aguinaldo")):
    wb=Workbook()
    wb.active.append(headers)
    for row in rows:
        wb.active.append(row)
    out=BytesIO()
    wb.save(out)
    return out.getvalue()


def test_bonus_import_parser():
    from app.aguinaldo_xlsx_import import parse_bonus_xlsx
    today=date(2026,12,19)
    raw=bonus_file(("123","456",today,1500000))
    with pytest.raises(ValueError,match="Falta forma de pago"):
        parse_bonus_xlsx(raw,2026,today)
    assert parse_bonus_xlsx(raw,2026,today,True)==[
        {"patronal":"123","ci":"456","amount":1500000,"payment_date":today}]
    duplicate=bonus_file(("123","456",today,1500000),("123","456",today,1500000))
    with pytest.raises(ValueError,match="repetida"):
        parse_bonus_xlsx(duplicate,2026,today,True)
    invalid=bonus_file(("123","456",date(2026,12,20),1500000))
    with pytest.raises(ValueError,match="futura"):
        parse_bonus_xlsx(invalid,2026,today,True)
    with pytest.raises(ValueError,match="Fórmula"):
        parse_bonus_xlsx(bonus_file(("123","456",today,"=1+1")),2026,today,True)
    headers=("numero_patronal","nro_ci","fecha_pago","monto_aguinaldo","forma_de_pago")
    assert parse_bonus_xlsx(bonus_file(("123","456",today,1500000,1),headers=headers),2026,today)
    with pytest.raises(ValueError,match="no homologada"):
        parse_bonus_xlsx(bonus_file(("123","456",today,1500000,2),headers=headers),2026,today,True)


def test_import_bonus_drafts_transaction_and_duplicate(web_case,monkeypatch):
    from app.models import Aguinaldo
    from sqlalchemy import select
    client,db,_,company,employee,other=web_case
    today=date(2026,12,19)
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:today)
    company.mtess_employer_number="12345"
    employee.document_number="1234567"
    employee.termination_date=date(2026,12,5)
    db.commit()
    form={"csrf_token":token(client),"company_id":str(company.id),"year":"2026","assume_cash":"yes","confirm":"yes"}
    def post(raw):
        return client.post(ROOT+"/reop/import",data=form,files={
            "spreadsheet":("lote.xlsx",raw,"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            follow_redirects=False)
    invalid=bonus_file(("12345","1234567",today,1200000),("999","999",today,1000))
    assert post(invalid).status_code==422
    assert db.scalar(select(Aguinaldo).where(Aguinaldo.employee_id==employee.id,Aguinaldo.year==2026)) is None
    raw=bonus_file(("12345","1234567",today,1200000))
    response=post(raw)
    assert response.status_code==303,response.text
    assert "imported=1" in response.headers["location"] and "warnings=1" in response.headers["location"]
    db.expire_all()
    item=db.scalar(select(Aguinaldo).where(Aguinaldo.employee_id==employee.id,Aguinaldo.year==2026))
    assert item.status=="Borrador" and item.calculated_amount==1200000 and item.total_remunerations is None
    assert "liquidación final" in item.notes
    detail=db.scalar(select(AguinaldoReceiptDetail).where(AguinaldoReceiptDetail.source_kind=="registro",
        AguinaldoReceiptDetail.source_id==item.id))
    assert detail.payment_method=="Efectivo" and detail.payment_date==today
    assert not any(r["ready"] for r in prepare_rows(db,company,2026,today))
    assert post(raw).status_code==422


def test_normalized_patronal():
    from app.aguinaldo_reop import normalized_patronal
    assert normalized_patronal("58.604") == "58604"
    assert normalized_patronal("97163") == "97163"
    assert normalized_patronal("58-604") == "58-604"
    assert normalized_patronal("58.60") == "58.60"


def with_guide(raw, second_data=False):
    book = load_workbook(BytesIO(raw))
    sheet = book.create_sheet("Formas de pago")
    if second_data:
        sheet.append(["numero_patronal", "nro_ci", "fecha_pago", "monto_aguinaldo"])
        sheet.append(["123", "456", "19/12/2026", 1000])
    else:
        sheet.append(["Código", "Forma de pago"])
        sheet.append([1, "Efectivo"])
        sheet.append([2, "Cheque"])
    book.active = 1  # Data sheet selection must not depend on active tab.
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def test_official_style_two_sheet_roundtrip():
    from app.aguinaldo_xlsx_import import parse_bonus_xlsx
    today = date(2026, 12, 19)
    headers = ("numero_patronal", "nro_ci", "fecha_pago", "monto_aguinaldo", "forma_de_pago")
    rows = [{"ready": True, "patronal": "123", "employee_ci": "456",
             "payment_date": today, "amount": 1200000, "employee_name": "Persona",
             "payment_method": "Efectivo"}]
    template = with_guide(blank_template(headers))
    payload = fill_template(template, rows, "123", 2026)
    book = load_workbook(BytesIO(payload))
    assert len(book.worksheets) == 2
    assert book.worksheets[1]["B2"].value == "Efectivo"
    assert book.worksheets[0]["E2"].value == 1
    assert parse_bonus_xlsx(payload, 2026, today) == [
        dict(patronal="123", ci="456", amount=1200000, payment_date=today)]
    with pytest.raises(ValueError, match="segunda hoja"):
        fill_template(with_guide(blank_template(headers), second_data=True), rows, "123", 2026)
    with pytest.raises(ValueError, match="segunda hoja"):
        parse_bonus_xlsx(with_guide(bonus_file(("123","456",today,1200000,1),
            headers=headers), second_data=True), 2026, today)


def test_bulk_approval_and_receipt_zip(web_case, monkeypatch):
    from app.models import Aguinaldo
    from sqlalchemy import select
    from zipfile import ZipFile
    client, db, _, company, employee, other = web_case
    today = date(2026, 12, 19)
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: today)
    company.mtess_employer_number = "12345"
    employee.document_number = "1234567"
    employee.status = "Activo"
    employee.termination_date = None
    employee.admission_date = date(2026, 1, 1)
    db.commit()
    form = {"csrf_token": token(client), "company_id": str(company.id), "year": "2026",
            "assume_cash": "yes", "confirm": "yes"}
    initial = client.get("/app/aguinaldo")
    assert initial.status_code == 200
    assert 'data-modal-open="aguinaldoImportModal"' in initial.text
    assert "Exportar Excel" in initial.text and "Comunicar a REOP" in initial.text
    form["return_to"] = "calculo"
    raw = bonus_file(("12345", "1234567", today, 1200000))
    result = client.post(ROOT+"/reop/import", data=form, files={
        "spreadsheet": ("lote.xlsx", raw, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    }, follow_redirects=False)
    assert result.status_code == 303, result.text
    assert result.headers["location"].startswith("/app/aguinaldo?workspace=reop&")
    embedded = client.get(result.headers["location"])
    assert embedded.status_code == 200, embedded.text
    assert 'id="aguinaldo-reop-workspace"' in embedded.text
    assert "Aprobar seleccionados" in embedded.text
    item = db.scalar(select(Aguinaldo).where(Aguinaldo.employee_id == employee.id, Aguinaldo.year == 2026))
    params = {"company_id": company.id, "year": 2026}
    page = client.get(ROOT+"/reop", params=params)
    assert "Aprobar seleccionados" in page.text
    assert "<title>" in page.text and "<script>" not in page.text.split("</title>")[0]
    approve = form | {"record_ids": str(item.id)}
    assert client.post(ROOT+"/reop/approve", data=approve|{"confirm": ""}).status_code == 422
    employee.termination_date = date(2026, 12, 1)
    db.commit()
    assert client.post(ROOT+"/reop/approve", data=approve).status_code == 409
    db.refresh(item)
    assert item.status == "Borrador"
    employee.termination_date = None
    db.commit()
    response = client.post(ROOT+"/reop/approve", data=approve, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/app/aguinaldo?workspace=reop&")
    embedded = client.get(response.headers["location"])
    assert embedded.status_code == 200
    assert "Preparar carga directa en REOP" in embedded.text
    db.refresh(item)
    assert item.status == "Aprobado" and item.calculated_amount == 1200000 and item.total_remunerations is None
    assert client.post(ROOT+"/reop/approve", data=approve).status_code == 409
    response = client.get(ROOT+"/recibos.zip", params=params)
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        assert len(archive.namelist()) == 1
        assert archive.read(archive.namelist()[0]).startswith(b"%PDF")
    assert client.get(ROOT+"/recibos.zip", params={"company_id": other.company_id, "year": 2026}).status_code == 404
