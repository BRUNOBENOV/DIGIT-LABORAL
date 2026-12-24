/* Vacaciones · balance visual y validación de formulario sin alterar cálculos guardados */
(() => {
  "use strict";
  const init = () => {
    const form = document.getElementById("vacationFormV24");
    if (!form || form.dataset.vacationsUxReady === "true") return;
    form.dataset.vacationsUxReady = "true";
    const entitled = form.elements.namedItem("entitled_days");
    const used = form.elements.namedItem("used_days");
    const start = form.elements.namedItem("start_date");
    const end = form.elements.namedItem("end_date");
    const status = form.elements.namedItem("status");
    const balance = form.querySelector("[data-vac-balance-preview]");
    const note = form.querySelector("[data-vac-balance-note]");
    const panel = form.querySelector(".vac-modal-balance");
    const update = () => {
      if (!entitled || !used || !balance || !note) return;
      const hasEntitled = entitled.value.trim() !== "";
      const hasUsed = used.value.trim() !== "";
      const rights = Number(entitled.value);
      const taken = Number(used.value);
      const valid = hasEntitled && hasUsed &&
        Number.isInteger(rights) && Number.isInteger(taken) &&
        rights >= 0 && taken >= 0 && rights <= 365 && taken <= 365;
      const remainder = rights - taken;
      const negative = valid && remainder < 0;
      const isCompleted = status?.value === "Completada";
      const requiresDates = ["Aprobada", "Completada"].includes(status?.value);
      const datesMissing = requiresDates && (!start?.value || !end?.value);
      const datesIncomplete = Boolean(start?.value) !== Boolean(end?.value);
      const invalidUsage = isCompleted ? valid && taken === 0 : valid && taken > 0;
      balance.textContent = valid ? String(remainder) + (remainder === 1 ? " día" : " días") : "—";
      panel?.classList.toggle("is-negative", negative || invalidUsage);
      note.textContent = !hasEntitled
        ? "Completá los días concedidos para visualizar el saldo."
        : negative
          ? "Los días utilizados superan los concedidos. Revisá el movimiento."
          : invalidUsage
            ? (isCompleted ? "Para completar el movimiento indicá los días efectivamente usados."
                : "Los días utilizados solo se registran cuando el estado es Completada.")
            : "Saldo de este registro; no incluye otros períodos ni antecedentes DOS.";
      used.setCustomValidity(
        negative ? "Los días usados no pueden superar los días concedidos." :
        invalidUsage ? (isCompleted ? "Completá los días utilizados." : "Solo un movimiento completado puede tener días utilizados.") : ""
      );
      if (end) end.setCustomValidity(
        datesIncomplete ? "Completá ambas fechas o dejá ambas sin ingresar." :
        datesMissing ? "El estado seleccionado requiere ambas fechas." :
        start?.value && end.value && end.value < start.value
          ? "La fecha de fin debe ser igual o posterior a la fecha de inicio."
          : ""
      );
    };
    ["input","change"].forEach(eventName => {
      [entitled, used, start, end, status].forEach(field => field?.addEventListener(eventName, update));
    });
    // La sugerencia legal de v24.js escribe el valor de días en el mismo select.
    [form.elements.namedItem("employee_id"), form.elements.namedItem("period_year")]
      .forEach(field => field?.addEventListener("change", update));
    form.addEventListener("submit", event => {
      update();
      if (!form.checkValidity()) {
        event.preventDefault();
        form.reportValidity();
      }
    });
    const field = name => form.elements.namedItem(name);
    const planning = form.querySelector("[data-vac-planning]");
    const reference = document.getElementById("vacationLegalReference");
    let sequence = 0, timer, calculated = null, previousAutoAmount = null;
    let entitlementLoading = false, lastIdentity = "", usageLoading = false;
    const usageFlag = field("used_days_auto"), usageNote = form.querySelector("[data-vac-used-note]");
    let manualUsage = false;
    function resetUsage() {
      manualUsage = false;
      if (usageFlag) usageFlag.value = "on";
      used.value = "0";
      used.readOnly = status.value !== "Completada";
      if (usageNote) usageNote.textContent = used.readOnly ? "Se registrará al completar el goce." : "Calculando según las fechas de goce…";
    }
    used?.addEventListener("input", () => {
      if (status.value !== "Completada") return;
      manualUsage = true;
      if (usageFlag) usageFlag.value = "";
      if (usageNote) usageNote.textContent = "Cantidad ajustada manualmente.";
    });
    form.addEventListener("submit", event => {
      if (entitlementLoading || (usageLoading && !manualUsage)) {
        event.preventDefault();
        planning.textContent = "Esperá a que termine el cálculo automático.";
      }
    });
    const calculatedField = form.querySelector("[data-vac-calculated-amount]");
    const calculatedNote = form.querySelector("[data-vac-calculated-note]");
    function showCalculation(result) {
      if (calculatedField) calculatedField.value = result?.amount == null ? "" : String(result.amount);
      if (calculatedNote) calculatedNote.textContent = result?.amount == null ? "Importe de la liquidación, aunque todavía no se haya pagado." : result.factor === 2 ? "Incluye remuneración doble por otorgamiento tardío; revisá las excepciones documentadas." : "Remuneración ordinaria calculada; no acredita pago.";
    }
    const showPaid = () => {
      const paid = field("paid_amount"), date = field("payment_date");
      if (paid && date?.value && calculated !== null &&
          (!paid.value || paid.value === previousAutoAmount)) {
        paid.value = String(calculated);
        previousAutoAmount = paid.value;
      }
    };
    async function refreshPlanning(mode) {
      if (!planning || !field("employee_id")?.value || !field("period_year")?.value) {
        entitlementLoading = false;
        usageLoading = false;
        return;
      }
      const version = ++sequence;
      const params = new URLSearchParams({employee_id:field("employee_id").value,
        period_year:field("period_year").value,category:field("wage_category")?.value || "general_day",
        minimum_manual:field("minimum_manual")?.value || "0",daily_rate:field("daily_rate")?.value || "0"});
      if (start.value) params.set("start_date",start.value);
      if (end.value && !["auto-end","employee"].includes(mode)) params.set("end_date",end.value);
      if (Number(entitled.value)>0 && mode !== "employee") params.set("quantity",entitled.value);
      try {
        const response = await fetch("/api/vacations/proposal?"+params,{credentials:"same-origin"});
        const result = await response.json();
        if (version !== sequence) return;
        if (!response.ok) throw Error(result.detail || "No se pudo obtener la propuesta.");
        if (mode === "employee") {
          entitled.value = result.entitlement_pending ? "" : String(result.available);
          entitlementLoading = false;
        }
        if (reference) {
          const formatDate = value => value ? value.split("-").reverse().join("/") : "—";
          reference.textContent = result.entitlement_pending
            ? "Antigüedad pendiente de conciliación. No se presume un derecho anual."
            : "Ingreso: " + formatDate(result.admission) +
              (result.acquired ? " · Aniversario: " + formatDate(result.acquired) + " · " + result.acquired_years + " años" : " · Sin aniversario adquirido en este período") +
              " · Derecho anual: " + result.legal_days + " días hábiles · Saldo de referencia: " + result.available + " días.";
          reference.classList.toggle("warning", result.entitlement_pending || !result.legal_days || !!result.historical_count);
        }
        if (start.value && result.end && (!end.value || mode === "auto-end" || mode === "employee")) end.value=result.end;
        updateDocumentDates(result, false);
        if (mode === "manual-end" && result.days !== null && result.days > 0) entitled.value=String(result.days);
        usageLoading = false;
        used.readOnly = status.value !== "Completada";
        if (used.readOnly) {
          used.value = "0";
          if (usageNote) usageNote.textContent = result.days > 0 && status.value === "Aprobada"
            ? result.days + " días programados; se computarán al completar el goce."
            : "Se registrará al completar el goce.";
        } else if (!manualUsage) {
          used.value = result.completed_days == null ? "0" : String(result.completed_days);
          if (usageNote) usageNote.textContent = result.completed_days == null
            ? "Indicá un intervalo finalizado."
            : "Calculado según el calendario; editable si hubo interrupciones o régimen especial.";
        }
        calculated=result.amount;
        showCalculation(result);
        showPaid();
        const gs=n=>Number(n).toLocaleString("es-PY");
        planning.textContent="Derecho: "+result.legal_days+" días · Saldo de referencia: "+result.available+
          (result.days===null?"":" · Goce: "+result.days+" días hábiles")+
          (result.amount===null?"":" · Remuneración bruta prevista: Gs. "+gs(result.amount)+(result.factor===2?" (doble)":""))+
          (result.warnings.length?" · "+result.warnings.join(" "):"");
        update();
      } catch (error) {
        if (version===sequence) { calculated=null; showCalculation(null); entitlementLoading=false; usageLoading=false; planning.textContent=error.message; if (usageNote && !manualUsage && status.value === "Completada") usageNote.textContent="No se pudo calcular; revisá las fechas o ajustá la cantidad."; }
      }
    }
    function updateDocumentDates(result, reset) {
      ["return_date", "planned_payment_date"].forEach(name => {
        const input = field(name);
        if (!input) return;
        if (reset || !input.value || input.value === input.dataset.suggestion) {
          input.value = result?.[name] || "";
          input.dataset.suggestion = input.value;
        }
      });
    }
    function schedule(mode) {
      updateDocumentDates(null, mode === "employee");
      sequence++; clearTimeout(timer);
      calculated = null;
      showCalculation(null);
      const paid = field("paid_amount");
      if (paid && previousAutoAmount !== null && paid.value === previousAutoAmount) paid.value = "";
      previousAutoAmount = null;
      const identity = [field("employee_id")?.value,field("period_year")?.value].join(":");
      if (identity !== lastIdentity || entitlementLoading) mode = "employee";
      if (mode === "employee") {
        lastIdentity = identity;
        entitled.value = "";
        calculated = null;
        if (field("paid_amount")?.value === previousAutoAmount) field("paid_amount").value = "";
        previousAutoAmount = null;
        entitlementLoading = Boolean(field("employee_id")?.value && field("period_year")?.value);
        if (reference) reference.textContent = entitlementLoading ? "Calculando derecho anual por aniversario…" : "Seleccioná funcionario y período.";
        if (planning) planning.textContent = entitlementLoading ? "Consultando legajo y movimientos…" : "Seleccioná el funcionario para calcular su derecho anual.";
        update();
      }
      usageLoading = status.value === "Completada" && Boolean(field("employee_id")?.value && field("period_year")?.value && start.value);
      timer=setTimeout(()=>refreshPlanning(mode),120);
    }
    field("employee_id")?.addEventListener("change",()=>{resetUsage();schedule("employee");});
    ["input","change"].forEach(event=>field("period_year")?.addEventListener(event,()=>{resetUsage();schedule("employee");}));
    [start,entitled].forEach(input=>input?.addEventListener("change",()=>{resetUsage();schedule("auto-end");}));
    end?.addEventListener("change",()=>{resetUsage();schedule("manual-end");});
    status?.addEventListener("change",()=>{resetUsage();schedule("review");update();});
    [field("wage_category"),field("minimum_manual"),field("daily_rate")].forEach(input=>input?.addEventListener("change",()=>schedule("review")));
    field("payment_date")?.addEventListener("change",()=>{
      const paid = field("paid_amount");
      if (!field("payment_date").value && paid && paid.value === previousAutoAmount) { paid.value = ""; previousAutoAmount = null; }
      showPaid();
    });
    resetUsage();
    if (field("employee_id")?.value) schedule("employee");
    update();
  };
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", init, {once:true});
  else init();
  window.addEventListener("pageshow", init);
})();
