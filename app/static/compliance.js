(() => {
  const filters = document.getElementById("compliance-event-filters");
  const category = filters?.elements.category;
  if (category) {
    filters.elements.authority.addEventListener("change", () => {
      category.disabled = filters.elements.authority.value !== category.dataset.categorySystem;
      if (category.disabled) category.value = "";
    });
  }

  const form = document.querySelector("form[data-communication]");
  if (!form) return;
  const system = form.querySelector("[data-authority-select]");
  const type = form.querySelector("[data-event-type-select]");
  const worker = form.querySelector("[name=employee_id]");
  const start = form.elements.event_date, due = form.elements.due_date;
  const display = form.querySelector("[data-estimate]");
  const specific = form.querySelector("[data-specific]");
  const companyTypes = JSON.parse(form.dataset.establishments);
  const fields = new Map(), drafts = new Map();
  const toggle = form.closest("details");
  const shortcuts = document.querySelector(".dl-portals");
  const sanctions = shortcuts.querySelector(".dl-choices");
  let previous, request, timer;

  function preview() {
    clearTimeout(timer);
    request?.abort();
    due.min = start.value;
    if (toggle && !toggle.open) return;
    if (due.value) {
      display.textContent = due.value < start.value ? "Revisá la fecha límite." : "Se usará la fecha manual.";
      return;
    }
    if (!start.value) { display.textContent = "Indicá la fecha del evento."; return; }
    const params = new URLSearchParams();
    for (const key of ["company_id", "authority", "event_type", "event_date", "employee_id", "cf_zona", "cf_planilla"]) {
      const input = form.elements.namedItem(key);
      if (input && input.value && !input.disabled) params.set(key.replace(/^cf_/, ""), input.value);
    }
    display.textContent = "Calculando fecha…";
    timer = setTimeout(async () => {
      const controller = new AbortController();
      request = controller;
      try {
        const response = await fetch("/app/compliance/deadline?" + params, {
          signal: controller.signal, cache:"no-store", headers: {Accept: "application/json"}
        });
        if (!response.ok) throw new Error();
        const result = await response.json();
        if (controller.signal.aborted) return;
        display.textContent = (result.date ? "Estimada · " + result.date : "Revisar fecha") + " · " + result.rule;
      } catch (e) {
        if (!controller.signal.aborted) display.textContent = "Revisá la fecha al guardar el borrador.";
      }
    }, 180);
  }
  function update() {
    const kind = type.value;
    const key = system.value + "/" + kind;
    if (previous === key) return;
    const template = Array.from(form.querySelectorAll("template[data-kind]")).find(t =>
      t.dataset.system === system.value && t.dataset.kind === kind);
    if (!template) return;
    if (previous) {
      fields.set(previous, Array.from(specific.childNodes));
      drafts.set(previous, {
        detail: form.elements.detail.value, notes: form.elements.notes.value,
        due: due.value, date: start.value, employee: worker.selectedOptions[0],
      });
      const draft = drafts.get(key);
      form.elements.detail.value = draft?.detail ?? "";
      form.elements.notes.value = draft?.notes ?? "";
      due.value = draft?.due ?? "";
      start.value = draft?.date ?? start.defaultValue;
      // A remote search removes the previous option from the native select.
      const employee = draft?.employee;
      if (employee?.value && !Array.from(worker.options).some(option => option.value === employee.value)) {
        worker.append(employee);
      }
      if (window.DigitEntitySelect) window.DigitEntitySelect.setValue(worker, employee?.value ?? "");
      else worker.value = employee?.value ?? "";
    }
    specific.replaceChildren(...(fields.get(key) || [template.content.cloneNode(true)]));
    specific.hidden = !specific.childElementCount;
    previous = key;
    toggle.querySelector("[data-draft-title]").textContent = system.value + " · " + kind;
    shortcuts.querySelector(".is-current")?.classList.remove("is-current");
    const active = Array.from(shortcuts.querySelectorAll("[data-prepare]")).find(link =>
      link.dataset.portal === system.value && link.dataset.prepare === kind);
    active?.closest(".dl-shortcut").classList.add("is-current");
    const establishment = companyTypes.includes(kind);
    form.querySelector("[data-employee]").hidden = establishment;
    worker.disabled = establishment;
    worker.required = !establishment;
    window.DigitEntitySelect?.refresh(worker);
    form.elements.detail.required = kind === "Accidente laboral";
    form.querySelector("[data-description]").textContent = form.elements.detail.required ?
      "Descripción del accidente" : "Datos complementarios";
    form.querySelector("[data-event-label]").textContent = establishment ? "Fecha de habilitación" :
      ({"Abandono":"Fecha de salida", "Liquidación final de haberes":"Fecha de liquidación",
        "Accidente laboral":"Fecha del accidente","Vacaciones":"Fecha de inicio",
        "Enfermedad profesional":"Fecha del diagnóstico","Permiso":"Fecha de inicio"})[kind] || "Fecha del evento";
    preview();
  }
  system.addEventListener("change", update);
  type.addEventListener("change", update);
  shortcuts.addEventListener("click", event => {
    const link = event.target.closest("a[data-prepare]");
    if (!link || event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    // Let the system selector rebuild the available types before picking one.
    if (system.value !== link.dataset.portal) {
      system.value = link.dataset.portal;
      system.dispatchEvent(new Event("change", {bubbles:true}));
    }
    if (!Array.from(type.options).some(option => option.value === link.dataset.prepare)) return;
    event.preventDefault();
    type.value = link.dataset.prepare;
    type.dispatchEvent(new Event("change", {bubbles:true}));
    sanctions.open = false;
    toggle.open = true;
    toggle.querySelector("summary").focus({preventScroll:true});
    toggle.scrollIntoView({block:"start"});
  });
  document.addEventListener("click", event => {
    if (sanctions.open && !sanctions.contains(event.target)) sanctions.open = false;
  });
  sanctions.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      sanctions.open = false;
      sanctions.querySelector("summary").focus();
    }
  });
  form.addEventListener("change", e => {
    if (["event_date","employee_id","cf_zona","cf_planilla","due_date"].includes(e.target.name)) preview();
  });
  form.closest("details")?.addEventListener("toggle", e => { if (e.target.open) preview(); });
  update();
})();
