# Conciliación salarial en Digit Laboral

## Importar la planilla REI

En la vista previa del PDF, revisá la patronal, la cédula y el período. Abrí el detalle de la fila, elegí el régimen que corresponda y pulsá **Aplicar y recalcular**. Guardá los borradores después de revisar los importes. Una planilla del IPS por sí sola no confirma la asistencia ni la afiliación a un régimen especial.

- Para un mensualero con reposo parcial en un mes de 31 días, Digit compara dos referencias, los días restantes del calendario y la base comercial de 30 menos el reposo. Limita el resultado a 30. Acepta la fila solo cuando coinciden el movimiento, los días de la planilla, el salario real y la base imponible con el cálculo respaldado por el legajo. Sin esa evidencia la decisión queda pendiente. Estas referencias son criterios internos de conciliación.
- Para un jornalero, registrá antes las horas ordinarias aprobadas. Confirmá el jornal pactado y la asistencia completa del mes. El flujo automático exige entre 1 y 26 fechas distintas, sin superposiciones con reposos. Si el REI incluye otros días remunerados que no coinciden con esa asistencia, revisá el caso individualmente.
- Para regímenes especiales, identificá el respaldo en la fila del trabajador. El motor verifica por separado los porcentajes obrero y patronal.

| Régimen | Obrero | Patronal |
| --- | ---: | ---: |
| General y servicio doméstico | 9 % | 16,5 % |
| Magisterio oficial, cobertura de salud | 5,5 % | 2,5 % |
| ANDE | 6 % | 12 % |
| Ministerio Público | 3 % | 6,5 % |

El cálculo individual admite otras tasas documentadas con revisión manual. Los casos con bases distintas, vínculos parciales o ajustes adicionales requieren conciliación individual antes del traslado automático a la nómina. Los días remunerados y las jornadas efectivas se conservan por separado. Verificá las fechas, las horas y el medio de pago antes del cierre.

## Separar las vacaciones

En la preparación de salarios REOP, elegí la empresa, el período y el origen. En **Vacaciones vinculadas al período**, pulsá **Descargar vacaciones por separado (Excel)**.

1. **Vacaciones para revisión** incluye el pago confirmado completo en el mes de inicio, si la comunicación sigue en borrador. Revisá los datos pendientes en el módulo Vacaciones del REOP antes de comunicar. El Excel es un archivo de apoyo y no acredita presentación.
2. **Conciliación mensual** distingue el importe ordinario imputado al mes y el IPS previamente retenido. Si el descanso cruza dos meses, el segundo mes conserva su parte sin repetir el pago completo.

Para mensualeros, la exportación del salario reduce por igual el haber ordinario y el descuento interno que compensa el pago de vacaciones. Se mantiene el neto del recibo y la base mensual de REI. El adicional por pago doble queda fuera de la compensación ordinaria. El crédito por IPS vacacional exige respaldo y régimen general. Si hay diferencias, fechas superpuestas o falta de respaldo, verificá el pago antes de continuar.

## Casos de control

- Un sueldo de Gs. 3.044.000 con 25 días remunerados conciliados arroja Gs. 2.536.666 con el truncamiento del flujo REI. Si hubo 20 jornadas efectivas, se guardan las 20 jornadas además de los 25 días remunerados.
- Dos jornadas confirmadas a Gs. 130.000 suman Gs. 260.000. El neto con aporte obrero general, sin otros descuentos, es Gs. 236.600.
- La anulación de la asistencia o del respaldo vacacional invalida la exportación correspondiente. Los casos reproducibles están en [las pruebas de conciliación](../tests/test_phase1_reconciliation.py).

## Referencias

- [IPS, porcentajes de aporte](https://portal.ips.gov.py/sistemas/ipsportal/contenido.php?c=69).
- [MTESS, guía de liquidación de salarios, páginas 4 y 5](https://www.mtess.gov.py/wp-content/uploads/2025/10/Guia-liquidacion-de-salarios-v1.pdf).
- [MTESS, Resolución 991/2024, artículo 17](https://www.mtess.gov.py/wp-content/uploads/2025/01/Resolucion_MTESS_N_991_-_REGLAMENTO_PARA_INSCRIPCION_PATRONAL.pdf).
