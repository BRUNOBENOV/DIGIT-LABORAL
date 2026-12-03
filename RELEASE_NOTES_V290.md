# Digit Laboral 2.9.0 — Alcance operativo

Consolidación de los cambios 272–284: antigüedad reconocida, expedientes individuales y colectivos de rectificación salarial con comprobante, nóminas mixtas de recibos aprobados, calendario y días remunerados, documentación empresarial, centro operativo mensual y eliminación protegida de borradores. Incluye circuito restringido de reingreso mensualizado dentro del mismo mes.

## Límites explícitos
- No se presenta ni rectifica automáticamente en REOP o IPS. La sustitución interna exige aceptación acreditada y coincidencia de importes. Las rectificaciones de lotes originados en nóminas o con nómina existente requieren conciliación independiente.
- El cálculo de antigüedad reconocida admite los supuestos documentados implementados, sin compensaciones previas. No determina continuidad legal ni derechos especiales automáticamente. La activación con antigüedad distinta al ingreso sigue bloqueada.
- Reingresos del mismo mes: se exige egreso pagado y recibo anterior verificado; no admite jornalero ni mes ya declarado o con nómina existente. La consolidación interna no autoriza nueva emisión de recibos ni exportación oficial agregada.
- Se mantienen los controles de identidad, afiliación IPS, redondeos, documentos y períodos. Los casos incompatibles quedan bloqueados y no se recalculan registros históricos.

## Publicación
La versión numérica identifica este alcance operativo, no la finalización de todos los supuestos especiales. Antes de fusionar: CI integral sobre el commit exacto, migraciones PostgreSQL y pruebas de arranque. Después: verificar despliegue y versión visible de Render.
