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
