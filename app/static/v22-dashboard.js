(() => {
  const openModal = id => {
    if (!id) return false;
    const modal = document.getElementById(id);
    if (!modal) return false;
    modal.classList.add('show');
    modal.setAttribute('aria-hidden', 'false');
    const focusable = modal.querySelector('input:not([type="hidden"]),select,textarea,button');
    window.setTimeout(() => focusable?.focus(), 40);
    return true;
  };

  // Permite que los accesos rápidos del dashboard abran directamente el alta correspondiente.
  const params = new URLSearchParams(window.location.search);
  const requestedModal = params.get('open');
  if (requestedModal && openModal(requestedModal)) {
    params.delete('open');
    const clean = `${window.location.pathname}${params.toString() ? `?${params}` : ''}${window.location.hash}`;
    window.history.replaceState({}, '', clean);
  }

  // Refresh the server-rendered monthly panel when returning from REOP.
  // Preserve the selected month, filters and any unsubmitted edits.
  const monthlyPanel = document.getElementById('monthly-work');
  if (monthlyPanel) {
    let refreshing = false;
    let dirty = false;
    let hidden = document.hidden;
    monthlyPanel.addEventListener('input', () => { dirty = true; });
    monthlyPanel.addEventListener('change', () => { dirty = true; });
    const refreshMonthly = async () => {
      if (refreshing || dirty || document.hidden) return;
      refreshing = true;
      try {
        const url = new URL(window.location.href);
        const period = monthlyPanel.querySelector('[name="work_period"]')?.value;
        if (period) url.searchParams.set('work_period', period);
        const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin'});
        if (!response.ok || response.redirected || dirty) return;
        const next = new DOMParser().parseFromString(await response.text(), 'text/html')
          .getElementById('monthly-work');
        if (next && !dirty && !document.hidden) {
          monthlyPanel.innerHTML = next.innerHTML;
        }
      } catch (_) {
        // Keep the last successfully loaded view when offline.
      } finally {
        refreshing = false;
      }
    };
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) hidden = true;
      else if (hidden) { hidden = false; void refreshMonthly(); }
    });
    window.addEventListener('pageshow', event => {
      if (event.persisted) void refreshMonthly();
    });
  }

  // Confirmación visual para enlaces que descargan respaldos/exportaciones.
  document.querySelectorAll('[data-download-action]').forEach(link => {
    link.addEventListener('click', () => {
      link.classList.add('is-working');
      const original = link.textContent;
      link.textContent = 'Preparando…';
      window.setTimeout(() => {
        link.classList.remove('is-working');
        link.textContent = original;
      }, 3000);
    });
  });

  // Evita dobles clics accidentales en accesos del dashboard, sin afectar navegación normal.
  document.querySelectorAll('.dashboard-shell a[href]').forEach(link => {
    link.addEventListener('click', () => {
      if (link.dataset.allowRepeat === 'true') return;
      link.setAttribute('aria-busy', 'true');
    }, { once: true });
  });
})();
