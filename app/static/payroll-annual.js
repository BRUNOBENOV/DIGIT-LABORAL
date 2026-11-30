(() => {
  "use strict";
  const panel = document.querySelector("[data-payroll-annual-panel]"), form = panel?.closest("form");
  if (!form) return;
  const field = name => form.elements.namedItem(name);
  const annual = field("annual_remuneration"), origin = field("annual_origin"), fingerprint = field("annual_payroll_fingerprint");
  const status = panel.querySelector("[data-annual-status]"), manual = panel.querySelector("[data-annual-manual]");
  const review = field("annual_history_reviewed"), reviewRow = panel.querySelector("[data-annual-review]");
  const items = field("annual_history_items");
  const isPrivate = panel.dataset.private === "true";
  const initial = {origin:origin.value, fingerprint:fingerprint.value};
  const formatter = new Intl.NumberFormat("es-PY", {maximumFractionDigits:2});
  const money = value => value == null ? "—" : "Gs. " + formatter.format(value);
  let sequence = 0, controller, timer, accrualSequence = 0, accrualController, accrualTimer, applying = false, known = null;
  const emit = () => form.dispatchEvent(new CustomEvent("settlement:annual", {detail:known}));
  const usingSources = () => ["payroll", "salary_records"].includes(origin.value);
  const sync = () => {
    annual.readOnly = usingSources();
    if (manual) manual.hidden = !usingSources();
  };
  const editor = () => form.querySelector('[data-concept-editor="aguinaldo"]');
  const invalidateAccrual = () => {
    clearTimeout(accrualTimer); ++accrualSequence; accrualController?.abort();
    known = null; emit();
  };
  const updateAccrual = async () => {
    const current = ++accrualSequence, value = annual.value;
    accrualController?.abort();
    if (!value || !annual.validity.valid) return;
    accrualController = new AbortController();
    const body = new URLSearchParams({kind:"settlement", annual_remuneration:value, csrf_token:field("csrf_token")?.value || ""});
    try {
      const response = await fetch("/herramientas/aguinaldo/previsualizar", {method:"POST", body, credentials:"same-origin", signal:accrualController.signal, headers:{Accept:"application/json"}});
      const data = await response.json();
      if (current !== accrualSequence || value !== annual.value || !response.ok) return;
      known = {value, accrued:data.aguinaldo_accrued}; emit();
    } catch (error) {
      if (error.name !== "AbortError" && current === accrualSequence && status) status.textContent = "No se pudo actualizar el aguinaldo. Pulsá Recalcular para verificar el importe.";
    }
  };
  const resetReview = () => {
    if (!review) return;
    review.checked = false;
    reviewRow.hidden = true;
  };
  const makeManual = () => {
    resetReview(); items.value = ""; origin.value = "manual"; fingerprint.value = ""; sync();
    panel.querySelectorAll("[data-annual-item]").forEach(input => { input.checked = false; input.disabled = true; });
  };
  const clearSources = () => {
    resetReview();
    if (!usingSources()) return;
    annual.value = ""; origin.value = "auto"; fingerprint.value = ""; sync(); invalidateAccrual();
    applying = true; annual.dispatchEvent(new Event("input", {bubbles:true})); applying = false;
  };
  const apply = data => {
    const unchanged = origin.value === data.origin && fingerprint.value === data.fingerprint && annual.value === String(data.annual_remuneration);
    invalidateAccrual();
    applying = true;
    annual.value = String(data.annual_remuneration);
    origin.value = data.origin; fingerprint.value = data.fingerprint;
    if (!unchanged) resetReview();
    if (reviewRow) reviewRow.hidden = !data.can_review_history;
    sync();
    if (!unchanged) annual.dispatchEvent(new Event("input", {bubbles:true}));
    applying = false;
    known = {value:annual.value, accrued:data.aguinaldo_accrued}; emit();
    editor().querySelector("summary").textContent = "Ver remuneración anual y pagos previos";
  };
  const showSources = data => {
    const activeToken = document.activeElement?.dataset?.annualItem;
    const body = panel.querySelector("[data-annual-periods]"); body.replaceChildren();
    panel.querySelector("[data-annual-items-help]").hidden = !data.periods.some(row => row.history_components?.length);
    for (const row of data.periods) {
      const tr = document.createElement("tr");
      const sourceStatus = row.status === "Sin nómina" ? "Sin registro salarial" : row.status;
      for (const value of [row.period, money(row.remuneration), sourceStatus]) {
        const td = document.createElement("td"); td.textContent = value; tr.appendChild(td);
      }
      const receipt = Number.isInteger(row.calculation_id) && row.calculation_id > 0;
      const payroll = Number.isInteger(row.payroll_id) && row.payroll_id > 0;
      if (receipt || payroll) {
        const link = document.createElement("a");
        link.href = receipt ? "/app/reports/liquidaciones-salarios/" + row.calculation_id : "/app/payrolls/" + row.payroll_id;
        link.textContent = row.period;
        tr.firstChild.replaceChildren(link);
      }
      if (row.history_components?.length) {
        const source = tr.lastChild;
        const base = document.createElement("div");
        base.textContent = "Salario de origen " + money(row.recorded_remuneration);
        source.appendChild(base);
        for (const item of row.history_components) {
          const label = document.createElement("label");
          const input = document.createElement("input");
          input.type = "checkbox"; input.dataset.annualItem = item.token; input.dataset.code = item.code;
          input.checked = item.included; input.disabled = origin.value === "manual";
          input.setAttribute("aria-label", "Sumar " + item.code + " de " + row.period);
          label.append(input, " " + item.code + " · " + formatter.format(item.amount));
          const line = document.createElement("div"); line.appendChild(label); source.appendChild(line);
        }
      }
      body.appendChild(tr);
    }
    panel.querySelector("[data-annual-coverage]").textContent = `${data.window_start} a ${data.window_end} · ${data.included_count} de ${data.expected_count} meses con importe aplicado · ${data.is_complete ? "Cobertura verificada" : "Revisión pendiente"}`;
    panel.querySelector("[data-annual-methodology]").textContent = data.methodology;
    if (activeToken) {
      const previous = Array.from(body.querySelectorAll("[data-annual-item]")).find(input => input.dataset.annualItem === activeToken);
      previous?.focus({preventScroll:true});
    }
  };
  const load = async (force = false) => {
    clearTimeout(timer);
    const current = ++sequence; controller?.abort();
    const names = ["company_id","employee_id","start_date","end_date"];
    if (names.some(name => !field(name)?.value || field(name).value === "0")) {
      status.textContent = "Seleccioná empresa y funcionario y completá las fechas para consultar sus salarios.";
      panel.setAttribute("aria-busy","false");
      return;
    }
    controller = new AbortController(); panel.setAttribute("aria-busy","true");
    status.textContent = "Consultando remuneraciones del año…";
    const params = new URLSearchParams(names.map(name => [name,field(name).value]));
    if (items.value) params.set("annual_history_items", items.value);
    try {
      const response = await fetch("/api/liquidaciones/remuneracion-anual?" + params, {credentials:"same-origin", signal:controller.signal, headers:{Accept:"application/json"}});
      const data = await response.json();
      if (current !== sequence) return;
      if (!response.ok) {
        if (response.status === 404 || response.status === 422) clearSources();
        if (response.status === 422 && items.value) {
          items.value = ""; resetReview(); panel.querySelector("[data-annual-periods]").replaceChildren();
        }
        status.textContent = typeof data.detail === "string" ? data.detail : "No se pudieron consultar los salarios. Revisá las fechas.";
        return;
      }
      if (data.is_available && (force || origin.value !== "manual")) {
        apply(data);
        status.textContent = data.is_complete
          ? "Remuneración anual cargada desde los salarios guardados."
          : review?.checked && data.can_review_history
            ? "Importes del historial revisados."
            : `Subtotal cargado de ${data.included_count} de ${data.expected_count} meses. ` + data.warnings.join(" ");
      } else {
        if (!data.is_available) clearSources();
        status.textContent = data.is_available
          ? "Ingreso manual conservado. Usá «Actualizar desde salarios» para traer la suma disponible."
          : data.warnings.join(" ") || "Revisá las fuentes para completar el importe anual.";
        if (!annual.value) editor().open = true;
      }
      showSources(data);
    } catch (error) {
      if (error.name !== "AbortError" && current === sequence) status.textContent = "No se pudieron consultar los salarios. Intentá actualizarlos o ingresá el monto según los recibos.";
    } finally { if (current === sequence) panel.setAttribute("aria-busy","false"); }
  };
  panel.querySelector("[data-annual-load]")?.addEventListener("click", () => load(true));
  panel.addEventListener("change", event => {
    const input = event.target;
    if (!input.dataset.annualItem) return;
    if (input.checked && input.dataset.code.startsWith("HOR")) {
      for (const other of input.closest("tr").querySelectorAll("[data-annual-item]")) {
        if (other !== input && other.dataset.code.startsWith("HOR") &&
            (other.dataset.code === "HOREXT" || input.dataset.code === "HOREXT")) other.checked = false;
      }
    }
    items.value = Array.from(panel.querySelectorAll("[data-annual-item]:checked"), el => el.dataset.annualItem).sort().join(",");
    resetReview();
    load(true);
  });
  manual?.addEventListener("click", () => {
    ++sequence; controller?.abort(); panel.setAttribute("aria-busy","false"); makeManual();
    editor().open = true; annual.focus();
    status.textContent = "Ingreso manual habilitado. Revisá el total anual según los recibos.";
    applying = true; annual.dispatchEvent(new Event("input", {bubbles:true})); applying = false;
  });
  form.addEventListener("input", event => {
    if (event.target !== annual || applying) return;
    ++sequence; controller?.abort(); panel.setAttribute("aria-busy","false");
    makeManual(); invalidateAccrual();
    if (status) status.textContent = "Remuneración anual ingresada manualmente según los recibos.";
    accrualTimer = setTimeout(updateAccrual,500);
  });
  const changedContext = event => {
    if (!["start_date","end_date","company_id","employee_id"].includes(event.target.name)) return;
    clearTimeout(timer); ++sequence; controller?.abort();
    items.value = "";
    clearSources();
    if (isPrivate) {
      panel.querySelector("[data-annual-periods]").replaceChildren();
      panel.querySelector("[data-annual-coverage]").textContent = "Actualizando intervalo…";
      status.textContent = "Actualizando los salarios del intervalo…";
      timer = setTimeout(() => load(),300);
    }
  };
  form.addEventListener("input", changedContext); form.addEventListener("change", changedContext);
  form.addEventListener("settlement:request-annual", emit);
  form.addEventListener("reset", () => {
    clearTimeout(timer); ++sequence; controller?.abort(); invalidateAccrual();
    setTimeout(() => {
      if (reviewRow) reviewRow.hidden = true;
      origin.value = initial.origin; fingerprint.value = initial.fingerprint;
      if (origin.value === "auto" && annual.value) makeManual();
      sync(); updateAccrual(); if (isPrivate) load();
    },0);
  });
  if (origin.value === "auto" && annual.value) makeManual();
  sync(); updateAccrual(); if (isPrivate) load();
})();
