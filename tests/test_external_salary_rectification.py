from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.external_salary_rectification import create_case, record_outcome, original_snapshot, money_snapshot, eligible_batch
from app.models import IntegrationBatch, ExternalSalaryRectification
from tests.test_salary_rectification import _save_salary, _saved
from tests.test_labor_suite import web_case, token


def test_money_snapshot_and_batch_identity():
    values=dict(gross=100,ips_base=90,ips_employee=9,net=91)
    assert money_snapshot(values)==values
    with pytest.raises(ValueError):
        money_snapshot(values|{"net":101})
    with pytest.raises(ValueError):
        money_snapshot(values|{"gross":True})
    item=SimpleNamespace(id=1,company_id=2,reference_period="2026-10")
    batch=SimpleNamespace(company_id=2,calculation_record_id=1,period="2026-10",authority="REI",
        status="Presentado",submitted_at=datetime(2026,11,1),external_reference="123",receipt_bytes=b"pdf",receipt_storage_key="")
    assert eligible_batch(batch,item)
    batch.status="Validado"
    assert not eligible_batch(batch,item)


def test_external_rectification_end_to_end_preserves_original(web_case):
    client,db,_,company,employee,*_=web_case
    assert _save_salary(client,company,employee).status_code==303
    item=_saved(db,employee)[0]
    item.status="Aprobado"
    db.commit()
    original=(item.input_json,item.result_json,item.amount,item.status)
    before=original_snapshot(item)
    batch=IntegrationBatch(studio_id=company.studio_id,company_id=company.id,calculation_record_id=item.id,
        authority="REOP",batch_type="Liquidación salarial individual",period=item.reference_period,
        status="Presentado",submitted_at=datetime(2026,11,1),external_reference="ORIG-1",
        receipt_bytes=b"%PDF-1.4\noriginal")
    db.add(batch)
    db.commit()
    page=f"/app/reports/liquidaciones-salarios/{item.id}/external-rectifications"
    response=client.get(page)
    assert response.status_code==200
    assert "Nuevo expediente" in response.text
    proposed=before|{"gross":before["gross"]+1000}
    case=create_case(db,item_id=item.id,batch_id=batch.id,allowed_company_ids=[company.id],
        proposed=proposed,reason="Diferencia documentada en el recibo original",actor="test")
    db.commit()
    case_id=case.id
    assert case.status=="Pendiente"
    with pytest.raises(ValueError,match="Ya existe"):
        create_case(db,item_id=item.id,batch_id=batch.id,allowed_company_ids=[company.id],
            proposed=proposed,reason="Diferencia documentada en el recibo original",actor="test")
    with pytest.raises(ValueError,match="no encontrado"):
        record_outcome(db,case_id=case_id,item_id=item.id,allowed_company_ids=[],
            outcome="Aceptada",reference="RECT-1",official_date=date(2026,11,2),evidence=b"%PDF-1.4\nrectificada",
            actor="test",today=date(2026,12,3))
    record_outcome(db,case_id=case_id,item_id=item.id,allowed_company_ids=[company.id],
        outcome="Aceptada",reference="RECT-1",official_date=date(2026,11,2),evidence=b"%PDF-1.4\nrectificada",
        actor="test",today=date(2026,12,3))
    db.commit()
    db.expire_all()
    assert (item.input_json,item.result_json,item.amount,item.status)==original
    assert batch.status=="Presentado" and batch.external_reference=="ORIG-1"
    saved=db.get(ExternalSalaryRectification,case_id)
    assert saved.status=="Aceptada" and len(saved.receipt_sha256)==64
    downloaded=client.get(f"{page}/{case_id}/receipt")
    assert downloaded.status_code==200 and downloaded.content==saved.receipt_bytes
    with pytest.raises(ValueError,match="pendiente"):
        record_outcome(db,case_id=case_id,item_id=item.id,allowed_company_ids=[company.id],
            outcome="Rechazada",reference="RECT-2",official_date=date(2026,11,3),evidence=b"%PDF-1.4\nsegunda",
            actor="test",today=date(2026,12,3))


def test_accepted_external_replacement_is_exact_and_preserves_original(web_case):
    client,db,_,company,employee,*_=web_case
    assert _save_salary(client,company,employee).status_code==303
    original=_saved(db,employee)[0]
    original.status="Aprobado"
    db.commit()
    initial=(original.input_json,original.result_json,original.amount)
    # A separate unapproved calculation establishes the proposed amounts.
    assert _save_salary(client,company,employee,salary_value="3600000").status_code==303
    proposal=_saved(db,employee)[-1]
    proposed=original_snapshot(proposal)
    batch=IntegrationBatch(studio_id=company.studio_id,company_id=company.id,calculation_record_id=original.id,
        authority="REOP",batch_type="Liquidación salarial individual",period=original.reference_period,
        status="Presentado",submitted_at=datetime(2026,11,1),external_reference="ORIG-2",
        receipt_bytes=b"%PDF-1.4\\noriginal")
    db.add(batch)
    db.commit()
    case=create_case(db,item_id=original.id,batch_id=batch.id,allowed_company_ids=[company.id],
        proposed=proposed,reason="Rectificación documentada de la base salarial",actor="test")
    db.commit()
    extras=dict(rectifies_record_id=str(original.id),
        rectification_reason="Rectificación documentada de la base salarial",external_rectification_confirmed="on")
    assert _save_salary(client,company,employee,salary_value="3600000",**extras).status_code==409
    record_outcome(db,case_id=case.id,item_id=original.id,allowed_company_ids=[company.id],
        outcome="Aceptada",reference="RECT-2",official_date=date(2026,11,2),evidence=b"%PDF-1.4\\naceptada",
        actor="test",today=date(2026,12,3))
    db.commit()
    assert _save_salary(client,company,employee,salary_value="3700000",**extras).status_code==409
    response=_save_salary(client,company,employee,salary_value="3600000",**extras)
    assert response.status_code==303,response.text[:400]
    correction=_saved(db,employee)[-1]
    csrf=token(client,f"/app/liquidaciones/{correction.id}")
    response=client.post(f"/app/calculations/{correction.id}/status",data={"csrf_token":csrf,"status":"Aprobado"},follow_redirects=False)
    assert response.status_code==303,response.text[:400]
    db.expire_all()
    assert original.status=="Rectificado" and correction.status=="Aprobado"
    assert (original.input_json,original.result_json,original.amount)==initial
    assert batch.status=="Presentado"
    assert client.post(f"/app/reports/liquidaciones-salarios/{correction.id}/reop/prepare",
        data={"csrf_token":csrf},follow_redirects=False).status_code==409
