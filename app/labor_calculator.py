"""Motor de liquidaciones PY. Importes en guaraníes, redondeo comercial por concepto."""
from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from .labor_wage_rules import minimum_wage_for_period
from .settlement_presets import settlement_defaults

VERSION = "2026.12.18"
SOURCE = "Centro laboral"
TITLES = {"salary": "Liquidación de salario", "settlement": "Liquidación de haberes",
          "aguinaldo": "Aguinaldo", "vacation": "Vacaciones", "hours": "Horas y recargos"}
SOURCES = [
    ("Código del Trabajo · Ley N.º 213/93 · arts. 78, 84–102", "https://www.mtess.gov.py/wp-content/uploads/2026/01/Ley_213.pdf"),
    ("Ley N.º 496/95 · modificación del art. 91", "https://www.bacn.gov.py/leyes-paraguayas/2514/ley-n-496-modifica-"),
    ("Estabilidad laboral · Nota técnica MTESS", "https://simel.mtess.gov.py/wp-content/uploads/2025/06/Nota_Tecnica_Estabilidad_Laboral_en_el_Codigo_de_Trabajo.pdf"),
    ("Aportes · IPS", "https://portal.ips.gov.py/sistemas/ipsportal/contenido.php?c=69"),
    ("Base de aporte · IPS", "https://portal.ips.gov.py/sistemas/ipsportal/contenido.php?c=59"),
    ("Vacaciones · MTESS", "https://www.mtess.gov.py/?p=34520"),
    ("Salario mínimo vigente · Resolución MTESS N.º 670/2026", "https://www.mtess.gov.py/?p=36371"),
    ("Salario mínimo anterior · Resolución MTESS N.º 677/2025", "https://www.mtess.gov.py/?p=30682"),
    ("Asignación familiar · Código del Trabajo, arts. 261–268", "https://www.mtess.gov.py/wp-content/uploads/2026/01/Ley_213.pdf"),
    ("Guía MTESS · Liquidación de salarios", "https://www.mtess.gov.py/wp-content/uploads/2025/10/Guia-liquidacion-de-salarios-v1.pdf"),
]
ZERO = Decimal(0)
STABILITY_BASES = {
    "worker_option": "Opción del trabajador por la doble indemnización · arts. 94.2 y 96",
    "incompatibility": "Incompatibilidad probada en juicio · art. 97",
    "establishment_closure": "Extinción del establecimiento sin fuerza mayor · art. 98",
    "closure_reduction": "Cierre total o reducción definitiva comprobados ante el MTESS · art. 99",
}


class CalculationError(ValueError):
    def __init__(self, message, field=""):
        super().__init__(message)
        self.field = field


def amount(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def monthly_salary_amount(salary, days, rounding="commercial"):
    """Shared proration; round only the final proportional salary."""
    base, count = Decimal(str(salary)), Decimal(str(days))
    if (not base.is_finite() or not count.is_finite() or base < 0 or not 0 <= count <= 30
            or rounding not in {"commercial", "ips_truncate"}):
        raise CalculationError("Base, días o criterio de redondeo salarial inválidos.", "days_paid")
    raw = base * count / Decimal("30")
    return amount(raw) if rounding == "commercial" else int(raw.to_integral_value(rounding=ROUND_DOWN))


def aguinaldo_accrual(annual):
    return amount(Decimal(annual) / 12)


def gs(value):
    return f"{amount(value):,}".replace(",", ".")


def gs_basis(value: Decimal) -> str:
    if value == value.to_integral_value():
        return gs(value)
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def clean(value, limit=300):
    return "".join(c for c in str(value or "") if c.isprintable()).strip()[:limit]


def checked(data, key):
    return str(data.get(key, "")).lower() in {"on", "true", "1", "yes"}


def number(data, key, label=None, *, default="0", maximum="100000000000", required=False, decimals=0):
    raw = str(data.get(key, "")).strip()
    label = label or key
    if not raw and required:
        raise CalculationError(f"Completá {label}.", key)
    try:
        value = Decimal(raw or default)
    except (InvalidOperation, ValueError):
        raise CalculationError(f"Revisá {label}: ingresá un número sin separadores de miles.", key)
    if not value.is_finite() or value < 0 or value > Decimal(maximum):
        raise CalculationError(f"Revisá {label}: el valor debe estar entre 0 y {maximum}.", key)
    if value != value.quantize(Decimal(1).scaleb(-decimals)):
        raise CalculationError(f"{label}: se admiten hasta {decimals} decimales.", key)
    return value


def positive(data, key, label=None, *, decimals=0):
    value = number(data, key, label, required=True, decimals=decimals)
    if value <= 0:
        raise CalculationError(f"{label or key} debe ser mayor que cero.", key)
    return value


def read_date(data, key):
    try:
        value = date.fromisoformat(str(data.get(key, "")))
        if not 1900 <= value.year <= 2100:
            raise ValueError
        return value
    except ValueError:
        raise CalculationError("Ingresá una fecha válida entre 1900 y 2100.", key)


def anniversary(start, years=0, months=0):
    index = start.year * 12 + start.month - 1 + years * 12 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(start.day, monthrange(year, month)[1]))


def completed_years(start, end):
    years = end.year - start.year
    return max(0, years - int(end < anniversary(start, years)))


def notice_days(start, end):
    if end < start:
        raise CalculationError("El egreso no puede ser anterior al ingreso.", "end_date")
    from .notice_scale import scale_days
    return scale_days(start, end)


def vacation_days(start, end):
    if end < anniversary(start, 1):
        return 0
    if end <= anniversary(start, 5):
        return 12
    return 18 if end <= anniversary(start, 10) else 30


def seniority_projection(recognized_start, end):
    """Calendar thresholds for an explicitly recognized seniority date.

    This is not an entitlement, payment authorization or determination that
    separate contracts are legally continuous. The caller owns that decision.
    """
    if end < recognized_start:
        raise CalculationError("La fecha de corte es anterior a la antigüedad reconocida.", "end_date")
    years = completed_years(recognized_start, end)
    # Preserve the original anniversary, including leap-day admissions.
    units = years + int(end > anniversary(recognized_start, years=years, months=6))
    return dict(years=years, units=units, ordinary_days=15*units,
                notice_days=notice_days(recognized_start,end),
                stability_threshold=years>=10,
                approaching_stability=anniversary(recognized_start,years=9,months=6)<=end<anniversary(recognized_start,years=10))


def settlement_projection(data, *, recognized_start=None):
    """One authoritative projection for the form and the final calculation.

    A projection never confirms the legal grounds or saves a worker's exit.
    Monthly remuneration remains on base 30; do not import DOS base-26 totals.
    """
    data = settlement_defaults(data)
    if "pay_basis" in data and not str(data.get("pay_basis") or "").strip():
        raise CalculationError(
            "Seleccioná si el trabajador es mensualizado o jornalero antes de calcular.",
            "pay_basis",
        )
    start, end = read_date(data, "start_date"), read_date(data, "end_date")
    if end < start:
        raise CalculationError("El egreso no puede ser anterior al ingreso.", "end_date")
    if recognized_start is not None and (not isinstance(recognized_start,date) or recognized_start>start):
        raise CalculationError("Antigüedad reconocida incompatible con el ingreso.", "start_date")
    seniority = seniority_projection(recognized_start or start, end)
    years, units = seniority["years"], seniority["units"]
    approaching_stability = seniority["approaching_stability"]
    regime = str(data.get("severance_regime") or "auto")
    if regime not in {"auto", "ordinary", "stability_double"}:
        raise CalculationError("Elegí un régimen de indemnización válido.", "severance_regime")
    reason = str(data.get("reason") or "")
    if reason not in {"dismissal", "resignation", "justified", "worker_justified",
                      "fixed_term_expiration", "mutual_consent", "death", "other"}:
        raise CalculationError("Elegí el motivo de egreso.", "reason")
    if str(data.get("pay_basis") or "monthly") not in {"monthly", "daily"}:
        raise CalculationError("Elegí una modalidad salarial válida.", "pay_basis")
    if regime == "stability_double" and (
        years < 10 or reason != "dismissal" or not checked(data, "indefinite")
        or not checked(data, "trial_completed") or checked(data, "protected")
    ):
        raise CalculationError(
            "La doble indemnización por estabilidad requiere diez años de servicio o más, despido sin causa, "
            "contrato indefinido y prueba cumplida. Una protección adicional requiere revisión de su propio régimen.",
            "severance_regime",
        )
    due = seniority["notice_days"]
    applicable = reason in {"dismissal", "worker_justified"}
    served = number(data, "notice_served", "días de preaviso cumplidos", maximum=str(due)) if applicable else ZERO
    average = number(data, "average_salary", "promedio salarial", decimals=2) if applicable else ZERO
    if not applicable:
        status = "not_applicable"
    elif checked(data, "protected") or not checked(data, "indefinite"):
        status = "special"
    elif not checked(data, "trial_completed"):
        status = "probation"
    elif regime == "stability_double":
        documented = (checked(data, "stability_confirmed") and data.get("stability_basis") in STABILITY_BASES
                      and len(clean(data.get("stability_evidence"), 600)) >= 10)
        status = ("stability_double_pending" if str(data.get("settlement_preset_version")) == "2" and not documented
                  else "stability_double")
    elif years >= 10 and regime == "ordinary":
        status = "ordinary_reference"
    elif years >= 10:
        status = "review"
    else:
        status = "ordinary"
    multiplier = 2 if status in {"stability_double", "stability_double_pending"} else 1 if status in {"ordinary", "ordinary_reference"} else 0
    days = 15 * units * multiplier if multiplier else 0 if not applicable else None
    payable = int(Decimal(due) - served)
    if multiplier and str(data.get("pay_basis") or "monthly") == "daily":
        # La proyección debe mostrar días aun sin evidencia; jamás presentar
        # dinero sin una base acreditada. calculate() valida antes de emitir.
        daily_base = number(data, "indemnity_daily_base", "base diaria indemnizatoria", decimals=2)
        if len(clean(data.get("indemnity_daily_evidence"), 300)) < 12:
            daily_base = ZERO
    else:
        daily_base = average / Decimal("30")
    return dict(
        years=years, stability_detected=years >= 10,
        stability_risk_window=approaching_stability and reason in {"dismissal", "justified"},
        units=units, ordinary_days=15 * units, days=days,
        multiplier=multiplier, status=status, notice_due=due,
        notice_served=int(served), notice_payable=payable if multiplier else 0 if not applicable else None,
        average=str(average), daily_base=f"{daily_base:,.2f}".translate(str.maketrans(",.", ".,")),
        severance=amount(daily_base * days) if multiplier and daily_base else 0 if not applicable else None,
        notice=amount(daily_base * payable) if multiplier and daily_base else 0 if not applicable else None,
    )


