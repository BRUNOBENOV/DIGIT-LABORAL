"""National holidays under Law 7544/2025; year-specific decrees are explicit."""
from datetime import date, timedelta

LAW_SOURCE = "Ley 7544/2025, arts. 1–4"
FIXED = {
    (1, 1): "Año Nuevo",
    (3, 1): "Héroes de la Patria",
    (5, 1): "Día del Trabajador",
    (5, 14): "Independencia",
    (5, 15): "Independencia",
    (6, 12): "Paz del Chaco",
    (6, 20): "Jura de la Constitución",
    (8, 15): "Fundación de Asunción",
    (9, 29): "Batalla de Boquerón",
    (12, 8): "Caacupé",
    (12, 25): "Navidad",
}
MOVABLE = {(3, 1), (6, 12), (6, 20), (9, 29)}


def easter_sunday(year):
    """Gregorian computus (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


# Store only published national decrees. Each transfer is (original, observed,
# decree reference); each extra is (observed, description, decree reference).
# No public-sector-only asueto belongs here.
DECREES = {
    2027: {"transfers": (), "extras": ()},
}


def national_holidays(year, decrees=None):
    """Baseline by law, adjusted only by explicit, validated decree records."""
    if not 2027 <= year <= 9998:
        raise ValueError("Calendario legal base disponible desde 2027.")
    holidays = {date(year, month, day): name for (month, day), name in FIXED.items()}
    easter = easter_sunday(year)
    holidays[easter - timedelta(days=3)] = "Jueves Santo"
    holidays[easter - timedelta(days=2)] = "Viernes Santo"
    changes = DECREES.get(year, {}) if decrees is None else decrees
    seen = set()
    for original, observed, decree in changes.get("transfers", ()):
        if (original.year != year or observed.year != year or
                (original.month, original.day) not in MOVABLE or original in seen or
                original not in holidays or observed in holidays or observed.weekday() != 0 or
                not 1 <= abs((observed - original).days) <= 7 or not str(decree).strip()):
            raise ValueError("Traslado de feriado inválido; revisar decreto.")
        seen.add(original)
        holidays[observed] = f"{holidays.pop(original)} ({decree})"
    extras = changes.get("extras", ())
    if len(extras) > 3:
        raise ValueError("Más de tres feriados adicionales por decreto.")
    for observed, description, decree in extras:
        if observed.year != year or observed in holidays or not str(decree).strip() or not str(description).strip():
            raise ValueError("Feriado adicional inválido; revisar decreto.")
        holidays[observed] = f"{description} ({decree})"
    return holidays
