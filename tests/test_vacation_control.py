from datetime import date
from types import SimpleNamespace

from app.vacation_control import annual_control


def movement(**kw):
    return SimpleNamespace(**dict(dict(period_year=2025, status="Completada", entitled_days=12,
        used_days=5, start_date=date(2025, 3, 3), end_date=date(2025, 3, 7),
        paid_amount=None, payment_date=None), **kw))


def test_anniversaries_preserve_legal_scale_and_deadlines():
    rows = annual_control(date(2020, 2, 29), date(2031, 3, 1), [])
    by_year = {r["year"]:r for r in rows}
    assert by_year[2025]["legal_days"] == 12
    assert by_year[2026]["legal_days"] == 18
    assert by_year[2030]["legal_days"] == 18
    assert by_year[2031]["legal_days"] == 30
    assert by_year[2025]["acquired"] == date(2025, 2, 28)
    assert by_year[2025]["deadline"] == date(2025, 8, 29)
    assert by_year[2025]["recorded_balance"] == 0
    assert by_year[2025]["warnings"]


def test_control_does_not_mix_reservations_history_and_used_days():
    rows = annual_control(date(2020, 1, 1), date(2025, 7, 2), [
        movement(), movement(status="Aprobada", used_days=0, entitled_days=4),
        movement(status="Cancelada", used_days=12)])
    r = rows[0]
    assert (r["legal_days"],r["granted"],r["used"],r["scheduled"],r["recorded_balance"]) == (12,16,5,4,11)
    assert any("superpuestas" in x for x in r["warnings"])
    assert any("Plazo" in x for x in r["warnings"])


def test_unacquired_period_never_creates_legal_entitlement():
    r = annual_control(date(2025, 9, 1), date(2026, 1, 1), [movement(period_year=2026)])[0]
    assert r["legal_days"] == 0
    assert r["acquired"] is None
