from datetime import date
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest
from app.models import Base,Studio,Company,Employee,Vacation
from app.settlement_vacation_balance import proposal,verify_selection
from app.labor_calculator import CalculationError

def test_verified_vacations_and_stale_snapshot():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="Vacation test");db.add(studio);db.flush()
        c=Company(studio_id=studio.id,legal_name="A",ruc="1");db.add(c);db.flush()
        e=Employee(company_id=c.id,full_name="Example",document_number="1",admission_date=date(2025,1,1));db.add(e);db.flush()
        end=date(2026,9,1)
        assert not proposal(db,e,end,"dismissal")["available"]
        v=Vacation(employee_id=e.id,period_year=2026,entitled_days=12,used_days=6,status="Completada",
            start_date=date(2026,2,1),end_date=date(2026,2,7),paid_amount=600000,payment_date=date(2026,1,31))
        db.add(v);db.commit()
        p=proposal(db,e,end,"dismissal")
        assert p["available"] and p["double"]==6 and p["simple"]==0
        data=dict(kind="settlement",start_date="2025-01-01",end_date=end.isoformat(),reason="dismissal",
            vacation_balance_confirmed="on",vacation_balance_fingerprint=p["fingerprint"])
        verify_selection(db,e,data,apply=True)
        assert data["double_days"]=="6"
        verify_selection(db,e,data)
        v.used_days=7;db.commit()
        with pytest.raises(CalculationError):verify_selection(db,e,data)
    engine.dispose()


def test_scoped_dos_source_requires_exact_unique_confirmed_movement():
    import json
    from types import SimpleNamespace as Row
    from app.legacy_vacation_import import EVENT_TYPE, MARKER, SOURCE
    from app.settlement_vacation_balance import match_legacy_vacation_sources
    start,end=date(2024,1,1),date(2025,1,1)
    goce,finish=date(2025,2,1),date(2025,2,12)
    record=Row(id=1,status="Completada",start_date=goce,end_date=finish,used_days=12,paid_amount=None)
    context={1:dict(state="Vínculo confirmado",period_id=10,period_from=start,period_to=end)}
    data=dict(source=SOURCE,period_from=start.isoformat(),period_to=end.isoformat(),vacation_start=goce.isoformat(),
              vacation_end=finish.isoformat(),days=12)
    event=Row(id=5,effective_date=goce,event_type=EVENT_TYPE,detail=MARKER+json.dumps(data))
    matched,errors=match_legacy_vacation_sources([event],[record],context)
    assert matched=={5:(1,10)} and not errors and record.paid_amount is None
    assert match_legacy_vacation_sources([event],[record],{})[1]
    bad=Row(**(vars(event)|{"id":6,"detail":MARKER+json.dumps(data|{"days":11})}))
    assert match_legacy_vacation_sources([bad],[record],context)[1]
    duplicate=Row(**(vars(event)|{"id":7}))
    assert match_legacy_vacation_sources([event,duplicate],[record],context)[1]
    other=Row(**(vars(record)|{"id":2}))
    assert match_legacy_vacation_sources([event],[record,other],context|{2:context[1]})[1]
