"""Campos compartidos por el formulario público y el profesional."""
from .labor_calculator import STABILITY_BASES
from .salary_ips import regime_options

def field(name, label, kind="number", value="", help="", required=False, **attrs):
    if kind == "number":
        attrs = {"min": "0", "max": "100000000000", "step": "1", **attrs}
    return dict(name=name, label=label, type=kind, value=value, help=help, required=required, attrs=attrs)

def group(title, fields, advanced=False):
    return dict(title=title, fields=fields, advanced=advanced)

SALARY = field("salary", "Salario mensual · Gs.", required=True, min="1")
DAYS = field("days_paid", "Días remunerados", value="30", max="31",
             help="Mensualizados: hasta 30 días con divisor 30. Jornaleros: jornadas efectivamente pagadas con jornal calculado sobre divisor 26; revisar excepciones.", required=True)
PAY_BASIS = field("pay_basis", "Modalidad de remuneración", "select", "monthly", required=True,
                  options=[("", "Seleccioná la modalidad real"), ("monthly", "Mensualizado · divisor 30"), ("daily", "Jornalero · pago por día")],
                  help="Elegí la modalidad real del contrato. El divisor 26 sirve para calcular el jornal de referencia, no para determinar días trabajados.")
DAILY_RATE = field("daily_rate", "Jornal pactado por día · Gs.",
                   help="Para jornalero, ingresá el jornal real del contrato. No hace falta un sueldo mensual.")
REMUNERATIVE_EXTRA_FIELDS = [
    field("commissions", "Comisiones · Gs."),
    field("bonuses", "Bonificaciones remunerativas · Gs."),
    field("other_income", "Otros haberes remunerativos · Gs.")
]
EXTRA_FIELDS = [
    field("overtime", "Ajuste manual de horas extras · Gs.",
          help="Compatibilidad para casos anteriores o ajustes excepcionales. No lo combines con horas cargadas en los tramos de recargo."),
    *REMUNERATIVE_EXTRA_FIELDS,
]
EXTRAS = group("Otros haberes", EXTRA_FIELDS, True)
SALARY_EXTRAS = group("Haberes adicionales", REMUNERATIVE_EXTRA_FIELDS, False)
REOP_INCOME_CLASSIFICATION = group("Clasificación de otros haberes para REOP", [
    field("reop_bonuses_category", "Categoría para bonificaciones remunerativas", "select", "",
          options=[("", "Sin clasificar (bloquea exportación si hay importe)"),
                   ("premios", "Premios"), ("regalias", "Regalías"),
                   ("gratificaciones", "Gratificaciones"), ("grado", "Grado académico"),
                   ("dietas", "Dietas"), ("complemento", "Complemento salarial"),
                   ("antiguedad", "Antigüedad")],
          help="Cada funcionario puede tener su clasificación propia; no aplica a comisiones."),
    field("reop_other_income_category", "Categoría para otros haberes remunerativos", "select", "",
          options=[("", "Sin clasificar (bloquea exportación si hay importe)"),
                   ("premios", "Premios"), ("regalias", "Regalías"),
                   ("gratificaciones", "Gratificaciones"), ("grado", "Grado académico"),
                   ("dietas", "Dietas"), ("complemento", "Complemento salarial"),
                   ("antiguedad", "Antigüedad")],
          help="Ingresá la naturaleza real del concepto. No cambies la base IPS por la clasificación.")], True)
