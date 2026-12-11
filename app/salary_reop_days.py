"""REOP day-count mapping. MTESS salary communication guide (August 2025), p. 4.

Days paid and physical attendance have different meanings. Never infer a
missing paid-day count from salary, calendar or hours, and preserve declared
REOP import values.
"""
from decimal import Decimal


def valid_days(value, maximum=31):
    if value in (None, ""):
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and n == n.to_integral_value() and 0 <= n <= maximum:
            return int(n)
    except (ValueError, TypeError, ArithmeticError):
        pass
    return None


def declared_days(inputs, attendance, *, source=""):
    actual = attendance.get("days_worked")
    if inputs.get("reop_import_sha256") or inputs.get("reop_liquidation_number") or source == "Importación Excel REOP":
        return valid_days(actual)
    basis = str(inputs.get("pay_basis") or "monthly")
    if basis == "monthly" and inputs.get("days_paid") not in (None, ""):
        return valid_days(inputs["days_paid"], 30)
    if basis == "daily":
        return valid_days(actual)
    # Legacy snapshots without a distinct paid-day field: preserve the recorded
    # count rather than inventing 30 or reinterpreting an approved import.
    return valid_days(actual)
