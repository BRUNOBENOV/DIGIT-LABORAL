(() => {
  "use strict";
  const form = document.getElementById("labor-form");
  const panel = form?.querySelector("[data-salary-novelties]");
  if (!panel) return;
  const input = name => form.elements.namedItem(name);
  const status = panel.querySelector("[data-novelties-status]");
  const events = panel.querySelector("[data-novelties-events]");
  const warnings = panel.querySelector("[data-novelties-warnings]");
  const paid = panel.querySelector("[data-novelties-paid]");
  const work = panel.querySelector("[data-novelties-work]");
  const hours = panel.querySelector("[data-novelties-hours]");
  const applyPaid = panel.querySelector("[data-apply-paid-days]");
  const applyAttendance = panel.querySelector("[data-apply-attendance]");
  const complete = panel.querySelector("[data-attendance-complete]");
  const advancesStatus = panel.querySelector("[data-advances-status]");
  const advancesEvents = panel.querySelector("[data-advances-events]");
  const advancesComplete = panel.querySelector("[data-advances-complete]");
  const applyAdvances = panel.querySelector("[data-apply-advances]");
  const refreshButton = panel.querySelector("[data-refresh-novelties]");
  const vacationStatus = panel.querySelector("[data-vacation-offset-status]");
  const plannedRow = document.querySelector("[data-summary-vacation-planned]");
  const plannedAmount = document.querySelector("[data-summary-vacation-planned-amount]");
  const plannedNote = document.querySelector("[data-summary-vacation-planned-note]");
  const gs = value => "Gs. " + Number(value).toLocaleString("es-PY");
  function showPlanned(amount) {
    if (plannedRow) plannedRow.hidden = !amount;
    if (plannedNote) plannedNote.hidden = !amount;
    if (plannedAmount) plannedAmount.textContent = amount ? gs(amount) : "—";
  }
  let current = null, sequence = 0, controller = null;
  const validId = value => /^[1-9]\d*$/.test(value || "");

  function clearAdvances() {
    if (input("advances_auto")) input("advances_auto").value = "";
    input("advances_confirmed").value = "";
    input("advances_fingerprint").value = "";
  }

  function clearApproval() {
    input("novelties_applied").value = "";
    input("novelties_attendance_confirmed").value = "";
    input("novelties_fingerprint").value = "";
  }
  function rows(target, values, format) {
    target.replaceChildren();
    for (const item of values) {
      const row = document.createElement("li");
      row.textContent = format(item);
      target.appendChild(row);
    }
  }
  function controls() {
    applyPaid.disabled = !current?.can_apply_paid_days;
    applyAttendance.disabled = !current?.daily_attendance?.length || current?.can_apply_attendance === false || !complete.checked;
    applyAdvances.disabled = !current?.advance_proposal?.can_apply || !advancesComplete.checked;
  }
  async function refresh() {
    const id = ++sequence;
    controller?.abort();
    controller = new AbortController();
    current = null;
    showPlanned(0);
    if (vacationStatus) vacationStatus.textContent = "Consultando pagos vacacionales…";
    // Keep previously applied provenance until it is explicitly replaced or
    // manually edited. Refreshing/reloading must not bypass server verification.
    complete.checked = false;
    advancesComplete.checked = false;
    advancesStatus.textContent = "Consultando anticipos…";
    rows(advancesEvents, [], String);
    paid.textContent = "—"; work.textContent = "—"; hours.textContent = "—";
    rows(events, [], String); rows(warnings, [], String); controls();
    const companyId = input("company_id")?.value;
    const employeeId = input("employee_id")?.value;
    const period = input("month")?.value;
    const basis = input("pay_basis")?.value || "monthly";
    if (!validId(companyId) || !validId(employeeId) || !/^20\d{2}-(0[1-9]|1[0-2])$/.test(period || "") || !["monthly", "daily"].includes(basis)) {
      status.textContent = "Seleccioná empresa, funcionario y mes para consultar.";
      advancesStatus.textContent = "Sin funcionario o período válido.";
      refreshButton.disabled = true;
      return;
    }
    refreshButton.disabled = true;
    status.textContent = "Consultando novedades registradas…";
    try {
      const query = new URLSearchParams({
        company_id: companyId, employee_id: employeeId, period, pay_basis: basis
      });
      const response = await fetch("/api/liquidaciones/novedades-salariales?" + query, {
        credentials: "same-origin", headers: {Accept: "application/json"}, signal: controller.signal
      });
      if (!response.ok) throw new Error("No se pudieron consultar las novedades.");
      const data = await response.json();
      if (id !== sequence) return;
      current = data;
      refreshButton.hidden = true;
      const proposal = data.advance_proposal;
      const auto = data.auto_new_salary && !input("attendance_source_id")?.value && !input("rectifies_record_id")?.value;
      if (auto && data.can_apply_paid_days && !input("novelties_attendance_confirmed")?.value) {
        input("days_paid").value = String(data.suggested_paid_days);
        input("novelties_applied").value = "on";
        input("novelties_fingerprint").value = data.fingerprint;
      }
      const planned = auto ? Number(data.vacation_planned_offset_total || 0) : 0;
      showPlanned(planned);
      if (vacationStatus) {
        const notes = [];
        if (data.vacation_offset_total) notes.push("Vacaciones abonadas imputadas al mes: " + gs(data.vacation_offset_total));
        if (planned) notes.push("Imputación ordinaria prevista: " + gs(planned) + " · pendiente de confirmar pago e imputación; no descontada");
        vacationStatus.textContent = notes.join(" · ") || data.vacation_payment_warning || "Sin pagos vacacionales conciliados para descontar en este mes.";
      }
      if (auto && proposal?.can_auto_apply && (!input("advances").value || Number(input("advances").value) === 0 || Number(input("advances").value) === proposal.total)) {
        input("advances").value = String(proposal.total);
        if (!input("discount_reason").value.trim()) input("discount_reason").value = "Anticipos entregados: " + proposal.rows.map(e=>"#"+e.id).join(", ");
        input("advances_confirmed").value = "on";
        if(input("advances_auto")) input("advances_auto").value = "on";
        input("advances_fingerprint").value = proposal.fingerprint;
      }
      if (proposal) {
        rows(advancesEvents, [...(proposal.rows || []).map(e =>
          "#" + e.id + " · " + e.date + " · Gs. " + e.amount.toLocaleString("es-PY")), ...(proposal.warnings || [])], String);
        advancesStatus.textContent = auto && proposal.can_auto_apply && input("advances_auto")?.value === "on"
          ? "Descuento automático: Gs. " + proposal.total.toLocaleString("es-PY")
          : proposal.can_apply ? "Anticipos pendientes de acreditar: Gs. " + proposal.total.toLocaleString("es-PY")
          : "No hay anticipos aptos para aplicación automática. Revisá los registros.";
        if (input("advances_confirmed").value === "on" &&
            input("advances_fingerprint").value !== proposal.fingerprint) {
          advancesStatus.textContent = "Los anticipos aplicados cambiaron. Volvé a confirmar o corregí el importe antes de guardar.";
        }
      }
      paid.textContent = String(data.unpaid_days);
      work.textContent = String(data.observed_worked_days);
      hours.textContent = String(data.observed_ordinary_hours);
      rows(events, data.events || [], e =>
        e.type + " · " + e.title + " · " + e.status + " · " + e.detail
      );
      rows(warnings, data.warnings || [], String);
      const stale = (input("novelties_applied").value === "on" || input("novelties_attendance_confirmed").value === "on") &&
        input("novelties_fingerprint").value !== data.fingerprint;
      const advanceCount = proposal?.rows?.length || 0;
      status.textContent = stale ? "Las fuentes cambiaron. Revisá y reaplicá los datos antes de guardar."
        : (data.events?.length || advanceCount) ? (data.events?.length || 0) + " novedades · " + advanceCount + " anticipos" + (data.requires_review ? " · Requiere revisión" : "")
        : "Sin novedades ni anticipos pendientes registrados.";
      if (stale || data.requires_review) panel.open = true;
      controls();
      if (auto && (data.can_apply_paid_days || proposal?.can_auto_apply || data.vacation_offset_total)) form.dispatchEvent(new Event("input", {bubbles:true}));
    } catch (error) {
      if (id !== sequence || error.name === "AbortError") return;
      refreshButton.hidden = false;
      status.textContent = "No se pudo consultar. Abrí el panel para reintentar.";
      advancesStatus.textContent = "Consulta no disponible; no se aplicaron anticipos.";
      if (vacationStatus) vacationStatus.textContent = "No se pudo consultar el pago vacacional.";
      showPlanned(0);
    } finally {
      if (id === sequence) refreshButton.disabled = false;
    }
  }

  applyPaid.addEventListener("click", () => {
    if (!current?.can_apply_paid_days) return;
    const target = input("days_paid");
    if (!target) return;
    target.value = String(current.suggested_paid_days);
    input("novelties_applied").value = "on";
    input("novelties_fingerprint").value = current.fingerprint;
    status.textContent = "Días remunerados propuestos desde ausencias sin goce aprobadas. Revisá el importe antes de guardar.";
    target.dispatchEvent(new Event("input", {bubbles: true}));
  });

  applyAttendance.addEventListener("click", () => {
    if (!current?.daily_attendance?.length || current?.can_apply_attendance === false || !complete.checked) return;
    if (input("attendance_source_id")?.value && !input("attendance_override")?.checked) {
      status.textContent = "Para reemplazar una asistencia heredada, activá «Editar asistencia cargada».";
      return;
    }
    input("days_worked").value = String(current.observed_worked_days);
    input("hours_worked").value = String(current.observed_ordinary_hours);
    if (input("pay_basis")?.value === "daily") {
      input("days_paid").value = String(current.observed_worked_days);
    }
    input("novelties_attendance_confirmed").value = "on";
    input("novelties_fingerprint").value = current.fingerprint;
    status.textContent = "Asistencia aplicada con confirmación expresa de cobertura completa. Revisá el salario antes de guardar.";
    form.dispatchEvent(new Event("input", {bubbles: true}));
  });

  advancesComplete.addEventListener("change", controls);
  applyAdvances.addEventListener("click", () => {
    const proposal = current?.advance_proposal;
    if (!proposal?.can_apply || !advancesComplete.checked) return;
    const target = input("advances");
    const reason = input("discount_reason");
    if (!target || !reason) return;
    // Replace, never accumulate; an existing different amount may be a manual adjustment.
    if (target.value && Number(target.value) !== 0 && Number(target.value) !== proposal.total &&
        !window.confirm("El importe de anticipos ya cargado es diferente. ¿Reemplazarlo por el total registrado?")) return;
    target.value = String(proposal.total);
    if (!reason.value.trim()) reason.value = "Anticipos registrados y entrega confirmada: " + proposal.rows.map(e => "#" + e.id).join(", ");
    input("advances_confirmed").value = "on";
    input("advances_fingerprint").value = proposal.fingerprint;
    advancesStatus.textContent = "Anticipos aplicados al borrador. No se cambia el estado del registro.";
    target.dispatchEvent(new Event("input", {bubbles: true}));
  });
  input("advances")?.addEventListener("change", () => {
    if (input("advances_confirmed").value === "on") {
      clearAdvances();
      advancesStatus.textContent = "Importe modificado manualmente. Verificá el respaldo.";
    }
  });
  refreshButton.addEventListener("click", refresh);
  complete.addEventListener("change", controls);
  for (const name of ["company_id", "employee_id", "month"]) {
    input(name)?.addEventListener("change", () => {
      if (input("advances_confirmed").value === "on") {
        input("advances").value = "";
        clearAdvances();
      }
      refresh();
    });
  }
  input("pay_basis")?.addEventListener("change", refresh);
  for (const name of ["days_paid", "days_worked", "hours_worked"]) {
    input(name)?.addEventListener("change", () => {
      if (input("novelties_applied").value || input("novelties_attendance_confirmed").value) {
        clearApproval();
        status.textContent = "Cambiaste un dato conciliado: el ajuste ahora es manual. Revisá las cifras antes de guardar.";
      }
    });
  }
  refresh();
})();
