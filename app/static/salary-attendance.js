(() => {
  'use strict';
  const form = document.getElementById('labor-form');
  const panel = form?.querySelector('[data-salary-attendance]');
  if (!panel) return;
  const field = name => form.elements.namedItem(name);
  const names = ['days_worked','hours_worked','payment_method','period_start','period_end'];
  const status = panel.querySelector('[data-attendance-status]');
  const manual = field('attendance_override'), month = field('month');
  let inherited = Object.fromEntries(names.map(name => [name, field(name)?.value || '']));
  if (field('payment_method')?.hasAttribute('data-payment-defaulted')) inherited.payment_method = '';
  let sequence = 0, controller, pending = false;
  const applyForecast = form.querySelector("[data-apply-forecast]");
  applyForecast?.addEventListener("click", () => {
    if (pending || applyForecast.hidden || !applyForecast.dataset.days || !applyForecast.dataset.hours) return;
    for (const [name,key] of [["days_worked","days"],["hours_worked","hours"]]) {
      const input = field(name);
      if (input && !input.readOnly && !input.value) input.value = applyForecast.dataset[key];
    }
    applyForecast.hidden = true;
    form.dispatchEvent(new Event("input", {bubbles:true}));
  });
  function assign(name, value) {
    const input = field(name);
    if (!input) return;
    if (name !== 'payment_method' || input.tagName !== 'SELECT') {
      input.value = value;
      return;
    }
    const selected = value || 'Efectivo';
    input.querySelectorAll('[data-inherited-payment]').forEach(option => option.remove());
    if (![...input.options].some(option => option.value === selected)) {
      const option = document.createElement('option');
      option.value = selected;
      option.textContent = selected + ' (registrado)';
      option.dataset.inheritedPayment = '';
      input.append(option);
    }
    input.value = selected;
  }
  function suggestFullMonthDates() {
    const selected = String(month?.value || '');
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(selected)) return;
    const [year, number] = selected.split('-').map(Number);
    const lastDay = new Date(Date.UTC(year, number, 0)).getUTCDate();
    if (field('period_start') && !field('period_start').value) field('period_start').value = selected + '-01';
    if (field('period_end') && !field('period_end').value)
      field('period_end').value = selected + '-' + String(lastDay).padStart(2, '0');
  }
  function syncBrowserPeriod() {
    const contextMonth = document.querySelector('.dl-context [name="month"]');
    if (contextMonth) contextMonth.value = month.value;
    if (window.location.pathname !== '/app/liquidaciones' ||
        !/^\d{4}-(0[1-9]|1[0-2])$/.test(month.value)) return;
    const url = new URL(window.location.href);
    if (url.searchParams.get('tipo') !== 'salary' || url.searchParams.get('month') === month.value) return;
    url.searchParams.set('month', month.value);
    // An origin record belongs to a single approved month; do not keep a stale ID.
    url.searchParams.delete('calculation_id');
    window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
  }
  function locks() {
    for (const name of names) {
      const input = field(name);
      if (input) {
        const locked = pending || (!manual.checked && Boolean(field('attendance_source_id').value) && inherited[name] !== '');
        if (input.tagName === 'SELECT') input.disabled = locked;
        else input.readOnly = locked;
      }
    }
    manual.disabled = pending;
    field('days_worked').setCustomValidity(pending ? 'Esperá a que termine la consulta de asistencia.' : '');
  }
  manual.addEventListener('change', () => {
    if (!manual.checked && field('attendance_source_id').value) {
      for (const name of names) if (inherited[name] !== '' && field(name)) assign(name, inherited[name]);
    }
    locks();
    status.textContent = manual.checked ? 'Edición manual para esta liquidación. Se conserva la referencia al cálculo de origen.'
      : field('attendance_source_id').value ? 'Asistencia del cálculo aprobado #' + field('attendance_source_id').value + '. Completá solo los datos faltantes.'
      : 'No hay una aprobación vigente para este mes. Ingresá la asistencia real.';
    form.dispatchEvent(new Event('input', {bubbles:true}));
  });
  async function refresh() {
    const request = ++sequence;
    controller?.abort();
    const requestController = new AbortController();
    controller = requestController;
    field('attendance_source_id').value = ''; field('attendance_source_sha256').value = '';
    manual.checked = false;
    inherited = Object.fromEntries(names.map(name => [name, '']));
    for (const name of names) assign(name, '');
    for (const name of ["days_worked","hours_worked"]) if (field(name)) field(name).placeholder = "";
    if (applyForecast) applyForecast.hidden = true;
    syncBrowserPeriod();
    suggestFullMonthDates();
    if (!month.value || !field('company_id')?.value || !field('employee_id')?.value) {
      pending = false; locks(); status.textContent = 'Seleccioná empresa, funcionario y mes para cargar la asistencia.'; return;
    }
    pending = true; locks(); status.textContent = 'Buscando la asistencia aprobada del mes…';
    let timeout;
    try {
      // Evitar que la consulta mantenga bloqueado indefinidamente el guardado.
      // La edición manual no altera cálculos aprobados ni inventa asistencias.
      timeout = window.setTimeout(() => requestController.abort(), 8000);
      const query = new URLSearchParams({company_id:field('company_id').value, employee_id:field('employee_id').value, period:month.value});
      const response = await fetch('/api/liquidaciones/asistencia-salarial?' + query, {credentials:'same-origin',signal:requestController.signal,headers:{Accept:'application/json'}});
      if (!response.ok) throw new Error('Consulta no disponible');
      const proposal = await response.json();
      if (request !== sequence) return;
      field('attendance_source_id').value = proposal.calculation_id || '';
      field('attendance_source_sha256').value = proposal.fingerprint || '';
      inherited = Object.fromEntries(names.map(name => [name, String(proposal.values?.[name] ?? '')]));
      for (const name of names) assign(name, inherited[name]);
      const suggestion = proposal.month_suggestion;
      if (suggestion) {
        for (const name of ['salary','days_paid']) {
          if (field(name)) field(name).value = suggestion[name] ?? '';
        }
        for (const name of ['period_start','period_end']) {
          if (!inherited[name]) assign(name, suggestion[name] ?? '');
        }
        for (const [name,key] of [['days_worked','expected_days'],['hours_worked','expected_hours']]) {
          if (field(name)) field(name).placeholder = suggestion[key] == null ? '' : String(suggestion[key]) + ' previstas';
        }
        if (applyForecast) {
          applyForecast.dataset.days = suggestion.expected_days ?? "";
          applyForecast.dataset.hours = suggestion.expected_hours ?? "";
          applyForecast.hidden = !suggestion.period_finished || suggestion.expected_hours == null || Boolean(field("days_worked")?.value && field("hours_worked")?.value);
        }
        const partial = field('partial_link_reviewed'), evidence = field('partial_link_evidence');
        if (partial) partial.checked = false;
        if (evidence) evidence.value = suggestion.partial_link_evidence || '';
        const partialPanel = form.querySelector('[data-partial-review]');
        if (partialPanel) { partialPanel.hidden = !suggestion.partial; partialPanel.open = Boolean(suggestion.partial); }
        const hint = form.querySelector('[data-month-suggestion]');
        if (hint) {
          hint.textContent = suggestion.error || (suggestion.period_start + ' a ' + suggestion.period_end + ' · ' + (suggestion.days_paid || '—') + ' días remunerados sugeridos' + (suggestion.expected_hours == null ? '' : ' · ' + suggestion.expected_days + ' jornadas / ' + suggestion.expected_hours + ' h previstas') + '. Confirmá asistencia real y ajustes.');
          hint.hidden = false;
        }
        const salaryHint = document.getElementById('salary-history-hint');
        if (salaryHint) { salaryHint.hidden = Number(suggestion.salary) > 0; if (!salaryHint.hidden) salaryHint.textContent = suggestion.error || 'Sin salario fechado para el mes; verificá la base.'; }
      } else if (!proposal.available) suggestFullMonthDates();
      status.textContent = proposal.available ? 'Asistencia del cálculo aprobado #' + proposal.calculation_id + ' · ' + proposal.period + '. Completá solo los datos faltantes.'
        : 'Sin cálculo aprobado para el mes seleccionado. Revisá las fechas del vínculo y completá la asistencia real.';
    } catch (error) {
      if (request !== sequence) return;
      manual.checked = true;
      suggestFullMonthDates();
      status.textContent = error.name === 'AbortError'
        ? 'La consulta de asistencia tardó demasiado. Podés continuar con carga manual y verificar los datos reales.'
        : 'No se pudo cargar la asistencia. Se propone el período del mes seleccionado; confirmá las fechas reales y los días trabajados.';
    } finally {
      if (timeout) window.clearTimeout(timeout);
      if (request === sequence) { pending = false; locks(); form.dispatchEvent(new Event('input', {bubbles:true})); }
    }
  }
  month.addEventListener('change', refresh);
  form.addEventListener('submit', event => { if (pending) { event.preventDefault(); status.textContent = 'Esperá a que termine la consulta de asistencia.'; } }, true);
  locks();
  // Los formularios restaurados por el navegador también deben reflejar su mes real.
  syncBrowserPeriod();
})();

(() => {
  for (const form of document.querySelectorAll('[data-salary-import-details]')) {
    const toggle = form.querySelector('[data-edit-attendance]');
    const originals = new Map([...form.querySelectorAll('[data-attendance-inherited]')].map(input => [input, input.value]));
    toggle?.addEventListener('change', () => {
      for (const [input, original] of originals) {
        input.readOnly = !toggle.checked;
        if (!toggle.checked) input.value = original;
      }
    });
  }
})();
