(() => {
  "use strict";
  const form = document.getElementById("labor-form");
  const result = document.getElementById("labor-result");
  let formChanged = false;
  const salaryContext = document.querySelector("[data-salary-context]");
  if (form) {
    const markChanged = event => { if (!salaryContext || event.isTrusted) formChanged = true; };
    form.addEventListener("input", markChanged);
    form.addEventListener("change", markChanged);
  }
  const copyScenario = document.querySelector("[data-copy-scenario]");
  if (copyScenario && form) {
    copyScenario.hidden = false;
    copyScenario.addEventListener("click", () => {
      for (const source of form.elements) {
        if (!source.name?.startsWith("a_")) continue;
        const target = form.elements.namedItem("b_" + source.name.slice(2));
        if (!target) continue;
        if (source.type === "checkbox") target.checked = source.checked;
        else target.value = source.value;
      }
      form.dispatchEvent(new CustomEvent("input", {bubbles: true, detail: {copiedScenario: "b_"}}));
      const status = document.querySelector("[data-copy-status]");
      if (status) status.textContent = "Datos de A copiados en B. Cambiá los supuestos y volvé a comparar.";
    });
  }
  if (form && result) {
    const markDirty = () => {
      document.body.classList.add("dl-form-dirty");
      document.querySelectorAll("[data-result-action]").forEach(button => button.disabled = true);
      const notice = document.querySelector(".dl-stale");
      if (notice) notice.hidden = false;
    };
    form.addEventListener("input", markDirty);
    form.addEventListener("change", markDirty);
  }
  document.querySelectorAll("[data-print]").forEach(button => {
    button.addEventListener("click", () => {
      if (!document.body.classList.contains("dl-form-dirty")) window.print();
    });
  });
  if (form) form.addEventListener("invalid", event => {
    for (let parent = event.target.parentElement; parent; parent = parent.parentElement) {
      if (parent.tagName === "DETAILS") parent.open = true;
    }
  }, true);
  const company = document.getElementById("ctx-company");
  const employee = document.getElementById("ctx-employee");
  // An explicit button remains available without JavaScript. Avoid reloading
  // a form with unsaved edits automatically.
  if (salaryContext && company && employee && form) {
    const layout = form.closest(".dl-calculator-layout") || form;
    const help = document.getElementById("context-help");
    const loadButton = salaryContext.querySelector('button');
    const originalCompany = form.elements.namedItem("company_id").value;
    const originalEmployee = form.elements.namedItem("employee_id").value;
    const normalize = value => String(value || "").replace(/^(0|None)$/, "");
    const pending = new Set();
    let navigating = false;
    const mismatch = () => normalize(company.value) !== normalize(originalCompany) ||
      normalize(employee.value) !== normalize(originalEmployee);
    function updateContext() {
      layout.inert = navigating || pending.size > 0 || mismatch();
      if (layout.inert) layout.setAttribute("aria-busy", String(navigating || pending.size > 0));
      else layout.removeAttribute("aria-busy");
      loadButton.disabled = navigating || pending.size > 0;
      help.textContent = navigating || pending.size ? "Cargando selección…"
        : mismatch() ? (employee.value ? "Pulsá Cargar selección para continuar." : "Seleccioná el funcionario para cargar sus datos.")
        : !company.value ? "Elegí una empresa y un funcionario para traer los datos del legajo."
        : !employee.value ? "Elegí un funcionario para traer sus datos."
        : "";
    }
    salaryContext.addEventListener("digit:selection-pending", event => {
      if (event.detail?.pending) pending.add(event.target);
      else pending.delete(event.target);
      updateContext();
    });
    salaryContext.addEventListener("submit", event => {
      if (navigating || pending.size) { event.preventDefault(); return; }
      if (!mismatch()) { event.preventDefault(); updateContext(); return; }
      if (formChanged && !window.confirm("Cambiar de funcionario descartará los datos sin guardar. ¿Continuar?")) {
        event.preventDefault(); updateContext(); return;
      }
      navigating = true;
      updateContext();
    });
    company.addEventListener("change", () => {
      pending.delete(employee);
      updateContext();
      // No intermediate page load: the searchable picker already scopes its
      // employee query to the new company.
    });
    employee.addEventListener("change", event => {
      pending.delete(employee);
      updateContext();
      if (event.detail?.source === "company-context" || !employee.value || !mismatch() || formChanged || pending.size) return;
      salaryContext.requestSubmit();
    });
    form.addEventListener("submit", event => {
      if (navigating || pending.size || mismatch()) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    window.addEventListener("pageshow", event => {
      if (event.persisted) { navigating = false; pending.clear(); updateContext(); }
    });
    updateContext();
  } else if (company && employee) {
    company.addEventListener("change", () => {
      employee.value = "";
      employee.querySelectorAll("option:not(:first-child)").forEach(option => option.remove());
      if (!formChanged) company.form.requestSubmit();
    });
    employee.addEventListener("change", event => {
      if (!formChanged && event.detail?.source !== "company-context") employee.form.requestSubmit();
    });
  }
  const error = document.getElementById("labor-error");
  if (error) {
    document.querySelectorAll(".dl-invalid").forEach(field => {
      for (let parent = field.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
    });
    error.focus();
  } else if (form && result) {
    // On a phone the result is below the whole form. Bring it into view.
    result.focus({preventScroll: true});
    if (!form.closest(".dl-quick") && window.matchMedia("(max-width: 860px)").matches) result.scrollIntoView({block: "start"});
  }
})();

document.querySelectorAll("[data-payroll-edit]").forEach(form => {
  const card = form.closest("[data-payroll-person]");
  form.addEventListener("input", () => {
    const notice = card.querySelector("[data-payroll-dirty]");
    if (notice) notice.hidden = false;
    card.querySelector("[data-payroll-download]")?.setAttribute("aria-disabled","true");
    document.querySelector("[data-payroll-bulk-download]")?.setAttribute("aria-disabled","true");
    const bulkNotice = document.querySelector("[data-payroll-bulk-dirty]");
    if (bulkNotice) bulkNotice.hidden = false;
  });
});
document.querySelectorAll("[data-payroll-download], [data-payroll-bulk-download]").forEach(link => {
  link.addEventListener("click", event => {
    if (event.currentTarget.getAttribute("aria-disabled") === "true") event.preventDefault();
  });
});
