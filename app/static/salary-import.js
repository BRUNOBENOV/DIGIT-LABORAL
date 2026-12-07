/* Revalidate selection changes and search the reviewed workers. */
(() => {
  'use strict';
  const form = document.querySelector('[data-salary-import-filters]');
  if (form) {
    const status = form.querySelector('[data-import-validation-status]');
    let timer;
    let restorePayment = false;
    function invalidate() {
      for (const exportForm of document.querySelectorAll('[data-download-form]')) {
        exportForm.dataset.reviewStale = 'true';
        exportForm.querySelectorAll('button[type="submit"]').forEach(button => { button.disabled = true; });
        exportForm.querySelectorAll('input[type="checkbox"]').forEach(input => { input.checked = false; });
      }
      if (status) status.textContent = 'Actualizando la verificación…';
    }
    function verify() {
      if (!form.elements.company_id.value || !form.elements.period.value) {
        if (status) status.textContent = 'Seleccioná empresa y mes.';
        return;
      }
      const url = new URL(form.action, window.location.href);
      url.search = new URLSearchParams(new FormData(form)).toString();
      if (restorePayment) url.searchParams.delete('payment_code');
      window.location.assign(url.href);
    }
    form.addEventListener('change', event => {
      window.clearTimeout(timer);
      if (['company_id', 'period'].includes(event.target.name)) restorePayment = true;
      if (event.target.name === 'payment_code') restorePayment = false;
      if (event.target.name === 'company_id') {
        const employee = form.elements.employee_id;
        if (window.DigitEntitySelect) window.DigitEntitySelect.setValue(employee, '');
        else employee.value = '';
      }
      invalidate();
      timer = window.setTimeout(verify, 450);
    });
    form.addEventListener('submit', event => {
      window.clearTimeout(timer);
      if (restorePayment) { event.preventDefault(); verify(); }
    });
    const current = new URL(window.location.href);
    if (!current.searchParams.has('period') && form.elements.company_id.value && form.elements.period.value) {
      timer = window.setTimeout(verify, 450);
    }
  }
  for (const exportForm of document.querySelectorAll('[data-download-form]')) {
    exportForm.addEventListener('submit', event => {
      if (exportForm.dataset.reviewStale === 'true') event.preventDefault();
    }, true);
  }
  // Use the existing protected approval endpoint, then refresh the same
  // export review so the totals, exclusions and review hash are never stale.
  let approving = false;
  for (const approval of document.querySelectorAll('[data-inline-salary-approval]')) {
    approval.addEventListener('submit', async event => {
      event.preventDefault();
      if (approving) return;
      approving = true;
      const buttons = [...document.querySelectorAll('[data-inline-salary-approval] button')];
      const button = approval.querySelector('button');
      const message = document.querySelector('[data-inline-approval-status]');
      const label = button.textContent;
      buttons.forEach(item => { item.disabled = true; });
      button.textContent = 'Aprobando…';
      if (message) {
        message.hidden = false;
        message.dataset.state = 'loading';
        message.textContent = 'Validando la liquidación…';
      }
      try {
        const response = await fetch(approval.action, {
          method: 'POST', body: new FormData(approval),
          headers: {Accept: 'application/json'}, credentials: 'same-origin'
        });
        const contentType = response.headers.get('content-type') || '';
        const data = contentType.includes('application/json') ? await response.json() : null;
        if (!response.ok || !data?.approved || !data.redirect) {
          throw new Error(typeof data?.detail === 'string' ? data.detail : 'No se pudo confirmar la aprobación. Verificá el estado antes de reintentar.');
        }
        const target = new URL(data.redirect, window.location.href);
        if (target.origin !== window.location.origin || target.pathname !== '/app/compliance/salary-import') {
          throw new Error('No se pudo actualizar la vista. Pulsá Verificar archivo.');
        }
        window.location.assign(target.href);
      } catch (error) {
        if (message) {
          message.dataset.state = 'error';
          message.textContent = error.message || 'No se pudo aprobar. Revisá los datos.';
        }
        buttons.forEach(item => { item.disabled = false; });
        button.textContent = label;
        approving = false;
      }
    });
  }
  const search = document.querySelector('[data-import-worker-search]');
  if (search) {
    const rows = [...document.querySelectorAll('[data-import-worker-row]')];
    const count = document.querySelector('[data-import-worker-count]');
    const empty = document.querySelector('[data-import-worker-empty]');
    const normalize = value => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const entries = rows.map(row => ({row, text: normalize(row.textContent)}));
    search.addEventListener('input', () => {
      const query = normalize(search.value.trim());
      const terms = query.split(/\s+/).filter(Boolean);
      let visible = 0;
      for (const entry of entries) {
        const match = terms.every(term => entry.text.includes(term)
          || (/^[\d.-]+$/.test(term) && entry.text.replace(/[.-]/g, '').includes(term.replace(/[.-]/g, ''))));
        entry.row.hidden = !match;
        if (match) visible++;
      }
      if (count) count.textContent = visible + ' de ' + rows.length + ' trabajadores';
      if (empty) empty.hidden = visible !== 0;
    });
  }
  for (const link of document.querySelectorAll('[data-open-attendance]')) {
    link.addEventListener('click', () => {
      const panel = document.getElementById('asistencia-exportacion');
      if (panel) panel.open = true;
    });
  }
  for (const link of document.querySelectorAll('a[href="#pagos-reop"]')) {
    link.addEventListener('click', () => {
      const panel = document.getElementById('pagos-reop');
      if (panel) panel.open = true;
    });
  }
})();
