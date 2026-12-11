from datetime import date

from app.vacation_planning import calendar_range


def test_vacation_dates_cross_year_and_exclude_holidays():
    # Christmas and New Year's Day, Sundays excluded on six-day reference.
    result = calendar_range(date(2026,12,21), quantity=12)
    assert result == {"days":12,"end":"2027-01-05","start_valid":True}
    result = calendar_range(date(2026,12,23), date(2027,1,8))
    assert result["days"] == 13
    assert result["start_valid"] is False


def test_monday_holiday_start():
    assert calendar_range(date(2026,12,9),quantity=6)["start_valid"]
    assert not calendar_range(date(2026,12,8),quantity=6)["start_valid"]