def calculate(data, *, judicial_evidence_verified=False, recognized_start=None):
    data = settlement_defaults(data)
    kind = data.get("kind", "salary")
    if kind not in TITLES:
        raise CalculationError("Elegí un tipo de cálculo válido.", "kind")
    if kind == "settlement" and "pay_basis" in data and not str(data.get("pay_basis") or "").strip():
        raise CalculationError(
            "Confirmá la modalidad salarial real antes de liquidar; el legajo no la especifica.",
            "pay_basis",
        )
    issued = read_date(data, "issued_date")
    identity = {key: clean(data.get(key), 180) for key in
                ("employer", "ruc", "employee", "ci", "position", "prepared_by", "payment_method", "reference")}
    result = dict(kind=kind, title=TITLES[kind], engine_version=VERSION, identity=identity,
                  issued_date=issued.strftime("%d/%m/%Y"), period="", earnings=[], deductions=[],
                  facts=[], warnings=[], notes=[], sources=SOURCES, partial=False,
                  status="Borrador · pendiente de revisión, pago y firma",
                  copies=2 if checked(data, "two_copies") else 1, employer_contribution=0)
    earnings, deductions = result["earnings"], result["deductions"]

    def add(label, value, formula="", legal="", deduction=False):
        value = amount(value)
        if value:
            (deductions if deduction else earnings).append(
                dict(label=label, amount=value, formula=formula, legal=legal))

    def fact(label, value):
        result["facts"].append(dict(label=label, value=str(value)))

    # Old snapshots did not store this rule identifier. Keep their economic
    # reproduction intact; new salary forms explicitly select the dated rules.
    salary_legal_2026 = kind == "salary" and data.get("salary_legal_rule") == "2026-11-30"
    protected = 0
    proposed_ips_base = 0
    salary = ZERO
    if kind in {"salary", "settlement", "vacation"}:
        # En jornalero, el jornal pactado es suficiente para liquidar:
        # la referencia mensual (jornal × 26) sirve solo para otros
        # controles del motor, NO se suma ni se utiliza como sueldo fijo.
        daily_basis = kind in {"salary", "settlement", "vacation"} and str(data.get("pay_basis") or "monthly") == "daily"
        explicit_jornal = str(data.get("daily_rate") or "").strip()
        reference_monthly = str(data.get("salary") or "").strip()
        if daily_basis and explicit_jornal:
            # El jornal contractual, no un supuesto sueldo mensual, determina las
            # jornadas pendientes y el valor vacacional en el egreso.
            salary = positive(data, "daily_rate", "jornal pactado") * Decimal("26")
        elif daily_basis and kind == "settlement":
            raise CalculationError("Ingresá el jornal real pactado para la liquidación final.", "daily_rate")
        else:
            salary = positive(data, "salary", "salario mensual")
    if kind in {"salary", "settlement"}:
        pay_basis = str(data.get("pay_basis") or "monthly")
        if pay_basis not in {"monthly", "daily"}:
            raise CalculationError("Elegí una modalidad salarial válida.", "pay_basis")
        max_days = "31" if pay_basis == "daily" else "30"
        days = number(data, "days_paid", "días remunerados", required=True, maximum=max_days)
        daily_rate = ZERO
        if kind == "salary" and pay_basis == "daily" and str(data.get("ips_salary_reference") or "").strip():
            raise CalculationError(
                "La conciliación del salario real IPS se admite solo para mensualizados; "
                "en jornaleros se respeta el jornal pactado.",
                "ips_salary_reference",
            )
        if pay_basis == "daily":
            daily_rate = (positive(data, "daily_rate", "jornal pactado")
                          if str(data.get("daily_rate") or "").strip()
                          else salary / Decimal("26"))
            add("Jornales del período", daily_rate * days,
                f"Gs. {daily_rate:.4f} × {days} jornadas",
                "Jornal pactado o referencia mensual / 26; confirmar asistencia y contrato")
            fact("Modalidad salarial", "Jornalero · jornal real por jornada; 26 es solo referencia mensual")
            fact("Jornal diario aplicado", f"Gs. {daily_rate:.4f}")
            if days > 26:
                result["warnings"].append(
                    "Se cargaron más de 26 jornadas remuneradas a jornal. Verificá el registro de asistencia, descansos, feriados y pagos antes de aprobar."
                )
        else:
            # El motor conserva el redondeo comercial por defecto. Para
            # conciliar con el salario REAL de una planilla IPS verificada,
            # solo se admite el importe truncado al guaraní (diferencia
            # matemática de como máximo 1 Gs.) y únicamente en salario
            # mensual. No se alteran otros haberes, egresos ni jornaleros.
            raw_salary = (salary * days) / Decimal("30")
            rounded_salary = monthly_salary_amount(salary, days)
            salary_to_pay = rounded_salary
            rounding_method = str(data.get("monthly_proration_rounding") or "commercial").strip()
            if kind == "salary" and rounding_method not in {"commercial", "ips_truncate"}:
                raise CalculationError(
                    "Criterio de redondeo salarial desconocido. Revisá el cálculo.",
                    "monthly_proration_rounding",
                )
            if kind == "salary" and rounding_method == "ips_truncate":
                salary_to_pay = monthly_salary_amount(salary, days, "ips_truncate")
                if salary_to_pay != rounded_salary:
                    fact("Diferencia por truncamiento del salario mensual",
                         f"Gs. {salary_to_pay - rounded_salary:+d}")
                    result["notes"].append(
                        "Salario mensual proporcional: importe calculado con divisor 30, "
                        "sin redondeos intermedios y truncado al guaraní final para "
                        "compatibilidad con la planilla IPS. "
                        f"Diferencia frente al redondeo comercial: {salary_to_pay - rounded_salary:+d} Gs. "
                        "El salario imponible IPS y sus mínimos se revisan por separado."
                    )
            # Compatibilidad de lectura para snapshots creados antes de retirar
            # el campo manual: se reproducen al aprobar, sin cambiar su historia.
            ips_reference = (str(data.get("ips_salary_reference") or "").strip()
                             if kind == "salary" and rounding_method == "commercial" else "")
            if ips_reference:
                ips_salary = int(number(data, "ips_salary_reference", "salario real declarado en IPS"))
                truncated_salary = monthly_salary_amount(salary, days, "ips_truncate")
                if ips_salary not in {rounded_salary, truncated_salary}:
                    raise CalculationError(
                        "El salario real de IPS no coincide con el redondeo comercial ni con el "
                        "truncamiento del salario mensual. Revisá el salario, los días y el "
                        "campo «Salario Real» (no «Salario a Pagar») de IPS.",
                        "ips_salary_reference",
                    )
                salary_to_pay = ips_salary
                fact("Salario real informado en IPS", f"Gs. {gs(ips_salary)}")
                if ips_salary != rounded_salary:
                    fact("Diferencia de redondeo conciliada con IPS", f"Gs. {ips_salary - rounded_salary:+d}")
                    result["notes"].append(
                        "Conciliación de redondeo del salario mensual con el importe real de IPS "
                        f"informado por el usuario: Gs. {gs(rounded_salary)} (redondeo comercial) "
                        f"→ Gs. {gs(ips_salary)} (truncamiento), "
                        f"diferencia {ips_salary - rounded_salary:+d} Gs. "
                        "Revisar la planilla IPS antes de aprobar."
                    )
                else:
                    result["notes"].append(
                        "El salario real de IPS informado por el usuario coincide con el "
                        "cálculo salarial. Verificar el respaldo antes de aprobar."
                    )
            add("Salario del período", salary_to_pay,
                f"Gs. {gs(salary)} / 30 × {days} días"
                + (" · criterio proporcional truncado al guaraní" if kind == "salary"
                   and rounding_method == "ips_truncate" else
                   " · conciliado con salario real IPS" if ips_reference else ""),
                "Base mensual")
            fact("Modalidad salarial", "Mensualizado · divisor 30")
        fact("Días remunerados", days)
        if kind == "settlement" and pay_basis == "daily" and days > 26:
            result["warnings"].append("Revisá los jornales pendientes superiores a 26; conciliá asistencia y pagos anteriores.")
        if kind == "salary":
            period = str(data.get("month", ""))
            try:
                if len(period) != 7:
                    raise ValueError
                date.fromisoformat(period + "-01")
            except ValueError:
                raise CalculationError("Seleccioná el mes liquidado.", "month")
            result["period"] = period
            period_date = date.fromisoformat(period + "-01")
            calendar_days = monthrange(period_date.year, period_date.month)[1]
            if data.get("period_start") or data.get("period_end"):
                try:
                    actual_start = date.fromisoformat(str(data.get("period_start") or ""))
                    actual_end = date.fromisoformat(str(data.get("period_end") or ""))
                    if actual_start.strftime("%Y-%m") != period or actual_end.strftime("%Y-%m") != period or actual_end < actual_start:
                        raise ValueError
                except ValueError:
                    raise CalculationError("Completá ambas fechas reales dentro del mes liquidado, en orden de inicio y fin.", "period_start")
                calendar_days = (actual_end - actual_start).days + 1
            # Un mensualizado conserva divisor 30 incluso en febrero. Las
            # jornadas reales y el jornal no pueden exceder el calendario.
            if pay_basis == "daily" and days > calendar_days:
                raise CalculationError("Los jornales remunerados exceden los días calendario del período liquidado.", "days_paid")
            worked_days = None
            if str(data.get("days_worked", "")).strip():
                worked_days = number(data, "days_worked", "jornadas efectivamente trabajadas", maximum=str(calendar_days))
                fact("Jornadas trabajadas", worked_days)
            else:
                result["warnings"].append("Completá las jornadas trabajadas antes de firmar el recibo (art. 235).")
            if str(data.get("hours_worked", "")).strip():
                # Límite físico, no jornada legal: no se puede afirmar una
                # duración de trabajo ordinario superior al tiempo observado.
                max_hours = calendar_days * 24 if worked_days is None else int(worked_days) * 24
                fact("Horas ordinarias trabajadas", number(data, "hours_worked", "horas ordinarias trabajadas", maximum=str(max_hours), decimals=2))
        if kind == "salary":
            period_categories = str(data.get("minimum_wage_category") or "general_day")
            overtime_components = (
                ("night_premium_hours", "Recargo nocturno ordinario (30 % adicional)", Decimal("0.30"), "day", "premium"),
                ("day_extra_hours", "Horas extraordinarias diurnas (mínimo 50 %)", Decimal("1.50"), "day", "full"),
                ("night_extra_hours", "Horas extraordinarias nocturnas (100 %)", Decimal("2.00"), "night", "full"),
                ("holiday_hours", "Recargo por trabajo en feriado (100 % adicional)", Decimal("1.00"), "day", "premium"),
            )
            quantities = {
                key: number(data, key, label, maximum="744", decimals=6)
                for key, label, _factor, _base_type, _payment_type in overtime_components
            }
            total_component_hours = sum(quantities.values(), ZERO)
            if salary_legal_2026:
                extra_hours = quantities["day_extra_hours"] + quantities["night_extra_hours"]
                if worked_days is not None and extra_hours > worked_days * 3:
                    result["warnings"].append(
                        "Horas extraordinarias superiores a tres por jornada declarada. "
                        "Revisá marcaciones, límites semanales y excepciones (arts. 201 y 202); "
                        "las horas efectivamente trabajadas deben remunerarse."
                    )
                if quantities["holiday_hours"] and pay_basis == "daily":
                    result["warnings"].append(
                        "Feriados a jornal: el importe calculado es solo el recargo del 100%. "
                        "Confirmá que la remuneración ordinaria de esas horas ya integra los jornales pagados."
                    )
            manual_overtime = number(data, "overtime", "ajuste manual de horas extras")
            if total_component_hours and manual_overtime:
                raise CalculationError(
                    "Elegí cargar las horas por tipo o registrar un importe manual excepcional; no se pueden combinar porque duplicarían haberes.",
                    "overtime"
                )
            has_day_components = any(quantities[key] for key, _label, _factor, base_type, _payment_type in overtime_components if base_type == "day")
            has_night_components = any(quantities[key] for key, _label, _factor, base_type, _payment_type in overtime_components if base_type == "night")
            raw_day_base = str(data.get("overtime_day_hourly_base", "")).strip()
            raw_night_base = str(data.get("overtime_night_hourly_base", "")).strip()
            day_base = None
            night_base = None
            if has_day_components:
                if raw_day_base:
                    day_base = number(data, "overtime_day_hourly_base", "valor de hora diurna", decimals=4)
                elif period_categories == "general_day":
                    day_base = daily_rate / Decimal("8") if pay_basis == "daily" else salary / Decimal("240")
                elif period_categories == "general_night":
                    day_base = (daily_rate / (Decimal("1.30") * Decimal("8"))
                                if pay_basis == "daily" else salary / (Decimal("1.30") * Decimal("240")))
                else:
                    raise CalculationError(
                        "Para esta escala salarial debés ingresar la base horaria diurna revisada en «Bases horarias y ajustes excepcionales».",
                        "overtime_day_hourly_base"
                    )
                if day_base <= ZERO:
                    raise CalculationError("La base horaria diurna debe ser mayor que cero.", "overtime_day_hourly_base")
                fact("Base horaria diurna aplicada", f"Gs. {day_base:.4f}")
            if has_night_components:
                if raw_night_base:
                    night_base = number(data, "overtime_night_hourly_base", "valor de hora nocturna", decimals=4)
                elif period_categories == "general_day":
                    night_base = (daily_rate * Decimal("1.30") / Decimal("7")
                                  if pay_basis == "daily" else salary * Decimal("1.30") / Decimal("210"))
                elif period_categories == "general_night":
                    night_base = daily_rate / Decimal("7") if pay_basis == "daily" else salary / Decimal("210")
                else:
                    raise CalculationError(
                        "Para esta escala salarial debés ingresar la base horaria nocturna revisada en «Bases horarias y ajustes excepcionales».",
                        "overtime_night_hourly_base"
                    )
                if night_base <= ZERO:
                    raise CalculationError("La base horaria nocturna debe ser mayor que cero.", "overtime_night_hourly_base")
                fact("Base horaria nocturna aplicada", f"Gs. {night_base:.4f}")
            if quantities["night_premium_hours"] and period_categories == "general_night":
                raise CalculationError(
                    "El salario de la escala nocturna ya incorpora el recargo nocturno ordinario. No lo sumes de nuevo; revisá la base salarial antes de cambiar la escala.",
                    "night_premium_hours"
                )
            if total_component_hours:
                for key, label, factor, base_type, payment_type in overtime_components:
                    quantity = quantities[key]
                    if not quantity:
                        continue
                    hourly_base = day_base if base_type == "day" else night_base
                    description = (
                        "Solo adicional sobre el salario mensual" if payment_type == "premium"
                        else "Pago de la hora extraordinaria, incluida su remuneración ordinaria"
                    )
                    add(
                        label, hourly_base * quantity * factor,
                        f"Gs. {hourly_base} × {quantity} × {factor}",
                        description + "; verificar jornada, base, solapamientos y régimen aplicable."
                    )
                if quantities["holiday_hours"] and (
                    quantities["night_premium_hours"] or quantities["day_extra_hours"] or quantities["night_extra_hours"]
                ):
                    result["warnings"].append(
                        "Se cargaron horas feriadas junto con otras categorías horarias. Verificá que no representen las mismas horas y revisá la acumulación legal de recargos antes de aprobar."
                    )
            elif manual_overtime:
                manual_type = str(data.get("overtime_manual_type") or "")
                documented_hours = number(data, "overtime_manual_hours", "cantidad de horas extras manuales", maximum="744", decimals=6)
                evidence = clean(data.get("overtime_manual_evidence"), 300)
                if manual_type and manual_type not in {"day", "night"}:
                    raise CalculationError("Seleccioná una clasificación válida de horas extras manuales.", "overtime_manual_type")
                if manual_type and (documented_hours <= 0 or len(evidence) < 10):
                    raise CalculationError(
                        "Para clasificar el importe manual completá horas extras reales y referencia del respaldo (mínimo 10 caracteres).",
                        "overtime_manual_hours",
                    )
                if not manual_type and documented_hours:
                    raise CalculationError("Clasificá las horas extras manuales como diurnas o nocturnas.", "overtime_manual_type")
                label = {
                    "day": "Horas extraordinarias diurnas (mínimo 50 %)",
                    "night": "Horas extraordinarias nocturnas (100 %)",
                }.get(manual_type, "Horas extras (importe manual)")
                add(label, manual_overtime,
                    f"Importe documentado · {documented_hours} horas · {evidence}" if manual_type
                    else "Importe manual informado sin clasificación",
                    "No se suma otra vez al importe calculado por horas")
                if not manual_type:
                    result["warnings"].append(
                        "Se utilizó un importe manual de horas extras sin cantidad, tipo y respaldo documental. "
                        "Se puede revisar el recibo, pero la exportación REOP de este concepto quedará bloqueada."
                    )
            elif str(data.get("overtime_manual_type") or "").strip() or str(data.get("overtime_manual_hours") or "").strip():
                raise CalculationError("No informes clasificación ni horas manuales si no existe un importe manual.", "overtime")
        else:
            add("Horas extras", number(data, "overtime"), "Importe informado")
        for key, label in (("commissions", "Comisiones"),
                           ("bonuses", "Bonificaciones remunerativas"),
                           ("other_income", "Otros haberes remunerativos")):
            add(label, number(data, key), "Importe informado")
        proposed_ips_base = sum(row["amount"] for row in earnings)
        if kind == "salary":
            category = str(data.get("minimum_wage_category") or "general_day")
            manual_minimum = number(data, "minimum_wage_manual", "mínimo mensual especial")
            wage_rule = minimum_wage_for_period(period, category, manual_minimum)
            minimum = wage_rule.get("amount")

            if minimum:
                fact("Escala de mínimo legal", wage_rule["label"])
                fact("Mínimo legal mensual de referencia", "Gs. " + gs(minimum))
                if wage_rule.get("effective_from"):
                    fact("Vigencia del mínimo usado", wage_rule["effective_from"].strftime("%d/%m/%Y"))
                if pay_basis == "daily" and daily_rate < Decimal(minimum) / Decimal("26"):
                    result["warnings"].append(
                        "El jornal pactado está por debajo del mínimo diario de referencia (mínimo mensual / 26). "
                        "Revisá la categoría, jornada y resolución aplicable antes de aprobar."
                    )
                if salary < minimum:
                    difference = int(minimum) - int(salary)
                    fact("Diferencia de la base frente al mínimo", "Gs. " + gs(difference))
                    result["warnings"].append(
                        f"La base mensual ingresada (Gs. {gs(salary)}) está por debajo del mínimo de referencia "
                        f"(Gs. {gs(minimum)}; diferencia Gs. {gs(difference)}). Verificá la jornada, la categoría "
                        "legal, la escala de la actividad y el período antes de emitir el recibo."
                    )
            elif wage_rule.get("reason") == "manual_required":
                result["warnings"].append(
                    "La actividad seleccionada requiere un mínimo especial. Abrí «Mínimo legal especial» e ingresá "
                    "el importe mensual vigente para esa actividad antes de validar el salario."
                )
            elif wage_rule.get("reason") == "historical_scale_unavailable":
                result["warnings"].append(
                    "No hay una escala automática de salario mínimo cargada para este período anterior a julio de 2025. "
                    "Verificá manualmente la resolución vigente antes de emitir el recibo."
                )
            elif wage_rule.get("reason") == "unknown_category":
                raise CalculationError("Elegí una escala de salario mínimo reconocida.", "minimum_wage_category")

            # MTESS publica una asignación y un límite generales, no el mínimo
            # nocturno, de aprendizaje o de actividad especial del beneficiario.
            family_minimum = (minimum_wage_for_period(period, "general_day").get("amount")
                              if salary_legal_2026 else minimum)
            family_children = number(data, "family_children", "cantidad de hijos con derecho", maximum="20")
            family_manual = number(data, "family", "bonificación familiar manual")
            family_verified = checked(data, "family_right_verified")
            if family_children:
                if not family_verified:
                    result["warnings"].append(
                        "Se declararon hijos para la asignación familiar, pero no se confirmó el derecho, la "
                        "documentación y la comunicación escrita al empleador. No se agregó la asignación automática."
                    )
                    if family_manual:
                        result["warnings"].append(
                            "El importe manual de bonificación familiar no se aplicó porque hay hijos declarados "
                            "sin confirmación documental."
                        )
                elif family_manual:
                    raise CalculationError(
                        "Usá la cantidad de hijos para calcular la asignación familiar automática o el importe manual "
                        "para una excepción, pero no ambos.", "family"
                    )
                elif family_minimum is None:
                    result["warnings"].append(
                        "No se calculó automáticamente la asignación familiar porque no se pudo determinar el mínimo "
                        "legal mensual de referencia para este período y categoría."
                    )
                elif Decimal(proposed_ips_base) > Decimal(family_minimum) * 2:
                    result["warnings"].append(
                        "No se agregó automáticamente la asignación familiar: la base mensual supera el límite de "
                        "dos salarios mínimos indicado en el artículo 263. Verificá la remuneración y el régimen aplicable."
                    )
                else:
                    per_child = amount(Decimal(family_minimum) * Decimal("0.05"))
                    family_total = per_child * int(family_children)
                    add("Bonificación familiar", family_total,
                        f"Gs. {gs(family_minimum)} × 5% × {int(family_children)} hijo(s)",
                        "Arts. 261–268; derecho y comunicación documental confirmados por el liquidador")
                    fact("Hijos con derecho a asignación familiar", int(family_children))
                    fact("Asignación familiar por hijo", "Gs. " + gs(per_child))
                    if salary_legal_2026:
                        protected += family_total
            elif family_manual:
                add("Bonificación familiar manual", family_manual,
                    "Importe ingresado por el liquidador; revisar derecho, vigencia y soporte documental",
                    "Arts. 261–268; revisión manual")
                if salary_legal_2026:
                    protected += int(family_manual)
                result["warnings"].append(
                    "La bonificación familiar fue ingresada manualmente. Verificá el salario mínimo aplicable, "
                    "el límite de remuneración, la comunicación escrita, la documentación y el derecho por cada hijo."
                )
            add("Reintegro de gastos documentados", number(data, "reimbursements"), "Importe informado")

    if kind == "settlement":
        start, end = read_date(data, "start_date"), read_date(data, "end_date")
        settlement_daily = str(data.get("pay_basis") or "monthly") == "daily"
        if end < start:
            raise CalculationError("El egreso no puede ser anterior al ingreso.", "end_date")
        tenure_start = recognized_start or start
        years = completed_years(tenure_start, end)
        months = 0
        while months < 11 and anniversary(tenure_start, years, months + 1) <= end:
            months += 1
        tenure_anchor = anniversary(tenure_start, years, months)
        tenure_days = (end - tenure_anchor).days
        reason = data.get("reason", "")
        reason_labels = {
            "dismissal": "Despido sin causa",
            "resignation": "Renuncia voluntaria",
            "justified": "Despido con causa invocada por el empleador",
            "worker_justified": "Retiro justificado por causa imputable al empleador",
            "fixed_term_expiration": "Vencimiento de contrato a plazo / fin de obra",
            "mutual_consent": "Mutuo consentimiento",
            "death": "Fallecimiento del trabajador",
            "other": "Otra causa o caso especial",
        }
        if reason not in reason_labels:
            raise CalculationError("Elegí el motivo de egreso.", "reason")
        result["period"] = end.isoformat()
        fact("Ingreso", start.strftime("%d/%m/%Y"))
        fact("Egreso", end.strftime("%d/%m/%Y"))
        fact("Años completos", years)
        fact("Antigüedad exacta", f"{years} {('año' if years == 1 else 'años')}, {months} {('mes' if months == 1 else 'meses')} y {tenure_days} {('día' if tenure_days == 1 else 'días')}")
        fact("Días calendario del vínculo", (end - start).days + 1)
        fact("Motivo declarado", reason_labels[reason])

        if recognized_start is not None and recognized_start != start:
            fact("Antigüedad reconocida desde", recognized_start.strftime("%d/%m/%Y"))
            result["notes"].append("Antigüedad jurídica reconocida: se utiliza para indemnización y preaviso; no cambia las fechas del vínculo ni presume saldos vacacionales.")
        projection = settlement_projection(data, recognized_start=recognized_start)
        double_confirmed = projection["status"] == "stability_double"
        double_pending = projection["status"] == "stability_double_pending"
        judicial_reviewed = False
        ordinary_reference = projection["status"] == "ordinary_reference"
        if double_confirmed or (double_pending and checked(data, "stability_confirmed")):
            basis = str(data.get("stability_basis") or "")
            if basis not in STABILITY_BASES:
                raise CalculationError("Seleccioná el fundamento documentado de la doble indemnización.", "stability_basis")
            evidence = clean(data.get("stability_evidence"), 600)
            if len(evidence) < 10:
                raise CalculationError("Identificá el respaldo y la revisión del régimen de doble indemnización (al menos 10 caracteres).", "stability_evidence")
            if not checked(data, "stability_confirmed"):
                raise CalculationError("Confirmá la revisión del fundamento y respaldo de la doble indemnización para incluirla.", "stability_confirmed")
            fact("Régimen indemnizatorio confirmado", "Doble indemnización por estabilidad")
            fact("Fundamento declarado", STABILITY_BASES[basis])
            result["notes"].append("Respaldo del régimen declarado por el liquidador: " + evidence)
            result["warnings"].append(
                "La doble indemnización se incluye según el fundamento y respaldo confirmados por el liquidador. "
                "El cálculo no acredita esos hechos ni sustituye la revisión del procedimiento de los artículos 94–99."
            )
        if years >= 10:
            fact("Estabilidad por antigüedad", "Diez años o más según fechas declaradas · art. 94; revisar continuidad con el mismo empleador")
        if double_pending:
            fact("Régimen propuesto", "Doble indemnización por estabilidad · escenario condicionado")
            result["warnings"].append(
                "Trabajador con antigüedad de diez años o más. Se muestra el escenario de doble indemnización, "
                "pendiente de documentar la opción del trabajador u otro supuesto de los artículos 94–99. "
                "La antigüedad no acredita esos hechos; este subtotal no puede aprobarse como liquidación definitiva."
            )
        if checked(data, "judicial_confirmed"):
            if years < 10 or reason != "justified":
                raise CalculationError("La declaración judicial corresponde al despido con causa de un trabajador con diez años o más.", "judicial_confirmed")
            if len(clean(data.get("judicial_reference"), 300)) < 10:
                raise CalculationError("Identificá juzgado, expediente, sentencia y su firmeza (al menos 10 caracteres).", "judicial_reference")
            judicial_date = read_date(data, "judicial_date")
            if not start <= judicial_date <= end:
                raise CalculationError("La sentencia debe corresponder a este vínculo y ser anterior o del día del egreso; verificá su firmeza previa al despido.", "judicial_date")
            fact("Causa justa judicial declarada", "Procedimiento y sentencia firme previos al despido, según revisión del liquidador")
            fact("Fecha de sentencia declarada", judicial_date.strftime("%d/%m/%Y"))
            result["notes"].append("Referencia judicial declarada: " + clean(data.get("judicial_reference"), 300))
            judicial_reviewed = judicial_evidence_verified
        result["settlement_projection"] = projection
        if projection["stability_risk_window"]:
            fact("Proximidad a estabilidad", "Últimos seis meses antes de cumplir diez años")
            result["warnings"].append(
                "Alerta del art. 102: el egreso está dentro de los seis meses previos a adquirir estabilidad. "
                "Si el despido busca impedir su adquisición, puede constituir abuso de derecho; revisá los antecedentes. "
                "La cercanía de fechas por sí sola no prueba esa intención."
            )
        # An unresolved special regime remains a subtotal, with a visible path
        # to resolve stability. Confirmation cannot bypass other protections.
        special_severance_regime = (
            (years >= 10 and not double_confirmed and not judicial_reviewed)
            or checked(data, "protected") or not checked(data, "indefinite")
        )
        within_probation = (
            reason in {"dismissal", "worker_justified"} and not checked(data, "trial_completed")
        )
        result["partial"] = (
            special_severance_regime
            or within_probation
            or (reason in {"justified", "worker_justified", "fixed_term_expiration", "mutual_consent", "death", "other"}
                and not (reason == "justified" and judicial_reviewed))
        )

        if special_severance_regime and not ordinary_reference and not double_pending:
            result["warnings"].append(
                "Subtotal parcial: el caso activa estabilidad de diez años, protección especial o contrato no indefinido. "
                "No se agrega automáticamente indemnización ordinaria ni preaviso; verificá el régimen aplicable y la documentación."
            )
            if years >= 10:
                if reason == "justified":
                    result["warnings"].append(
                        "Trabajador con diez años o más: la causa justa debe haberse probado judicialmente antes del despido "
                        "(arts. 94–95). Revisá sentencia firme, fecha y expediente. Adjuntar un archivo no acredita su contenido."
                    )
                elif reason == "resignation":
                    result["warnings"].append("La estabilidad no genera automáticamente doble indemnización ante una renuncia; revisá la causal y el artículo 100.")
                else:
                    result["warnings"].append(
                        "Con diez años de antigüedad o más debe revisarse la estabilidad laboral (artículo 94). "
                        "En «Indemnización y preaviso», documentá el supuesto de los artículos 96–99 antes de confirmar la procedencia de la doble."
                    )
                fact("Años computables para indemnización", projection["units"])
                if reason in {"dismissal", "worker_justified"}:
                    fact("Días de indemnización doble por confirmar", projection["ordinary_days"] * 2)
                    fact("Preaviso de referencia por confirmar", f"{projection['notice_due']} días")
            if checked(data, "protected"):
                result["warnings"].append(
                    "Se declaró protección laboral especial. Revisá la tutela aplicable; este motor no determina si el despido es válido."
                )
                if basis := clean(data.get("protection_basis")):
                    fact("Fundamento de protección declarado", basis)
                if evidence := clean(data.get("protection_evidence"), 600):
                    result["notes"].append("Respaldo de protección declarado por el liquidador: " + evidence)
            if not checked(data, "indefinite"):
                result["warnings"].append(
                    "El vínculo no está marcado como indefinido. Verificá la modalidad y el vencimiento contractual; se omitió la fórmula ordinaria."
                )
        elif reason in {"dismissal", "worker_justified"} and checked(data, "trial_completed"):
            average = (number(data, "average_salary", "promedio mensual referencial", decimals=2)
                       if settlement_daily
                       else positive(data, "average_salary", "promedio salarial de los últimos seis meses o menor tiempo de servicio", decimals=2))
            if ordinary_reference:
                fact("Régimen mostrado", "Ordinaria de referencia · estabilidad pendiente de revisión")
                result["warnings"].append(
                    "Subtotal parcial: incluye una referencia ordinaria del artículo 91. Con diez años o más debe revisarse "
                    "la estabilidad laboral de los artículos 94–99; esta referencia no determina la indemnización definitiva ni permite aprobar el caso."
                )
            if not settlement_daily and checked(data, "average_from_salary") and average == salary:
                if checked(data, "average_salary_reviewed"):
                    fact("Origen del promedio", "El liquidador cotejó el promedio con las remuneraciones del período y confirmó que coincide con el salario mensual.")
                else:
                    result["partial"] = True
                    fact("Origen del promedio", "Salario mensual usado como sugerencia; promedio no verificado")
                    result["warnings"].append(
                        "Para aprobar, cotejá el promedio sugerido con las remuneraciones de los últimos seis meses "
                        "o del menor tiempo de servicio. Si coincide, confirmalo en Indemnización y preaviso. "
                        "Si difiere, ingresá el promedio revisado."
                    )
            units = projection["units"]
            severance = projection["severance"] or 0
            indemnity_daily_base = (positive(data, "indemnity_daily_base", "base diaria indemnizatoria", decimals=2)
                                    if settlement_daily else average / Decimal("30"))
            if settlement_daily and len(clean(data.get("indemnity_daily_evidence"), 300)) < 12:
                raise CalculationError(
                    "Documentá las remuneraciones y el jornal indemnizatorio promedio real (art. 92).",
                    "indemnity_daily_evidence",
                )
            average_label = gs_basis(average)
            severance_legal = ("Arts. 91, 92 y 94–99; procedencia pendiente de revisión" if double_pending else "Arts. 91, 92 y 94–99; fundamento declarado y confirmado" if double_confirmed
                               else "Arts. 85, 91 y 92" if reason == "worker_justified" else "Arts. 91 y 92")
            indemnity_formula_base = (
                f"Base diaria verificada Gs. {indemnity_daily_base}" if settlement_daily
                else f"Gs. {average_label} / 30"
            )
            add(
                "Indemnización doble por estabilidad · escenario condicionado" if double_pending else "Indemnización doble por estabilidad" if double_confirmed else "Indemnización ordinaria de referencia" if ordinary_reference else "Indemnización ordinaria por antigüedad", severance,
                f"{indemnity_formula_base} × 15 × {units}" + (" × 2" if double_confirmed or double_pending else ""), severance_legal
            )
            due, served = projection["notice_due"], projection["notice_served"]
            notice = projection["notice"] or 0
            notice_legal = "Arts. 85, 87, 90 y 92" if reason == "worker_justified" else "Arts. 87, 90 y 92"
            add(
                "Indemnización por preaviso no cumplido · referencia" if ordinary_reference else "Indemnización por preaviso no cumplido", notice,
                f"{indemnity_formula_base} × {due - served}", notice_legal
            )
            protected += severance + notice
            fact("Preaviso legal de referencia", f"{due} días")
            fact("Preaviso cumplido", f"{served} días")
            fact("Días de preaviso a pagar", projection["notice_payable"])
            fact("Años computables para indemnización", units)
            fact("Días de indemnización", projection["days"])
            if settlement_daily:
                fact("Base diaria indemnizatoria del jornalero", "Gs. " + gs(indemnity_daily_base))
                result["notes"].append(
                    "Base diaria y remuneraciones verificadas para el jornalero: " +
                    clean(data.get("indemnity_daily_evidence"), 300)
                )
            else:
                fact("Promedio mensual computable", "Gs. " + average_label)
                fact("Base diaria del mensualizado", "Promedio mensual / 30; sin redondeo intermedio")
            result["notes"].append(
                "La indemnización utiliza el promedio salarial de los últimos seis meses o el menor tiempo trabajado. "
                "La fracción adicional se considera si supera seis meses; revisá los conceptos computables y cualquier régimen especial."
            )
            if reason == "worker_justified":
                result["warnings"].append(
                    "Escenario condicionado: el retiro justificado exige acreditar una causa imputable al empleador prevista en el artículo 84. "
                    "La procedencia de las indemnizaciones de los artículos 85 y 187 requiere revisión profesional y, si hay controversia, puede depender de decisión competente."
                )
        elif reason in {"dismissal", "worker_justified"}:
            result["warnings"].append(
                "No se calcularon indemnización ni preaviso ordinarios porque no se confirmó la conclusión del período de prueba. "
                "Verificá las fechas, la categoría laboral y el régimen aplicable antes de aprobar."
            )
        elif reason == "resignation":
            result["notes"].append(
                "La renuncia voluntaria no activa por sí sola la indemnización ordinaria por despido. "
                "No se descuenta automáticamente una eventual compensación por falta de preaviso del trabajador."
            )
        elif reason == "justified":
            result["warnings"].append(
                "Causa justa judicial previa declarada por el liquidador y vinculada al archivo adjunto. Se excluyen indemnización y preaviso por despido injustificado; el sistema no acredita autenticidad, firmeza ni contenido de la sentencia."
                if judicial_reviewed else
                "El empleador invoca una causa de despido. El motor no declara probada esa causa ni resuelve controversias; el resultado es un subtotal sujeto a revisión del artículo 82 y del expediente."
            )
        elif reason == "fixed_term_expiration":
            result["warnings"].append(
                "Verificá la validez del contrato a plazo/obra, el vencimiento pactado y si hubo terminación anticipada. "
                "Una terminación injustificada anterior al vencimiento puede requerir determinación judicial (artículo 83)."
            )
        elif reason == "mutual_consent":
            result["warnings"].append(
                "El mutuo consentimiento debe cumplir la forma prevista en el artículo 78(b). El cálculo no acredita el acuerdo, su formalización ni el pago."
            )
        elif reason == "death":
            result["warnings"].append(
                "El fallecimiento requiere verificar herederos y beneficiarios conforme al artículo 91 modificado por Ley 496/95. "
                "La prestación no se suma automáticamente; no corresponde asumir la reducción a la mitad del texto original."
            )
        elif reason == "other":
            result["warnings"].append(
                "La causal no está parametrizada como supuesto ordinario. El resultado queda como subtotal hasta documentar y revisar el régimen aplicable."
            )

        # Keep the death benefit as a separate reference, even if stability or
        # contractual status already triggered the general special-regime warning.
        if reason == "death":
            fact("Días de indemnización de referencia por fallecimiento", projection["ordinary_days"])
            result["notes"].append(
                "Fallecimiento: art. 91, texto de Ley 496/95. Verificar legitimación, remuneraciones computables "
                "y procedencia antes de incorporar o distribuir la indemnización. No se genera preaviso por esta causal."
            )
            if settlement_daily:
                death_base = number(data, "indemnity_daily_base", "base diaria indemnizatoria", decimals=2)
                if len(clean(data.get("indemnity_daily_evidence"), 300)) < 12:
                    death_base = ZERO
            else:
                death_base = number(data, "average_salary", "promedio salarial de referencia", decimals=2) / Decimal(30)
            if death_base:
                fact("Indemnización por fallecimiento · referencia no sumada",
                     "Gs. " + gs(death_base * projection["ordinary_days"]))
        simple = number(data, "pending_days", "vacaciones causadas pendientes", maximum="365", decimals=2)
        double = number(data, "double_days", "vacaciones pendientes dobles", maximum="365", decimals=2)
        proportional = number(data, "proportional_days", "vacaciones proporcionales", maximum="30", decimals=2)
        # A separate, opt-in calculation. Keep the original manual day count
        # reproducible and never combine it with a computed fraction.
        calendar_fraction = checked(data, "proportional_calendar")
        if calendar_fraction:
            if reason not in {"dismissal", "worker_justified"}:
                raise CalculationError("Revisá la causal antes de calcular vacaciones proporcionales por fechas.", "proportional_calendar")
            if proportional:
                raise CalculationError("Elegí el cálculo por fechas o los días manuales, sin combinar ambos.", "proportional_days")
            elapsed_years = completed_years(start, end)
            anchor = anniversary(start, elapsed_years)
            following = anniversary(start, elapsed_years + 1)
            elapsed = (end - anchor).days
            cycle = (following - anchor).days
            entitlement = vacation_days(start, following)
            proportional = Decimal(entitlement * elapsed) / cycle
            factor = f"{entitlement} × {elapsed}/{cycle}"
            fact("Vacaciones proporcionales por fechas",
                 f"{anchor:%d/%m/%Y} al {end:%d/%m/%Y} · {factor} días")
        vacation_balances = {"pending_days": "causadas simples", "double_days": "causadas dobles"}
        if reason in {"dismissal", "worker_justified"} and not calendar_fraction:
            vacation_balances["proportional_days"] = "proporcionales"
        missing_balances = [label for key, label in vacation_balances.items() if not str(data.get(key, "")).strip()]
        if missing_balances:
            result["partial"] = True
            result["warnings"].append(
                "Falta indicar el saldo de vacaciones " + ", ".join(missing_balances) + ". "
                "Ingresá los días en Vacaciones y aguinaldo. Completá con 0 los saldos que revisaste sin días pendientes."
            )
        if proportional and reason not in {"dismissal", "worker_justified"}:
            raise CalculationError(
                "El art. 221 no concede automáticamente vacaciones proporcionales por esta causal. "
                "En renuncia se pagan las vacaciones ya causadas; no informes proporcionales sin causa imputable al empleador.",
                "proportional_days",
            )
        if proportional and end < anniversary(start, 1) and proportional > 12:
            raise CalculationError("En el primer año no pueden reconocerse más de doce días proporcionales.", "proportional_days")
        if double and reason not in {"dismissal", "justified", "worker_justified"}:
            result["partial"] = True
            result["warnings"].append(
                "Revisión de vacaciones dobles (arts. 221 y 223): esta causal no acredita por sí sola "
                "un despido posterior al plazo de goce. Verificá la base jurídica del importe antes de aprobar."
            )
        if double and (
            not checked(data, "vacation_double_confirmed")
            or len(clean(data.get("vacation_double_evidence"), 300)) < 12
        ):
            raise CalculationError(
                "La compensación doble requiere verificar período causado, vencimiento del goce, causal "
                "y respaldo documental (arts. 221 y 223).",
                "vacation_double_evidence",
            )
        vacation_base = salary / Decimal("26") if settlement_daily else salary / Decimal("30")
        if simple or double or proportional:
            floor = number(data, "vacation_minimum_manual", "mínimo vacacional especial")
            category = str(data.get("vacation_minimum_category") or "general_day")
            minimum_rule = minimum_wage_for_period(end.strftime("%Y-%m"), category, floor)
            legal_minimum = minimum_rule.get("amount")
            if legal_minimum is None:
                result["partial"] = True
                result["warnings"].append(
                    "No se pudo verificar el salario mínimo aplicable para el pago vacacional. "
                    "El importe es provisional; seleccioná el régimen y completá el mínimo de la actividad."
                )
            else:
                legal_daily = Decimal(legal_minimum) / Decimal("26" if settlement_daily else "30")
                vacation_base = max(vacation_base, legal_daily)
                fact("Base vacacional mínima controlada", f"Gs. {gs(legal_minimum)} mensuales")
        add("Vacaciones pendientes", vacation_base * simple, f"Gs. {vacation_base:.4f} × {simple}", "Arts. 218, 220 y 221")
        add("Vacaciones pendientes con pago doble", vacation_base * double * 2,
            f"Gs. {vacation_base:.4f} × {double} × 2",
            "Art. 221; doble compensación con causal y vencimiento documentados")
        add("Vacaciones proporcionales", vacation_base * proportional,
            f"Gs. {vacation_base:.4f} × {factor if calendar_fraction else proportional}",
            "Art. 221; extinción por causa imputable al empleador")
        if double:
            result["notes"].append("Fundamento de pago doble verificado: " + clean(data.get("vacation_double_evidence"), 300))
        if proportional and completed_years(start,end) >= 1:
            result["warnings"].append(
                "Las vacaciones proporcionales se reconocieron para un vínculo mayor a un año; "
                "revisá el período adquisitivo y la procedencia de la fracción antes de aprobar."
            )
        fact("Escala anual orientativa", f"{vacation_days(start, end)} días hábiles")
        result["notes"].append(
            "Las vacaciones causadas, dobles y proporcionales se liquidan por separado. "
            "La renuncia no elimina vacaciones ya causadas (art. 221), pero no genera por sí sola proporcionales. "
            "El historial de períodos y pagos debe conciliarse; no se deducen saldos automáticamente de eventos sin revisar."
        )
    if kind in {"settlement", "aguinaldo"}:
        annual = number(data, "annual_remuneration", "remuneraciones computables del año", required=True, decimals=2)
        if kind == "settlement" and annual < proposed_ips_base:
            raise CalculationError("La base anual debe incluir los haberes remunerativos de este egreso.", "annual_remuneration")
        accrued = aguinaldo_accrual(annual)
        paid = number(data, "aguinaldo_paid", "aguinaldo ya abonado")
        if paid > accrued:
            raise CalculationError("El aguinaldo ya abonado supera el devengado.", "aguinaldo_paid")
        add("Aguinaldo devengado", accrued, f"Gs. {gs_basis(annual)} / 12", "Arts. 243 y 244")
        add("Aguinaldo ya abonado", paid, "Pago previo informado", deduction=True)
        protected += accrued - int(paid)
        if kind == "settlement":
            prior = number(data, "previous_aguinaldo_due", "saldo de aguinaldo anterior")
            if prior:
                if start.year >= end.year:
                    raise CalculationError("El vínculo no abarca un año calendario anterior al egreso.", "previous_aguinaldo_due")
                evidence = clean(data.get("previous_aguinaldo_evidence"), 300)
                if len(evidence) < 12:
                    raise CalculationError("Identificá año, remuneraciones computables y pagos previos del aguinaldo pendiente.", "previous_aguinaldo_evidence")
                add("Aguinaldo pendiente de años anteriores", prior, "Saldo conciliado informado; no forma parte de la base del año del egreso", "Arts. 243 y 244")
                protected += int(prior)
                result["notes"].append("Respaldo de aguinaldo anterior: " + evidence)
            fact("Año del aguinaldo corriente", end.year)
        if kind == "aguinaldo":
            year = number(data, "year", "año", required=True, maximum="2100")
            if year < 1900:
                raise CalculationError("Ingresá un año entre 1900 y 2100.", "year")
            result["period"] = str(year)
        result["notes"].append("La base anual comprende remuneraciones computables; el aguinaldo se calcula antes de descuentos y no lleva aporte IPS.")
    if kind == "vacation":
        minimum = positive(data, "legal_minimum", "mínimo legal aplicable al período y actividad")
        days = number(data, "vacation_quantity", "días reconocidos", required=True, maximum="365", decimals=2)
        if checked(data, "vacation_double") and len(clean(data.get("vacation_double_evidence"), 300)) < 12:
            raise CalculationError(
                "El pago doble de vacaciones requiere constancia del plazo de goce vencido y respaldo legal (art. 223).",
                "vacation_double_evidence",
            )
        factor = 2 if checked(data, "vacation_double") else 1
        vacation_basis = str(data.get("pay_basis") or "monthly")
        if vacation_basis not in {"monthly", "daily"}:
            raise CalculationError("Seleccioná la modalidad real del contrato.", "pay_basis")
        if vacation_basis == "daily":
            actual_jornal = (positive(data, "daily_rate", "jornal pactado") if
                             str(data.get("daily_rate") or "").strip() else salary / Decimal("26"))
            daily_minimum = minimum / Decimal("26")
            daily_base = max(actual_jornal, daily_minimum)
            add("Remuneración de vacaciones", daily_base * days * factor,
                f"Jornal Gs. {daily_base:.4f} × {days} × {factor}",
                "Arts. 218, 220 y 223; mínimo diario de referencia = mínimo mensual / 26")
            fact("Modalidad vacacional", "Jornalero · jornal pactado o mínimo legal / 26")
            fact("Jornal diario computable", f"Gs. {daily_base:.4f}")
        else:
            base = max(salary, minimum)
            add("Remuneración de vacaciones", base / 30 * days * factor,
                f"Gs. {gs(base)} / 30 × {days} × {factor}", "Arts. 218, 220 y 223")
            fact("Modalidad vacacional", "Mensualizado · divisor 30")
        fact("Días de vacaciones", days)
        result["notes"].append("Importe bruto a pagar por adelantado. Verificá el derecho, la modalidad y la duplicación; no sumes otra vez los mismos pagos a la liquidación mensual. Los aportes se concilian en la nómina.")
    if kind == "hours":
        base = number(data, "hourly_base", "valor de la hora ordinaria", required=True, decimals=4)
        if base <= 0:
            raise CalculationError("El valor de la hora debe ser mayor que cero.", "hourly_base")
        quantity = number(data, "hours", "horas", required=True, maximum="744", decimals=2)
        mode = data.get("hour_type", "")
        modes = {"day_extra": ("Extra diurna", "1.5", "hora ordinaria diurna"),
                 "night": ("Ordinaria nocturna", "1.3", "hora ordinaria diurna"),
                 "night_extra": ("Extra nocturna", "2", "hora ordinaria nocturna"),
                 "holiday": ("Feriado", "2", "hora ordinaria aplicable")}
        if mode not in modes:
            raise CalculationError("Elegí el tipo de hora.", "hour_type")
        label, factor, basis = modes[mode]
        add(label, base * quantity * Decimal(factor), f"Gs. {base} × {quantity} × {factor}", "Art. 234")
        fact("Base que debés ingresar", basis)
        result["notes"].append("Total bruto por esas horas, incluida la parte ordinaria. Evitá duplicarla si ya está incluida en el salario. No determina límites de jornada ni legalidad del horario.")

    if kind in {"salary", "settlement"}:
        if checked(data, "apply_ips"):
            rate = number(data, "ips_rate", "tasa IPS del trabajador", default="9", maximum="100", decimals=2)
            employer_rate = number(data, "employer_rate", "tasa IPS patronal", default="16.5", maximum="100", decimals=2)
            raw_base = str(data.get("ips_base", "")).strip()
            if kind == "settlement" and not raw_base:
                raise CalculationError("Ingresá la base IPS revisada para este egreso, incluso si es cero.", "ips_base")
            base = number(data, "ips_base") if raw_base else Decimal(proposed_ips_base)
            basis_note = clean(data.get("ips_reason"))
            if (kind == "settlement" or base != proposed_ips_base) and not basis_note:
                raise CalculationError("Explicá el criterio utilizado para la base IPS.", "ips_reason")
            if kind == "salary" and data.get("ips_regime"):
                from .salary_ips import verify_regime
                try:
                    regime = verify_regime(data["ips_regime"], rate, employer_rate, basis_note)
                except ValueError as exc:
                    raise CalculationError(str(exc), "ips_regime") from None
                fact("Régimen IPS", regime)
            contribution = amount(base * rate / 100)
            if salary_legal_2026:
                if rate != Decimal("9") or employer_rate != Decimal("16.5"):
                    result["warnings"].append(
                        "Las tasas IPS difieren del régimen general (9% obrero y 16,5% patronal). "
                        "Verificá el régimen especial y su respaldo; no se presume una tasa distinta."
                    )
                if base < proposed_ips_base:
                    result["warnings"].append(
                        "La base IPS revisada es inferior a los haberes remunerativos. "
                        "Verificá exclusiones legales y respaldo antes de declarar."
                    )
                if (pay_basis == "monthly" and days == 30 and minimum
                        and base < Decimal(minimum)):
                    result["warnings"].append(
                        "Base IPS inferior al mínimo de referencia para un mes completo. "
                        "Revisá régimen, base mínima imponible y excepciones del IPS."
                    )
                if contribution > proposed_ips_base:
                    raise CalculationError(
                        "El aporte obrero supera los haberes remunerativos y consumiría conceptos no salariales.",
                        "ips_base")
            if kind == "settlement":
                # Paid aguinaldo is already a deduction; remaining protected
                # items must not be consumed by a manually inflated IPS charge.
                unprotected = sum(row["amount"] for row in earnings) - sum(row["amount"] for row in deductions) - protected
                if contribution > max(0, unprotected):
                    raise CalculationError(
                        "El aporte IPS supera los haberes no protegidos disponibles y descontaría aguinaldo o indemnizaciones. "
                        "Revisá la base y los conceptos cotizables antes de liquidar.", "ips_base")
            prior_ips = number(data, "vacation_ips_withheld", "IPS ordinario de vacaciones ya retenido") if kind == "salary" else ZERO
            if prior_ips:
                ordinary = number(data, "vacation_paid_offset", "remuneración vacacional conciliada")
                if (pay_basis != "monthly" or rate != Decimal("9") or raw_base
                        or (data.get("ips_regime") and data["ips_regime"] != "general")
                        or not ordinary or ordinary > proposed_ips_base
                        or prior_ips > contribution or prior_ips > amount(ordinary * rate / 100) + 1):
                    raise CalculationError("El IPS vacacional ya retenido no coincide con la base o régimen del salario; revisá la conciliación.", "ips_base")
                result["vacation_ips_withheld"] = int(prior_ips)
                fact("Aporte obrero mensual antes de imputar vacaciones", f"Gs. {gs(contribution)}")
                fact("IPS obrero ordinario retenido en vacaciones", f"Gs. {gs(prior_ips)}")
            add("Aporte IPS del trabajador", contribution - prior_ips,
                f"Gs. {gs(base)} × {rate}%" + (f" menos Gs. {gs(prior_ips)} ya retenidos" if prior_ips else ""),
                "Régimen y base declarados", deduction=True)
            fact("Base IPS", f"Gs. {gs(base)}")
            if basis_note:
                result["notes"].append("Criterio IPS: " + basis_note)
            if kind == "salary":
                result["employer_contribution"] = amount(base * employer_rate / 100)
            else:
                result["warnings"].append("La base IPS del egreso fue ingresada manualmente. Revisar qué conceptos integran el salario cotizado según el régimen.")
        elif kind == "salary":
            if number(data, "vacation_ips_withheld", "IPS vacacional ya retenido"):
                raise CalculationError("Existe IPS vacacional retenido; revisá el régimen antes de desactivar el aporte.", "apply_ips")
            result["warnings"].append(
                "No se aplicó descuento IPS porque la opción está desactivada. "
                "Verificá si el trabajador debe aportar antes de aprobar o exportar esta liquidación."
            )
        advances = number(data, "advances", "anticipos")
        other = number(data, "other_discount", "otros descuentos")
        reason = clean(data.get("discount_reason"))
        if (advances or other) and not reason:
            raise CalculationError("Describí el respaldo y motivo de los descuentos.", "discount_reason")
        # No compensar créditos del empleador contra aguinaldo, preaviso o indemnización protegidos.
        available = sum(r["amount"] for r in earnings) - sum(r["amount"] for r in deductions) - protected
        if kind == "settlement" and advances + other > max(0, available):
            raise CalculationError("Los descuentos adicionales afectarían conceptos protegidos; revisalos por separado.", "other_discount")
        if salary_legal_2026:
            discount_kind = str(data.get("salary_discount_kind") or "")
            if discount_kind not in {"", "civil_debt", "authorized_dues", "authority_order", "other_review"}:
                raise CalculationError("Seleccioná un fundamento válido para otros descuentos.", "salary_discount_kind")
            if other and discount_kind == "civil_debt" and other > Decimal(proposed_ips_base) * Decimal("0.30"):
                raise CalculationError(
                    "La amortización de deuda civil excede el 30% de la remuneración mensual (art. 242).",
                    "other_discount")
            if other and discount_kind in {"", "other_review"}:
                result["warnings"].append(
                    "Otros descuentos: verificá que correspondan a un supuesto legal del art. 240 "
                    "y los límites aplicables de los arts. 242 y 245; el motivo por sí solo no autoriza la deducción."
                )
            if advances:
                result["notes"].append(
                    "Anticipos salariales: sin intereses, deducibles del mes respectivo salvo convenio escrito en contrario (art. 242)."
                )
            if protected and advances + other > max(0, available):
                raise CalculationError(
                    "Los descuentos consumirían la asignación familiar, que debe abonarse íntegramente (arts. 268 y 269).",
                    "other_discount")
        if kind == "salary":
            offset = number(data,"vacation_paid_offset","remuneración vacacional ya abonada")
            if offset and advances+other+offset > max(0,available):
                raise CalculationError("El pago vacacional y los descuentos superan el saldo disponible.","advances")
            add("Remuneración vacacional ya abonada",offset,"Pago a cuenta del salario mensual conciliado",deduction=True)
        add("Anticipos documentados", advances, reason, deduction=True)
        add("Otros descuentos autorizados", other, reason, deduction=True)

    result["gross"] = sum(row["amount"] for row in earnings)
    result["discounts"] = sum(row["amount"] for row in deductions)
    result["net"] = result["gross"] - result["discounts"]
    if salary_legal_2026 and protected and result["net"] < protected:
        raise CalculationError(
            "La asignación familiar debe conservarse íntegra, sin descuentos (arts. 268 y 269).",
            "other_discount")
    if result["net"] < 0:
        raise CalculationError("Los descuentos superan los haberes. Revisá los importes; no se reemplaza un saldo negativo por cero.")
    result["net_label"] = ("Subtotal parcial" if result["partial"] else
                           "Total bruto" if kind in {"vacation", "hours"} else "Neto a percibir")
    result["employer_cost"] = result["gross"] + result["employer_contribution"] if kind == "salary" else None
    if kind in {"salary", "settlement"} and str(data.get("reported_net", "")).strip():
        reported = int(number(data, "reported_net", "neto informado en el recibo"))
        difference = result["net"] - reported
        result["receipt_review"] = dict(reported=reported, difference=difference)
        fact("Neto informado en el recibo", "Gs. " + gs(reported))
        fact("Diferencia (calculado menos informado)", "Gs. " + gs(difference))
        result["notes"].append("La diferencia compara los importes según los datos ingresados; no acredita un pago ni determina por sí sola una deuda. Revisá período, conceptos y comprobantes.")
    if any(not identity[key] for key in ("employer", "ruc", "employee", "ci")):
        result["warnings"].append("Completá empleador, RUC, trabajador y documento antes de emitir un recibo para firma.")
    if note := clean(data.get("notes"), 600):
        result["notes"].append(note)
    result["notes"].append("Redondeo comercial a guaraníes enteros por concepto; el total suma los importes mostrados.")
    return result
