from datetime import date
from types import SimpleNamespace

from app.mov_operational_import import simple_mov_amounts, salary_snapshot


def source(**overrides):
    values = {"MONEDA": "Gs.", "SALARI": "3000000", "DESIPS": "270000",
              "PATIPS": "495000", "HOR050": "0", "COMREM": "0"}
    values.update(overrides)
    return {"period": "2026-01", "source_hash": "a" * 64,
            "warnings": [], "values": values}


def test_simple_mov_preserves_amount_and_ips():
    assert simple_mov_amounts(source()) == (3000000, 270000)
    assert simple_mov_amounts(source(DESIPS="0", PATIPS="0")) == (3000000, 0)


def test_mov_rejects_ambiguous_extra_and_invalid_money():
    assert simple_mov_amounts(source(HOR050="4000")) is None
    assert simple_mov_amounts(source(DESIPS="1000")) is None
    assert simple_mov_amounts(source(SALARI="3000000.50")) is None
    assert simple_mov_amounts(source(MONEDA="USD")) is None
    assert simple_mov_amounts(source(DESIPS="")) is None


def test_snapshot_is_not_payment_and_retains_original():
    company = SimpleNamespace(id=10, legal_name="Empresa ficticia")
    employee = SimpleNamespace(id=11, company=company, full_name="Trabajador ficticio")
    event = SimpleNamespace(id=12, employee=employee, effective_date=date(2026, 1, 1))
    data = source()
    inputs, result = salary_snapshot(event, data, (3000000, 270000), 123)
    assert result["gross"] == 3000000
    assert result["net"] == 2730000
    assert result["discounts"] == 270000
    assert inputs["legacy_mov_original"] == data["values"]
    assert inputs["employment_period_id"] == "123"
    assert result["employment_period_id"] == 123
    assert "payment_date" not in inputs
    assert "hours_worked" not in inputs