SALARY_OVERTIME = group("Horas nocturnas, extras y feriados", [
    field("night_premium_hours", "Horas ordinarias nocturnas · adicional del 30 %", max="744", step="0.000001",
          help="Es solo el adicional nocturno sobre la base diurna, no el pago total de la hora. No lo ingreses si el salario pactado ya corresponde a la escala nocturna."),
    field("day_extra_hours", "Horas extraordinarias diurnas · mínimo 50 % (total 150 %)", max="744", step="0.000001",
          help="Admite hasta seis decimales (ej.: 6.76665). El cálculo usa las horas exactas; REOP redondea únicamente la cantidad exportada. El pago es 1,5 veces la hora diurna."),
    field("night_extra_hours", "Horas extraordinarias nocturnas · recargo 100 % (total 200 %)", max="744", step="0.000001",
          help="Admite hasta seis decimales. El cálculo usa las horas exactas y paga 2 veces la hora nocturna ordinaria. Verificá jornada y base nocturna aplicable."),
    field("holiday_hours", "Horas trabajadas en feriado · adicional 100 %", max="744", step="0.000001",
          help="Adicional sobre la hora ordinaria diurna, suponiendo que el salario mensual ya cubre la remuneración ordinaria. Si coincide con trabajo nocturno o extraordinario, revisá la acumulación de recargos y no cuentes dos veces la misma hora.")
])
SALARY_OVERTIME_ADJUSTMENTS = group("Bases horarias y ajustes excepcionales", [
    field("overtime_day_hourly_base", "Valor de hora ordinaria diurna · Gs. (opcional)",
          min="0", step="0.0001",
          help="Por defecto se estima según el salario mensual y la escala seleccionada. Ingresá el valor revisado cuando el contrato, jornada o régimen lo requiera."),
    field("overtime_night_hourly_base", "Valor de hora ordinaria nocturna · Gs. (opcional)",
          min="0", step="0.0001",
          help="Por defecto se estima según la escala salarial nocturna. Revisá el valor para actividades o categorías especiales."),
    field("overtime", "Ajuste manual de horas extras · Gs.",
          help="Importe del recibo contable. Para exportar a REOP también se requieren tipo, cantidad real de horas y respaldo; no se combina con horas calculadas por tipo."),
    field("overtime_manual_type", "Tipo del importe manual (para REOP)", "select", "",
          options=[("", "Sin clasificar"), ("day", "Horas extras diurnas · 50 %"),
                   ("night", "Horas extras nocturnas · 100 %")],
          help="Clasificación del importe ya calculado; no agrega un segundo pago."),
    field("overtime_manual_hours", "Cantidad efectiva de horas extras del importe manual", max="744", step="0.000001",
          help="Obligatoria para exportar el importe manual a REOP. No corresponde a horas ordinarias."),
    field("overtime_manual_evidence", "Respaldo de horas extras manuales", "text", maxlength="300",
          help="Identificá planilla de marcaciones, autorización o registro que respalda esas horas.")
], True)
IPS = group("Aportes y descuentos", [
    field("apply_ips", "Aplicar aporte IPS", "checkbox", "on"),
    field("ips_rate", "IPS trabajador · %", value="9", max="100", step="0.01"),
    field("employer_rate", "IPS empleador · %", value="16.5", max="100", step="0.01",
          help="El aporte patronal no se descuenta al trabajador."),
    field("ips_base", "Base IPS revisada · Gs.", help="Salario: vacío propone haberes remunerativos. Egreso: completar siempre, incluso cero. Verificá la base mínima y el régimen."),
    field("ips_reason", "Criterio de la base IPS", "text", help="Obligatorio en egresos o si cambiás la base propuesta.", maxlength="300"),
    field("advances", "Anticipos · Gs."), field("other_discount", "Otros descuentos · Gs."),
    field("discount_reason", "Motivo y respaldo de descuentos", "text", maxlength="300")])
SALARY_IPS = group("Aportes y descuentos", [
    field("ips_regime", "Régimen IPS · obrero / patronal", "select", "general",
          options=regime_options() + [("manual", "Otro régimen documentado")],
          help="Confirmá la afiliación. Para un régimen especial, indicá el respaldo en el criterio IPS."),
    *IPS["fields"],
    field("salary_discount_kind", "Fundamento de otros descuentos (si aplica)", "select", "",
          options=[("", "Sin clasificar · revisar"), ("civil_debt", "Amortización de deuda civil · art. 242"),
                   ("authorized_dues", "Cuotas autorizadas por escrito · art. 240"),
                   ("authority_order", "Orden de autoridad competente"),
                   ("other_review", "Otro supuesto · revisión jurídica")],
          help="No incluye anticipos ni IPS. El límite del 30% corresponde a la amortización de deuda civil, no a todos los descuentos.")
])
ANNUAL = group("Aguinaldo", [
    field("annual_remuneration", "Remuneraciones computables del año · Gs.", required=True, step="0.01",
          help="Incluí solo remuneraciones del año calendario del egreso, antes de descuentos. No ingreses solo el último sueldo."),
    field("aguinaldo_paid", "Aguinaldo ya abonado · Gs.")])
RECEIPT_REVIEW = group("Revisar un recibo", [
    field("reported_net", "Neto informado en el recibo · Gs.",
          help="Opcional. Copiá el neto de tu recibo para compararlo con este cálculo; no modifica haberes ni descuentos.")])
