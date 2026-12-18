(() => {
  "use strict";
  const root = document.querySelector("[data-lazy-salary-history]");
  if (!root) return;
  const initial = root.querySelector("[data-load-salary-history]");
  const status = root.querySelector("[data-salary-history-status]");
  if (!initial || !status || !window.fetch || !window.DOMParser) return;
  let current = null, loading = false;
  function historyURL(value) {
    const url = new URL(value, window.location.href);
    if (url.origin !== window.location.origin || url.pathname !== "/app/liquidaciones" ||
        url.searchParams.get("tipo") !== "salary" || url.hash !== "#labor-history") return null;
    url.searchParams.delete("fast");
    return url;
  }
  async function load(value) {
    const url = historyURL(value);
    if (!url || loading) return;
    loading = true;
    root.setAttribute("aria-busy", "true");
    status.hidden = false;
    status.textContent = "Cargando historial…";
    try {
      const response = await fetch(url.href, {credentials:"same-origin", cache:"no-store", signal:AbortSignal.timeout(30000)});
      if (!response.ok || new URL(response.url).pathname !== "/app/liquidaciones") throw new Error("Historial no disponible");
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      const details = doc.querySelector("details#labor-history");
      if (!details) throw new Error("Historial no disponible");
      const next = document.importNode(details, true);
      next.removeAttribute("id");
      next.open = true;
      // Viewing a receipt must not replace the unsaved salary form.
      for (const link of next.querySelectorAll(".dl-trace-actions a")) {
        link.target = "_blank"; link.rel = "noopener";
      }
      if (current) current.replaceWith(next);
      else { root.append(next); initial.parentElement.hidden = true; }
      current = next;
      status.hidden = true;
    } catch (_) {
      status.textContent = "No se pudo cargar el historial. Volvé a intentar o abrilo en otra pestaña.";
      const retry = document.createElement("a");
      retry.href = url.href; retry.target = "_blank"; retry.rel = "noopener";
      retry.textContent = " Abrir historial";
      status.append(retry);
    } finally {
      loading = false;
      root.removeAttribute("aria-busy");
    }
  }
  root.addEventListener("click", event => {
    const link = event.target.closest("a");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    if (link !== initial && (!current || !current.contains(link))) return;
    if (!historyURL(link.href)) return;
    event.preventDefault();
    load(link.href);
  });
  root.addEventListener("submit", event => {
    const form = event.target;
    if (!current?.contains(form) || !form.matches(".trace-filterbar") || form.method.toLowerCase() !== "get") return;
    const url = new URL(form.action, window.location.href);
    url.search = new URLSearchParams(new FormData(form)).toString();
    if (!historyURL(url.href)) return;
    event.preventDefault();
    load(url.href);
  });
})();
