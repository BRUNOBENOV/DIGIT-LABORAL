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
    company.mtess_employer_number="12345"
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
