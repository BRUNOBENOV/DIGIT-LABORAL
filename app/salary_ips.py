"""IPS salary rates. A job title or a REI salary alone cannot prove eligibility.

Source: https://portal.ips.gov.py/sistemas/ipsportal/contenido.php?c=69
Only salaried relationships with both contribution rates are included.
"""
from decimal import Decimal

# Values are percentages, not fractions. Keep strings for exact form round-trips.
REGIMES = {
    "general": ("General y servicio doméstico", "9", "16.5"),
    "magisterio": ("Magisterio oficial · salud", "5.5", "2.5"),
    "ande": ("ANDE", "6", "12"),
    "ministerio_publico": ("Ministerio Público", "3", "6.5"),
}


def regime_options():
    return [(key, f"{name} · {worker.replace('.', ',')} % / {employer.replace('.', ',')} %")
            for key, (name, worker, employer) in REGIMES.items()]


def verify_regime(code, worker, employer, reference):
    """Validate an explicit choice without overriding a conflicting saved rate."""
    if code not in REGIMES and code != "manual":
        raise ValueError("Seleccioná un régimen IPS válido.")
    if code != "general" and len(str(reference or "").strip()) < 3:
        raise ValueError("Identificá el respaldo del régimen especial en el criterio IPS.")
    if code == "manual":
        if worker <= 0 or employer < 0:
            raise ValueError("Revisá ambas tasas del régimen IPS documentado.")
        return "Otro régimen documentado"
    name, personal, employer_rate = REGIMES[code]
    if (worker, employer) != (Decimal(personal), Decimal(employer_rate)):
        raise ValueError("Las tasas obrera y patronal no coinciden con el régimen IPS seleccionado.")
    return name
