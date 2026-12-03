from datetime import date

import pytest

from app.labor_calculator import seniority_projection, CalculationError


def test_recognized_seniority_is_not_latest_admission():
    recognized = date(2016, 11, 1)
    current_admission = date(2026, 1, 1)
    cut = date(2026, 11, 1)
    legal = seniority_projection(recognized, cut)
    physical = seniority_projection(current_admission, cut)
    assert legal["years"] == 10
    assert legal["stability_threshold"]
    assert legal["ordinary_days"] == 150
    assert not physical["stability_threshold"]
    assert physical["years"] == 0


def test_six_month_boundary_and_leap_day():
    start = date(2020, 2, 29)
    assert seniority_projection(start, date(2025, 8, 29))["units"] == 5
    assert seniority_projection(start, date(2025, 8, 30))["units"] == 6
    assert seniority_projection(start, date(2029, 8, 29))["approaching_stability"]
    assert seniority_projection(start, date(2030, 2, 28))["stability_threshold"]


def test_invalid_cut_rejected():
    with pytest.raises(CalculationError):
        seniority_projection(date(2026, 1, 1), date(2025, 12, 31))