IDENTITY = group("Datos del documento", [
    field("employer", "Empleador / razón social", "text", maxlength="180"),
    field("ruc", "RUC del empleador", "text", maxlength="40"),
    field("employee", "Nombre del trabajador", "text", maxlength="180"),
    field("ci", "Cédula / documento", "text", maxlength="40"),
    field("position", "Cargo", "text", maxlength="140"),
    field("prepared_by", "Preparado por", "text", maxlength="180"),
    field("payment_method", "Medio de pago previsto", "text", maxlength="80"),
    field("reference", "Referencia del documento", "text", maxlength="80"),
    field("issued_date", "Fecha del documento", "date", required=True),
    field("notes", "Observaciones", "textarea", maxlength="600"),
    field("two_copies", "PDF con original y duplicado", "checkbox", "on")])
SALARY_IDENTITY = {**IDENTITY, "fields": [
    field("payment_method", "Medio de pago previsto", "select", "Efectivo",
          options=[("Efectivo", "Efectivo"), ("Cheque", "Cheque"),
                   ("Banco", "Banco (depósito o transferencia)"), ("Giro", "Giro")])
    if item["name"] == "payment_method" else item for item in IDENTITY["fields"]
]}
GROUPS = {
    "salary": [
        group("Salario del período", [field("month", "Mes liquidado", "month", required=True),
            PAY_BASIS, SALARY, DAILY_RATE, DAYS,
            field("days_worked", "Jornadas efectivamente trabajadas", max="31",
                  help="Dato del recibo: no puede superar los días calendario del período. Distinto de la base mensual de 30 días."),
            field("hours_worked", "Horas ordinarias efectivamente trabajadas", max="744", step="0.01",
                  help="Asistencia real del período; debe ser compatible con las jornadas declaradas. No equivale al divisor horario ni incluye horas extra."),
            field("payment_date", "Fecha efectiva del pago (si ya se abonó)", "date",
                  help="Distinta de la fecha de emisión del recibo. Si todavía no se pagó, dejala vacía."),
            field("pieces_or_tasks", "Piezas o tareas realizadas", value="0", max="100000000", step="1",
                  help="Dejá 0 si no corresponde o indicá la cantidad real. Se conserva en el recibo REOP."),
            field("minimum_wage_category", "Escala de salario mínimo aplicable", "select", "general_day",
                  options=[("general_day", "Actividades diversas · jornada diurna"),
                           ("general_night", "Jornada nocturna · escala general"),
                           ("apprentice", "Aprendizaje / aprendizaje dual"),
                           ("special", "Actividad o categoría con mínimo diferenciado")],
                  help="Seleccioná la escala conforme a la actividad y jornada. Algunos sectores tienen mínimos específicos.")]),
        SALARY_OVERTIME,
        SALARY_EXTRAS,
        REOP_INCOME_CLASSIFICATION,
        SALARY_OVERTIME_ADJUSTMENTS,
        group("Asignación familiar", [
            field("family_children", "Cantidad de hijos con derecho documentado", value="0", max="20",
                  help="Menores de 17 años o hijos con discapacidad que cumplan las condiciones legales."),
            field("family_right_verified", "Derecho, documentación y comunicación escrita al empleador verificados", "checkbox")]),
        group("Mínimo legal especial", [
            field("minimum_wage_manual", "Mínimo mensual de la actividad · Gs.", help="Obligatorio si la escala elegida es especial; ingresá el mínimo vigente para el mes liquidado.")], True),
        group("Conceptos separados", [
            field("family", "Bonificación familiar manual (excepción) · Gs.",
                  help="Usá la cantidad de hijos para el cálculo automático. Este importe se reserva para casos excepcionales revisados manualmente."),
            field("reimbursements", "Reintegros documentados · Gs.")], True), SALARY_IPS, RECEIPT_REVIEW, SALARY_IDENTITY],
    "settlement": [
        group("Relación laboral", [PAY_BASIS, SALARY, DAILY_RATE,
            field("days_paid", "Días de salario pendientes / jornales efectivamente adeudados", value="0", max="31", required=True,
                  help="Mensualizado: sueldo / 30 por días adeudados. Jornalero: jornal real × jornadas pendientes. No repitas pagos previos."),
            field("start_date", "Fecha de ingreso", "date", required=True),
            field("end_date", "Fecha de egreso", "date", required=True),
            field("reason", "Motivo de egreso", "select", "dismissal",
                  help="La causal define qué conceptos se proponen. Los supuestos especiales quedan sujetos a revisión profesional.", options=[
                ("dismissal", "Despido sin causa"),
                ("resignation", "Renuncia voluntaria"),
                ("justified", "Despido con causa invocada por el empleador"),
                ("worker_justified", "Retiro justificado por causa imputable al empleador"),
                ("fixed_term_expiration", "Vencimiento de contrato a plazo / fin de obra"),
                ("mutual_consent", "Mutuo consentimiento"),
                ("death", "Fallecimiento del trabajador"),
                ("other", "Otra causa / caso especial")]),
            field("indefinite", "Contrato por tiempo indefinido", "checkbox", "on",
                  help="Desmarcá para contratos a plazo u obra: se activa una revisión especial antes de aprobar."),
            field("trial_completed", "Período de prueba cumplido", "checkbox", "on",
                  help="Si no se confirmó su conclusión, el motor no agregará automáticamente la indemnización ni el preaviso ordinarios."),
            field("protected", "Existe protección especial (maternidad, fuero u otra)", "checkbox",
                  help="Activá si existe una tutela especial. El caso quedará sujeto a revisión de su régimen."),
            field("protection_basis", "Fundamento de la protección especial", "text", maxlength="300",
                  help="Identificá el fuero o la disposición aplicable. No se equipara automáticamente a doble indemnización por estabilidad."),
            field("protection_evidence", "Respaldo del caso protegido", "textarea", maxlength="600",
                  help="Indicá el expediente, resolución o antecedente revisado. Este respaldo no activa una fórmula automática para el fuero.")]),
        group("Antigüedad reconocida · continuidad documentada", [
            field("seniority_reviewed", "Confirmo la revisión jurídica de continuidad, pagos anteriores y saldos manuales", "checkbox"),
            field("seniority_review_reason", "Fundamento documental de la continuidad y revisión de pagos", "textarea", maxlength="500")], True),
        group("Indemnización y preaviso", [
            field("severance_regime", "Régimen de indemnización", "select", "auto",
                  help="Con diez años o más se propone el escenario doble según las fechas y la modalidad declaradas. Su aprobación exige documentar la procedencia; otras protecciones conservan revisión propia.", options=[
                      ("ordinary", "Automático · ordinaria (art. 91)"),
                      ("auto", "Revisión por estabilidad · sin sumar referencia"),
                      ("stability_double", "Doble indemnización por estabilidad · arts. 96–99")]),
            field("average_salary", "Promedio mensual para indemnización y preaviso · Gs.",
                  step="0.01", help="Mensualizado: promedio de remuneraciones de los últimos seis meses o período menor, dividido entre 30. Jornalero: utilizar la base diaria comprobada en el siguiente campo."),
            field("indemnity_daily_base", "Jornal indemnizatorio promedio comprobado · Gs.", step="0.01",
                  help="Para jornaleros: base diaria real fundada en remuneraciones computables de los últimos seis meses (art. 92). No asumir automáticamente 26 ni 30."),
            field("indemnity_daily_evidence", "Respaldo del jornal indemnizatorio", "text", maxlength="300",
                  help="Identificá nóminas, recibos, jornadas y el método de promedio aplicado. Requerido al liquidar indemnización o preaviso del jornalero."),
            field("notice_served", "Días de preaviso cumplidos", value="0", max="90",
                  help="Si no hubo preaviso, dejá 0. Un campo vacío también se interpreta como cero."),
            field("stability_basis", "Fundamento de la doble indemnización", "select", "",
                  help="Completá únicamente si elegiste doble indemnización. La antigüedad por sí sola no acredita su procedencia.",
                  options=[("", "Seleccioná el fundamento documentado"), *STABILITY_BASES.items()]),
            field("stability_evidence", "Respaldo y revisión del régimen", "textarea",
                  help="Para la doble indemnización, identificá la resolución, acta o antecedente y la revisión profesional que sustenta el supuesto elegido.",
                  maxlength="600"),
            field("stability_confirmed", "Confirmo que revisé el fundamento y el respaldo de la doble indemnización", "checkbox",
                  help="Confirma la procedencia declarada para el cálculo. El escenario sin confirmar permanece parcial y no puede aprobarse como definitivo."),
            field("judicial_confirmed", "Declaro causa justa comprobada judicialmente antes del despido", "checkbox",
                  help="Para trabajadores estables: revisá la sentencia firme y ejecutoriada previa al despido. La causa justa no activa indemnización ni preaviso por despido injustificado."),
            field("judicial_date", "Fecha de la sentencia", "date"),
            field("judicial_reference", "Juzgado, expediente, sentencia y firmeza", "text", maxlength="300"),
            field("judicial_document_id", "Sentencia adjunta en el expediente", "select", "",
                  help="En el centro profesional, adjuntá PDF o imagen en Documentos y seleccioná el archivo del funcionario. El sistema registra el respaldo; su contenido requiere revisión profesional.",
                  options=[("", "Seleccioná un documento del funcionario")])]),
        EXTRAS, group("Vacaciones pendientes", [
            field("pending_days", "Vacaciones causadas pendientes (pago simple)", max="365", step="0.01",
                  help="También se abonan al egresar por renuncia. Descontá únicamente períodos usufructuados o abonados con prueba."),
            field("double_days", "Vacaciones causadas con pago doble", max="365", step="0.01",
                  help="Solo si se acreditan los requisitos del art. 221. No repetir estos días como simples."),
            field("vacation_double_confirmed", "Verifiqué la procedencia legal de la compensación doble", "checkbox"),
            field("vacation_double_evidence", "Período causado, vencimiento y respaldo de pago doble", "text", maxlength="300",
                  help="Identificá año adquisitivo, fecha de vencimiento del goce, causa de egreso y documento."),
            field("proportional_calendar", "Calcular vacaciones proporcionales por fechas", "checkbox",
                  help="Usa los días transcurridos desde el ingreso o último aniversario sobre los 365 o 366 días del ciclo. Redondea solo el importe final. Confirmá que se adeuda esa fracción."),
            field("proportional_days", "Vacaciones proporcionales por causa imputable al empleador", max="30", step="0.01",
                  help="Art. 221: no confundir con vacaciones causadas en caso de renuncia."),
            field("vacation_minimum_category", "Escala de salario mínimo vacacional", "select", "general_day",
                  options=[("general_day", "Actividades diversas · diurna"), ("general_night", "Jornada nocturna"),
                           ("apprentice", "Aprendizaje"), ("special", "Actividad con escala especial")],
                  help="Seleccioná la escala realmente aplicable a la fecha de egreso para verificar el art. 220."),
            field("vacation_minimum_manual", "Salario mínimo vacacional de actividad especial · Gs.",
                  help="Obligatorio para escala especial o períodos sin valor oficial cargado.")]),
        group("Aguinaldo", [*ANNUAL["fields"],
            field("previous_aguinaldo_due", "Saldo de aguinaldo de años anteriores · Gs.",
                  help="Opcional. Ingresá solo el saldo pendiente verificado, sin duplicar el aguinaldo corriente ni los pagos previos."),
            field("previous_aguinaldo_evidence", "Respaldo del aguinaldo anterior", "text", maxlength="300",
                  help="Identificá año, base, pagos anteriores y comprobantes si existe un saldo pendiente.")]), IPS, RECEIPT_REVIEW, IDENTITY],
    "aguinaldo": [group("Período", [field("year", "Año liquidado", min="1900", max="2100", required=True)]), ANNUAL, IDENTITY],
    "vacation": [group("Remuneración de vacaciones", [
        PAY_BASIS,
        field("salary", "Sueldo mensual de referencia · Gs.", min="0",
              help="Para mensualizados es obligatorio. Para jornaleros es opcional si cargás el jornal real."),
        DAILY_RATE,
        field("legal_minimum", "Mínimo legal de la actividad y período · Gs.", min="1", required=True,
              help="Consultar la escala aplicable. No se presupone que todas las actividades tengan el mismo mínimo."),
        field("vacation_quantity", "Días corridos reconocidos", max="365", step="0.01", required=True),
        field("vacation_double", "Corresponde pago doble, según revisión del caso", "checkbox"),
        field("vacation_double_evidence", "Respaldo del pago doble de vacaciones", "text", maxlength="300",
              help="Indicá el período adquirido, vencimiento del goce y constancia legal (art. 223).")]), IDENTITY],
    "hours": [group("Horas y recargos", [
        field("hour_type", "Tipo de hora", "select", "day_extra", options=[
            ("day_extra", "Extra diurna · 1,5 × hora diurna"), ("night", "Ordinaria nocturna · 1,3 × hora diurna"),
            ("night_extra", "Extra nocturna · 2 × hora nocturna"), ("holiday", "Feriado · 2 × hora ordinaria")]),
        field("hourly_base", "Valor de la hora ordinaria · Gs.", min="0.0001", step="0.0001", required=True,
              help="Extra nocturna: ingresá la hora ordinaria nocturna. En los otros casos, la base indicada en el selector."),
        field("hours", "Cantidad de horas", max="744", step="0.01", required=True)]), IDENTITY],
}
