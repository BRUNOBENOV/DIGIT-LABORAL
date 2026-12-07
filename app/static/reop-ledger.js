(() => {
  'use strict';
  const panel = document.getElementById('control-reop');
  if (!panel) return;
  const status = panel.querySelector('[data-ledger-status]');
  const buttons = [...panel.querySelectorAll('[data-read-ledger]')];
  const install = 'Para conectar REOP, instalá o actualizá el asistente de Chrome desde esta pantalla.';
  const connection = panel.querySelector('[data-reop-connection]');
  const setupLink = panel.querySelector('[data-reop-setup]');
  let reading = false;
  let contextRequest = 0;

  function askExtension(message, timeout) {
    return new Promise((resolve, reject) => {
      const runtime = globalThis.chrome?.runtime;
      if (!runtime?.sendMessage) return reject(new Error(install));
      const timer = setTimeout(() => reject(new Error('La consulta del listado tardó demasiado. Volvé a consultar REOP.')), timeout);
      try {
        runtime.sendMessage(panel.dataset.extension, message, result => {
          clearTimeout(timer);
          if (runtime.lastError || !result) reject(new Error(install));
          else if (!result.ok) reject(new Error(result.message || 'REOP no devolvió el listado completo.'));
          else resolve(result);
        });
      } catch (_) { clearTimeout(timer); reject(new Error(install)); }
    });
  }

  function showReview() {
    const url = new URL(window.location.href);
    url.hash = 'control-reop';
    window.history.replaceState(null, '', url);
    window.location.reload();
  }

  function showContext(context) {
    if (!connection) return;
    const actual = context?.state === 'ready' && /^\d{1,20}$/.test(context.patronal) ? context.patronal : '';
    const matches = actual && buttons.some(button => button.dataset.patronal === actual);
    const messages = {
      tab:'En REOP, abrí Liquidación Salario y pulsá el ícono del asistente.',
      login:'Ingresá a REOP y habilitá la pestaña de Liquidación Salario.',
      unknown:'Revisá que el número patronal esté visible en tu cuenta de REOP.',
      ambiguous:'Hay varias patronales visibles en REOP. Verificá qué cuenta está abierta.',
      extension:'Instalá o actualizá el asistente para ver aquí la patronal abierta.',
    };
    const message = actual ? (matches ? 'La patronal de REOP coincide con la planilla.'
      : 'Las patronales difieren. Revisá o corregí el N.º patronal aquí, o cambiá de cuenta en REOP.')
      : messages[context?.state] || messages.unknown;
    connection.dataset.state = matches ? 'ready' : actual || context?.state === 'ambiguous' ? 'warning' : 'idle';
    const number = connection.querySelector('[data-reop-account]');
    number.textContent = actual || 'Por verificar';
    const notice = connection.querySelector('[data-reop-context]');
    if (notice.textContent !== message) notice.textContent = message;
    setupLink.hidden = context?.state !== 'extension';
    // Copy only on explicit operator action; never update master data automatically.
    const editors = [...connection.querySelectorAll('[data-use-reop-patronal]')];
    editors.forEach(button => {
      button.hidden = !actual || Boolean(matches) || editors.length !== 1;
      button.dataset.detectedPatronal = button.hidden ? '' : actual;
    });
  }

  async function refreshContext() {
    if (!connection) return;
    const request = ++contextRequest;
    try {
      const reply = await askExtension({type:'salary-context', protocol:1}, 7000);
      if (request === contextRequest) showContext(reply.context);
    } catch (_) {
      if (request === contextRequest) showContext({state:'extension'});
    }
  }

  connection?.querySelectorAll('[data-use-reop-patronal]').forEach(button => {
    button.addEventListener('click', () => {
      const value = button.dataset.detectedPatronal;
      const input = button.closest('form')?.querySelector('input[name="patronal"]');
      if (input && /^\d{1,20}$/.test(value || '')) {
        input.value = value;
        const confirmed = button.closest('form').querySelector('input[name="confirmed"]');
        if (confirmed) confirmed.checked = false;
        input.focus();
      }
    });
  });
  setupLink?.addEventListener('click', () => { document.getElementById('asistente-reop').open = true; });
  if (connection) {
    void refreshContext();
    window.addEventListener('focus', refreshContext);
  }

  async function recoverReceiptQrs(snapshot, digest, context) {
    const {company, period, patronal, csrf} = context;
    const candidates = snapshot.records.filter(row => row.qrCandidate &&
      /^(confirmado|confirmada)$/i.test(row.status));
    let accepted = 0, attempted = 0;
    for (let index = 0; index < candidates.length; index += 4) {
      const group = candidates.slice(index,index+4);
      status.dataset.state = 'loading';
      status.textContent = 'Recuperando comprobantes REOP (' + (index+1) + '–' + (index+group.length) + ' de ' + candidates.length + ')…';
      const evidence = [];
      // Serial reads avoid concurrent scripts or receipt requests in the portal.
      for (const row of group) {
        try {
          const reply = await askExtension({type:'read-salary-qr',protocol:1,period,patronal,candidate:row.qrCandidate},22000);
          if (reply.evidence) evidence.push({number:row.number,evidence:reply.evidence});
        } catch (_) { /* Never generate a QR without readable evidence. */ }
        attempted++;
      }
      if (!evidence.length) continue;
      const response = await fetch('/app/compliance/salary-import/'+company+'/'+period+'/ledger/qr',{
        method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,Accept:'application/json'},
        body:JSON.stringify({patronal,digest,evidence}),
      });
      const result = await response.json().catch(()=>({}));
      if (!response.ok) throw new Error(result.detail || 'No se pudieron guardar los comprobantes. Volvé a consultar.');
      accepted += Number(result.accepted || 0);
    }
    return {accepted,attempted};
  }

  async function refresh(patronal, {capabilities, quiet = false} = {}) {
    const button = buttons.find(item => item.dataset.patronal === patronal);
    if (!button) throw new Error('Revisá la patronal y volvé a verificar la planilla.');
    if (reading) throw new Error('Ya hay una consulta del listado en curso.');
    reading = true;
    buttons.forEach(item => { item.disabled = true; });
    if (!quiet) {
      status.dataset.state = 'loading';
      status.textContent = 'Consultando Liquidación Salario en REOP…';
    }
    try {
      capabilities ??= await askExtension({type:'ping'}, 7000);
      if (!capabilities.salaryList) throw new Error(install);
      const {period, company, worker, source, category, csrf} = panel.dataset;
      const {snapshot} = await askExtension({type:'read-salary-list', protocol:1, period, patronal}, 120000);
      const response = await fetch('/app/compliance/salary-import/' + company + '/' + period + '/ledger', {
        method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json', 'X-CSRF-Token':csrf, Accept:'application/json'},
        body:JSON.stringify({snapshot, patronal, previous:button.dataset.digest, source_type:source,
          employee_id:worker ? Number(worker) : null, other_category:category,
          refresh_qr:Boolean(capabilities.salaryQr && !quiet)}),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.digest) throw new Error(result.detail || 'No se pudo guardar la lectura del listado en Digit Laboral.');
      button.dataset.digest = result.digest;
      if (capabilities.salaryQr && !quiet) {
        const qr = await recoverReceiptQrs(snapshot,result.digest,{company,period,patronal,csrf});
        result.qrAccepted = qr.accepted;
        result.qrAttempted = qr.attempted;
      }
      ++contextRequest;
      showContext({state:'ready', patronal});
      if (!quiet) {
        status.dataset.state = 'success';
        status.textContent = 'Consulta guardada. Filas pendientes de carga: ' + result.missing + ' de ' + result.checked_rows + '.' +
          (result.qrAttempted !== undefined ? ' QR recuperados: ' + result.qrAccepted + ' de ' + result.qrAttempted + ' comprobantes localizados.' : '');
      }
      return result;
    } catch (error) {
      void refreshContext();
      if (!quiet) {
        status.dataset.state = 'error';
        status.textContent = error.message;
      }
      throw error;
    } finally {
      reading = false;
      buttons.forEach(item => { item.disabled = false; });
    }
  }
  buttons.forEach(button => button.addEventListener('click', async () => {
    try { await refresh(button.dataset.patronal); showReview(); } catch (_) { /* The panel shows the error. */ }
  }));
  panel.querySelectorAll('time[datetime]').forEach(time => {
    const date = new Date(time.dateTime);
    if (!Number.isNaN(date.getTime())) time.textContent = date.toLocaleString('es-PY', {timeZone:'America/Asuncion'});
  });
  window.DigitReopLedger = {refresh, showReview};
})();
