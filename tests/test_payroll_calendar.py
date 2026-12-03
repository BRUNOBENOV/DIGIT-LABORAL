import pytest
from app.payroll_calendar import calendar_proposal


def test_calendar_decrees_and_weekly_distribution():
    p = calendar_proposal("2026-12")
    assert (p["paid"], p["days"], p["hours"], p["sundays"]) == (30, 24, 192, 4)
    assert [day for day, _ in p["holidays"]] == ["2026-12-07", "2026-12-08", "2026-12-25"]
    assert calendar_proposal("2026-12", 8, 44)["hours"] == 176
    assert calendar_proposal("2026-02")["paid"] == 30
    assert calendar_proposal("2026-09")["holidays"][0][0] == "2026-09-28"
    with pytest.raises(ValueError):
        calendar_proposal("2027-01")
    with pytest.raises(ValueError):
        calendar_proposal("2026-12", 9, 54)
