from datetime import date
import pytest

from app.employee_rehire import propose_rehire


def data():
    return dict(employee_status="Desvinculado", company_status="Activa",
        former_admission=date(2018, 1, 1), former_termination=date(2025, 12, 31),
        new_admission=date(2026, 2, 1), initial_salary=3500000, prior_salary=3000000,
        today=date(2026, 12, 1), exit_status="Efectivo", exit_date=date(2025, 12, 31),
        settlement_status="Pagada")


def test_rehire_proposal_separates_dates_and_salary():
    result = propose_rehire(**data())
    assert result.gap_days == 31
    assert result.prior_salary == 3000000 and result.initial_salary == 3500000
    assert result.former_admission == date(2018, 1, 1)
    assert any("antigüedad" in warning for warning in result.warnings)


@pytest.mark.parametrize("change", [
    {"employee_status":"Activo"}, {"company_status":"Archivada"},
    {"former_termination":None}, {"new_admission":date(2025, 12, 31)},
    {"new_admission":date(2027, 1, 1)}, {"initial_salary":0},
    {"initial_salary":2147483648}, {"exit_status":"Programado"},
    {"exit_date":date(2025, 12, 30)}, {"exit_reason":"death"},
    {"later_salary_exists":True},
])
def test_rehire_preflight_rejects_inconsistent_inputs(change):
    with pytest.raises(ValueError):
        propose_rehire(**(data() | change))


def test_unpaid_settlement_preserved_and_flagged():
    result = propose_rehire(**(data() | {"settlement_status":"Aprobada"}))
    assert any("no está acreditado" in warning for warning in result.warnings)


def test_imported_exit_requires_evidence_review():
    result = propose_rehire(**(data() | {"exit_status":None, "exit_date":None,
        "settlement_status":None}))
    assert any("respaldo del cierre histórico" in warning for warning in result.warnings)
