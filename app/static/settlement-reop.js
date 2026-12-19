(() => {
  'use strict';
  const panel = document.querySelector('#recibo-reop');
  if (!panel) return;
  const base = panel.dataset.base;
  const status = panel.querySelector('[data-reop-status]');
  if (status) {
    const messages = {
      verified: 'REOP confirma el número, la patronal y la fecha. Se conserva el PDF original con sus dos QR.',
      unavailable: 'Original archivado. No se pudo confirmar la vigencia en línea. El recibo de Digit sale sin QR.',
      no_employer: 'Original archivado. Falta el número patronal para consultar REOP.',
      conflict: 'REOP no confirma los datos de esta liquidación. La descarga principal se emite sin logo del MTESS ni QR.',
      missing: 'El original dejó de coincidir. Revisá el expediente antes de emitir.'
    };
    status.textContent = 'Consultando el QR en REOP…';
    fetch(base + '/reop-estado', {cache:'no-store', redirect:'error', signal:AbortSignal.timeout(14000)})
      .then(r => r.json())
      .then(data => { status.textContent = messages[data.status] || messages.unavailable; })
      .catch(() => { status.textContent = messages.unavailable; });
    return;
  }
  const form = panel.querySelector('[data-attach-settlement]');
  if (!form) return;
  const read = panel.querySelector('[data-read-settlement]');
  const message = panel.querySelector('[data-reop-message]');
  const submit = form.querySelector('button[type="submit"]');
  const fallback = 'Usá el asistente actualizado en la pestaña del PDF de REOP o subí el original descargado.';
  function fromChrome() {
    const runtime = globalThis.chrome?.runtime;
    return new Promise((resolve, reject) => {
      if (!runtime?.sendMessage) return reject(new Error(fallback));
      const timer = setTimeout(() => reject(new Error(fallback)), 19000);
      runtime.sendMessage(panel.dataset.extension, {type:'read-settlement-pdf', protocol:1}, reply => {
        clearTimeout(timer);
        if (runtime.lastError || !reply?.ok || typeof reply.pdf !== 'string' || reply.pdf.length > 2800000) {
          return reject(new Error(reply?.message || fallback));
        }
        try {
          const bytes = Uint8Array.from(atob(reply.pdf), ch => ch.charCodeAt(0));
          resolve(new File([bytes], 'REOP-terminacion.pdf', {type:'application/pdf'}));
        } catch (_) { reject(new Error(fallback)); }
      });
    });
  }
  async function upload(portal) {
    if (submit.disabled) return;
    read.disabled = submit.disabled = true;
    message.textContent = portal ? 'Leyendo el PDF abierto en REOP…' : 'Verificando el PDF…';
    try {
      const body = new FormData(form);
      if (portal) body.set('file', await fromChrome());
      if (body.get('file').size > 2097152) throw new Error('El PDF supera 2 MB.');
      message.textContent = 'Cotejando original, copia y consulta del MTESS…';
      const response = await fetch(form.action, {method:'POST',body,cache:'no-store'});
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(typeof error.detail === 'string' ? error.detail : 'No se pudo vincular el archivo. Revisá el PDF.');
      }
      if (!response.redirected || new URL(response.url).pathname !== base) {
        throw new Error('Volvé a abrir la liquidación y verificá tu sesión.');
      }
      location.reload();
    } catch (error) {
      message.textContent = error.message || fallback;
    } finally {
      submit.disabled = read.disabled = false;
    }
  }
  form.addEventListener('submit', e => { e.preventDefault(); upload(false); });
  read.addEventListener('click', () => upload(true));
})();
