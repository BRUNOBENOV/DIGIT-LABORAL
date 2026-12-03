from datetime import date
from types import SimpleNamespace as NS

import pytest

from app.labor_calculator import calculate, settlement_projection, CalculationError
from app.recognized_seniority import verify_monetary_seniority
from tests.test_settlement_legal_cases import settlement_data, earning_amount


def test_monetary_engine_uses_verified_date_without_changing_physical_dates():
    data=settlement_data(start_date="2025-01-01",end_date="2025-07-02")
    physical=calculate(data)
    recognized=calculate(data,recognized_start=date(2019,1,1))
    assert earning_amount(physical,"Indemnización ordinaria por antigüedad")==1500000
    assert earning_amount(recognized,"Indemnización ordinaria por antigüedad")==10500000
    assert earning_amount(recognized,"Indemnización por preaviso no cumplido")==6000000
    facts={row["label"]:row["value"] for row in recognized["facts"]}
    assert facts["Ingreso"]=="01/01/2025"
    assert facts["Antigüedad reconocida desde"]=="01/01/2019"
    assert facts["Días calendario del vínculo"]=="183"
    assert not recognized["partial"]
    assert calculate(data|{"recognized_start":"2019-01-01"})["net"]==physical["net"]


def test_recognized_stability_and_invalid_date():
    data=settlement_data(start_date="2025-01-01",end_date="2025-07-02")
    assert settlement_projection(data,recognized_start=date(2010,1,1))["stability_detected"]
    with pytest.raises(CalculationError):
        settlement_projection(data,recognized_start=date(2025,2,1))


def test_continuity_requires_documentary_confirmation():
    selected=NS(id=2,admission_date=date(2025,1,1),seniority_from=date(2019,1,1))
    with pytest.raises(ValueError,match="revisión jurídica"):
        verify_monetary_seniority(None,None,selected,[],{})
    data=dict(seniority_reviewed="on",seniority_review_reason="Continuidad y pagos previos revisados")
    with pytest.raises(ValueError,match="conciliación manual"):
        verify_monetary_seniority(None,None,selected,[],data|{"vacation_balance_confirmed":"on"})
    with pytest.raises(ValueError,match="historial efectivo"):
        verify_monetary_seniority(None,None,selected,[],data)
