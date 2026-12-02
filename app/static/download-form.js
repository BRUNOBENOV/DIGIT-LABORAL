/* Deliver an audited file without leaving the validated form. */
(() => {
  'use strict';
  const types = {xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', txt: 'text/plain'};
  const unavailable = 'Abrí «Asistente REOP para Chrome» en esta pantalla para instalar o actualizar la extensión.';
  const protocol = 1;
  const reviewMessages = {
    patronal: 'Revisá la patronal abierta en REOP. El lote sigue preparado.',
    'active-job': 'REOP muestra una carga activa. Abrí el trabajo en el portal para continuar.',
    importer: 'Abrí el importador de REOP y seguí el aviso del asistente.',
    login: 'Ingresá a REOP y volvé a abrir el asistente en Liquidación Salario.',
    portal: 'Abrí Liquidación Salario y pulsá el ícono del asistente.',
  };

  function extensionMessage(id, message) {
    return new Promise((resolve, reject) => {
      const runtime = globalThis.chrome?.runtime;
      if (!runtime?.sendMessage) { reject(new Error(unavailable)); return; }
      const timer = window.setTimeout(() => reject(new Error('El asistente tardó en responder. Revisá su estado en REOP.')), 7000);
      try {
        runtime.sendMessage(id, message, result => {
          window.clearTimeout(timer);
          if (runtime.lastError || !result) reject(new Error(unavailable));
          else if (!result.ok) reject(new Error(result.message || 'El asistente no recibió la planilla.'));
          else resolve(result);
        });
      } catch (_) {
        window.clearTimeout(timer);
        reject(new Error(unavailable));
      }
    });
  }

  function encodeFile(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',', 2)[1]);
      reader.onerror = () => reject(new Error('No se pudo leer la planilla generada.'));
      reader.readAsDataURL(blob);
    });
  }

  function progressText(batchId, progress) {
    const {phase, step, jobsAhead, rows, valid, errors, imported} = progress;
    const queued = jobsAhead === 1 ? ' Hay 1 trabajo por delante.' : jobsAhead > 1 ? ` Hay ${jobsAhead} trabajos por delante.` : '';
    const steps = {
      'validation-queued': 'Prevalidación en cola en REOP.' + queued,
      validating: `REOP está prevalidando. ${valid + errors} de ${rows} filas revisadas.`,
      'import-queued': 'Importación en cola en REOP.' + queued,
      importing: `REOP está importando. ${imported} de ${rows} filas importadas.`,
    };
    const messages = {
      attached: 'Excel adjuntado en REOP. Continuá en el importador.',
      'validation-requested': 'Prevalidación solicitada. Esperá el resultado en REOP.',
      processing: steps[step] || 'REOP está procesando el lote.',
      corrections: `REOP solicita correcciones. ${valid} sin errores y ${errors} con errores. Revisá el detalle en el portal.`,
      prevalidated: `REOP prevalidó ${valid} de ${rows} filas sin errores. Revisá el resultado e importá en el portal.`,
      imported: `REOP importó ${imported} de ${rows} filas. Revisá y confirmá las comunicaciones en el portal.`,
    };
    return `Lote #${batchId} · ${messages[phase]}`;
  }

  document.querySelectorAll('form[data-download-form]').forEach(form => {
    const buttons = [...form.querySelectorAll('button[type="submit"]')];
    const assistantId = form.dataset.reopAssistantId;
    const bridgeButton = form.querySelector('[data-reop-browser]');
    const portalLink = form.querySelector('[data-reop-open]');
    const downloadButton = form.querySelector('[data-download-file]');
    const existingFile = form.querySelector('[data-reop-file]');
    const status = form.querySelector('[data-download-status]');
    const meter = form.querySelector('[data-reop-progress]');
    const batchLink = form.querySelector('[data-download-batch]');
    const resumeButton = form.querySelector('[data-reop-resume]');
    let savedBatch;
    try { savedBatch = JSON.parse(form.dataset.savedBatch || 'null'); } catch (_) { savedBatch = null; }
    if (!buttons.length || !status) return;
    if (bridgeButton && assistantId) bridgeButton.hidden = false;
    if (bridgeButton && savedBatch && !savedBatch.reusable) bridgeButton.disabled = true;
    let busy = false;
    let followToken = 0;
    let followTimer;
    let linkedBatch;
    let reopActive = false;
    const notify = (text, state, progress, working = false) => {
      status.hidden = false;
      status.textContent = text;
      status.dataset.state = state;
      status.dataset.working = String(working || progress?.phase === 'processing' || progress?.phase === 'validation-requested');
      if (meter) {
        const counting = progress?.step === 'validating' || ['corrections', 'prevalidated'].includes(progress?.phase);
        const importing = progress?.step === 'importing' || progress?.phase === 'imported';
        meter.hidden = !(progress?.rows > 0 && (counting || importing));
        if (!meter.hidden) {
          meter.max = progress.rows;
          meter.value = importing ? progress.imported : progress.valid + progress.errors;
        }
      }
    };
    function displayProgress(id, progress, suffix = '') {
      const style = progress.phase === 'corrections' ? 'error'
        : ['prevalidated', 'imported'].includes(progress.phase) ? 'success' : 'loading';
      notify(progressText(id, progress) + suffix, style, progress);
    }
    function stillReviewed() {
      if (form.dataset.reviewStale !== 'true' && form.reportValidity()) return true;
      notify('Revisá la selección y confirmá los datos de la planilla para continuar.', 'error');
      return false;
    }
    function linkBatch(batchId) {
      if (!batchLink || !/^\d+$/.test(String(batchId || ''))) return;
      const url = new URL(batchLink.href, window.location.origin);
      url.searchParams.set('batch_id', batchId);
      url.hash = 'lote-' + batchId;
      batchLink.href = url.href;
      batchLink.hidden = false;
    }
    async function persistProgress(batchId, progress) {
      try {
        const response = await fetch('/app/compliance/salary-import/batches/' + batchId + '/progress', {
          method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': form.elements.csrf_token.value},
          body: JSON.stringify(progress),
        });
        return response.ok && !response.redirected;
      } catch (_) { return false; }
    }
    async function reconcileImported(batchId, progress) {
      if (bridgeButton) bridgeButton.disabled = true;
      try {
        await window.DigitReopLedger.refresh(bridgeButton.dataset.patronal);
        window.DigitReopLedger.showReview();
      } catch (error) {
        displayProgress(batchId, progress, ' Conciliación pendiente. ' + error.message);
      }
    }
    const filename = (header, fallback) => {
      const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(header);
      const plain = /filename="([^"]+)"|filename=([^;]+)/i.exec(header);
      let value = plain?.[1] || plain?.[2] || fallback;
      if (utf8) { try { value = decodeURIComponent(utf8[1]); } catch (_) { /* Use plain filename. */ } }
      return value.replace(/[\\/\x00-\x1f\x7f]/g, '-').trim().slice(0, 180) || fallback;
    };
    function showReopAction(active, readyToImport = false) {
      if (!bridgeButton || !portalLink || !downloadButton || !existingFile) return;
      reopActive = Boolean(active && linkedBatch);
      bridgeButton.hidden = reopActive;
      downloadButton.hidden = reopActive;
      existingFile.hidden = !reopActive;
      if (reopActive) existingFile.href = `/app/compliance/batches/${linkedBatch}/download`;
      portalLink.classList.toggle('primary', reopActive);
      portalLink.classList.toggle('ghost', !reopActive);
      portalLink.textContent = reopActive
        ? (readyToImport ? 'Revisar para importar ↗' : 'Ver estado en REOP ↗')
        : 'Abrir REOP ↗';
    }
    function stopFollowing() {
      followToken++;
      window.clearTimeout(followTimer);
      showReopAction(false);
    }
    portalLink?.addEventListener('click', async event => {
      if (!linkedBatch || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      try {
        await extensionMessage(assistantId, {type: 'open-portal', batchId: linkedBatch});
      } catch (_) {
        linkedBatch = undefined;
        showReopAction(false);
        notify('Volvé a pulsar «Abrir REOP» para abrir el portal.', 'loading');
      }
    });
    function follow(batchId) {
      window.clearTimeout(followTimer);
      const token = ++followToken;
      let previous = '';
      let saved = '';
      let failures = 0;
      async function check() {
        try {
          const state = await extensionMessage(assistantId, {type: 'status', batchId});
          if (token !== followToken) return;
          failures = 0;
          if (!state.active) {
            showReopAction(false);
            notify(`Terminó el seguimiento del lote #${batchId}. Consultá el estado en REOP.`, 'loading');
            return;
          }
          const progress = state.progress;
          if (progress) {
            const fingerprint = JSON.stringify(progress);
            if (fingerprint !== previous) {
              previous = fingerprint;
              showReopAction(!['corrections', 'imported'].includes(progress.phase), progress.phase === 'prevalidated');
              displayProgress(batchId, progress);
            }
            if (fingerprint !== saved) {
              const persisted = await persistProgress(batchId, progress);
              if (token !== followToken) return;
              if (persisted) saved = fingerprint;
              if (progress.phase === 'imported' && bridgeButton) bridgeButton.disabled = true;
              if (!persisted) {
                displayProgress(batchId, progress, ' Digit volverá a intentar guardar este estado.');
                previous = '';
              } else if (progress.phase === 'imported') {
                await reconcileImported(batchId, progress);
                return;
              }
            }
          } else if (Object.hasOwn(reviewMessages, state.review) && state.review !== previous) {
            previous = state.review;
            notify(`Lote #${batchId} · ${reviewMessages[state.review]}`, 'loading');
          }
          followTimer = window.setTimeout(check, 3000);
        } catch (_) {
          if (token !== followToken) return;
          if (++failures <= 3) {
            notify(`Retomando el seguimiento del lote #${batchId}…`, 'loading', null, true);
            previous = '';
            followTimer = window.setTimeout(check, 2000 * failures);
            return;
          }
          notify(`Se interrumpió el seguimiento del lote #${batchId}. Revisá su estado en REOP.`, 'error');
          if (resumeButton && savedBatch?.resumeKey) resumeButton.hidden = false;
        }
      }
      followTimer = window.setTimeout(check, 3000);
    }
    async function resume(explicit = false) {
      if (!savedBatch?.resumeKey || !assistantId) return;
      const token = followToken;
      linkedBatch = String(savedBatch.id);
      linkBatch(linkedBatch);
      if (portalLink) portalLink.hidden = false;
      if (savedBatch.progress) displayProgress(linkedBatch, savedBatch.progress, ' Último estado guardado.');
      try {
        const capabilities = await extensionMessage(assistantId, {type: 'ping'});
        if (token !== followToken) return;
        if (!capabilities.resume) {
          if (explicit) notify('Para retomar el seguimiento, actualizá el asistente de Chrome desde esta página.', 'loading');
          return;
        }
        const state = await extensionMessage(assistantId, {
          type: 'resume', batchId: linkedBatch, resumeKey: savedBatch.resumeKey,
        });
        if (token !== followToken) return;
        if (!state.active) {
          if (explicit || !savedBatch.progress) notify('Lote #' + linkedBatch + ' guardado. Consultá el resultado en REOP antes de volver a cargar.', 'loading');
          return;
        }
        if (resumeButton) resumeButton.hidden = true;
        if (state.progress) {
          displayProgress(linkedBatch, state.progress);
          const persisted = await persistProgress(linkedBatch, state.progress);
          if (state.progress.phase === 'imported' && (explicit || savedBatch.progress?.phase !== 'imported')) {
            if (persisted) await reconcileImported(linkedBatch, state.progress);
            else follow(linkedBatch);
            return;
          }
        }
        showReopAction(!['corrections', 'imported'].includes(state.progress?.phase), state.progress?.phase === 'prevalidated');
        if (state.progress?.phase !== 'imported') follow(linkedBatch);
      } catch (_) {
        if (explicit) notify('El lote está guardado. Revisá REOP o actualizá el asistente para retomar el seguimiento.', 'loading');
      }
    }
    resumeButton?.addEventListener('click', () => resume(true));
    if (savedBatch) {
      linkBatch(savedBatch.id);
      if (savedBatch.resumeKey) resume();
    }
    form.addEventListener('submit', async event => {
      if (event.defaultPrevented) return;
      event.preventDefault();
      if (form.dataset.reviewStale === 'true') return;
      if (busy) return;
      const button = event.submitter || buttons[0];
      const bridge = Boolean(assistantId && bridgeButton && button === bridgeButton);
      if (reopActive) {
        (bridge ? portalLink : existingFile).click();
        return;
      }
      if (!form.reportValidity()) return;
      stopFollowing();
      busy = true;
      const original = button.textContent;
      const previousDisabled = buttons.map(submitter => submitter.disabled);
      buttons.forEach(submitter => { submitter.disabled = true; });
      button.textContent = bridge ? 'Preparando carga…' : 'Preparando descarga…';
      button.setAttribute('aria-busy', 'true');
      if (batchLink) batchLink.hidden = true;
      notify(bridge ? 'Conectando con el asistente de Chrome…' : 'Generando el archivo…', 'loading', null, true);
      const controller = new AbortController();
      let timer;
      let objectUrl;
      let separateWindows = false;
      let tracking = false;
      let directPrevalidation = false;
      let startFromDigit = false;
      let capabilities;
      try {
        if (bridge) {
          const state = await extensionMessage(assistantId, {type: 'ping'});
          capabilities = state;
          if (state.protocol !== protocol) throw new Error(unavailable);
          separateWindows = state.separateWindows === true;
          tracking = state.tracking === true;
          directPrevalidation = state.directPrevalidation === true;
          startFromDigit = state.startFromDigit === true;
          if (state.busy) {
            if (portalLink) portalLink.hidden = false;
            throw new Error('Ya hay un lote pendiente. Adjuntalo o descartalo desde el asistente en REOP.');
          }
        }
        const action = new URL(form.action, window.location.href);
        if (action.origin !== window.location.origin) throw new Error('Destino de descarga inválido. Recargá la pantalla.');
        const body = new FormData(form);
        if (bridge) {
          notify('Consultando la patronal y los duplicados en REOP…', 'loading', null, true);
          const ledger = window.DigitReopLedger;
          if (!ledger) throw new Error('Recargá la página para activar el control de duplicados.');
          const result = await ledger.refresh(bridgeButton.dataset.patronal, {capabilities, quiet:true});
          if (!stillReviewed()) return;
          const partial = body.get('only_missing') === 'true';
          if (!result.missing || (!partial && result.missing !== result.checked_rows) ||
              (partial && result.digest !== body.get('ledger_digest'))) {
            ledger.showReview();
            return;
          }
          body.set('ledger_digest', result.digest);
          body.set('delivery', 'reop-browser');
          notify('Preparando el Excel con las filas verificadas…', 'loading', null, true);
        }
        timer = window.setTimeout(() => controller.abort(), 30000);
        const response = await fetch(action.href, {
          method: 'POST', body, credentials: 'same-origin',
          headers: {'Accept': 'application/json'}, signal: controller.signal,
        });
        if (response.redirected) throw new Error('La sesión cambió o venció. Ingresá nuevamente y volvé a verificar la planilla.');
        const contentType = (response.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
        if (!response.ok) {
          let detail;
          if (contentType === 'application/json') {
            const data = await response.json();
            if (typeof data.detail === 'string') detail = data.detail;
          }
          throw new Error(detail || (response.status === 403
            ? 'La sesión o el permiso de descarga no son válidos. Recargá la pantalla y volvé a verificar.'
            : 'No se pudo generar el archivo. Tus datos siguen en esta pantalla; podés reintentar la descarga.'));
        }
        const format = form.dataset.downloadFormat;
        const disposition = response.headers.get('content-disposition') || '';
        if (!types[format] || contentType !== types[format] || !/^attachment\b/i.test(disposition)) {
          throw new Error('El servidor no devolvió el archivo esperado. Volvé a verificar la planilla antes de reintentar.');
        }
        const blob = await response.blob();
        if (!blob.size) throw new Error('El archivo recibido está vacío. Volvé a verificar la planilla.');
        const fileName = filename(disposition, `salarios.${format}`);
        const batchId = response.headers.get('X-Integration-Batch-Id');
        linkBatch(batchId);
        if (/^\d+$/.test(batchId || '')) {
          let reuse = form.elements.reuse_batch_id;
          if (!reuse) {
            reuse = document.createElement('input');
            reuse.type = 'hidden';
            reuse.name = 'reuse_batch_id';
            form.append(reuse);
          }
          reuse.value = batchId;
        }
        if (bridge) {
          if (format !== 'xlsx' || blob.size > 5 * 1024 * 1024 || !/^\d+$/.test(batchId || '')) {
            throw new Error('El archivo generado no es apto para el asistente de Chrome. Revisá el lote.');
          }
          const base64 = await encodeFile(blob);
          if (!stillReviewed()) return;
          const resumeKey = response.headers.get('X-REOP-Resume-Key');
          const staged = await extensionMessage(assistantId, {
            type: 'stage', protocol, batchId, prevalidate: startFromDigit, filename: fileName, base64,
            period: response.headers.get('X-REOP-Period'), patronal: response.headers.get('X-REOP-Patronal'),
            rows: response.headers.get('X-REOP-Rows'), sha256: response.headers.get('X-REOP-SHA256'),
            resumeKey,
          });
          if (tracking && resumeKey) savedBatch = {id:batchId, resumeKey};
          if (portalLink) portalLink.hidden = false;
          linkedBatch = startFromDigit ? batchId : undefined;
          showReopAction(true);
          if (staged.autoStarted) {
            notify(`Lote #${batchId} · Abriendo el importador en tu pestaña de REOP…`, 'loading', null, true);
          } else if (startFromDigit) {
            notify(`Lote #${batchId} preparado por 10 minutos. En Liquidación Salario, pulsá el ícono del asistente para prevalidar.`, 'success');
          } else {
            const reopWindow = separateWindows ? 'en este perfil de Chrome' : 'en esta misma ventana de Chrome';
            const instructions = directPrevalidation
              ? 'Elegí «Adjuntar y prevalidar» en el asistente.'
              : 'Actualizá la extensión desde esta página para prevalidar.';
            notify(`Lote #${batchId} preparado por 10 minutos. Dejá esta pestaña abierta. En REOP, ${reopWindow}, abrí Liquidación Salario y pulsá la extensión. ${instructions}`, 'success');
          }
          if (tracking) follow(batchId);
        } else {
          objectUrl = URL.createObjectURL(blob);
          const link = document.createElement('a');
          link.href = objectUrl;
          link.download = fileName;
          document.body.append(link);
          try { link.click(); } finally { link.remove(); }
          notify('Archivo generado. Revisá la carpeta de descargas. Confirmá la presentación en el portal oficial.', 'success');
        }
      } catch (error) {
        notify(error.name === 'AbortError'
          ? 'La descarga tardó demasiado. Conservamos la planilla y podés volver a intentar.'
          : (error instanceof TypeError ? 'No se pudo conectar con el servidor. Revisá la conexión y volvé a intentar.' : error.message), 'error');
      } finally {
        window.clearTimeout(timer);
        if (objectUrl) window.setTimeout(() => URL.revokeObjectURL(objectUrl), 15000);
        busy = false;
        buttons.forEach((submitter, index) => { submitter.disabled = form.dataset.reviewStale === 'true' || previousDisabled[index]; });
        button.textContent = original;
        button.removeAttribute('aria-busy');
      }
    });
  });
})();
