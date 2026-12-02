/* Local arithmetic preview; the server remains the authority for validation. */
(() => {
  "use strict";
  const fields = ["gross","ips_employee","total_discounts","net"];
  const parseAmount = raw => {
    if (typeof raw !== "string" || !/^\d+$/.test(raw.trim())) return null;
    const n = Number(raw.trim());
    return Number.isSafeInteger(n) && n >= 0 && n <= 2147483647 ? n : null;
  };
  const summarize = (rows, expected) => {
    const totals = Object.fromEntries(fields.map(f => [f,0]));
    let incomplete = !rows.length, invalidRows = 0;
    for (const row of rows) {
      const values = Object.fromEntries(fields.map(f=>[f,parseAmount(row[f])]));
      if (fields.some(f=>values[f]===null)) { incomplete=true; continue; }
      for (const f of fields) totals[f]+=values[f];
      if (values.ips_employee>values.total_discounts || values.gross-values.total_discounts!==values.net) invalidRows++;
    }
    const differences=Object.fromEntries(fields.map(f=>[f,Number.isSafeInteger(expected[f])?totals[f]-expected[f]:null]));
    const matching=!incomplete && !invalidRows && fields.every(f=>differences[f]===0 && Number.isSafeInteger(totals[f]));
    return {totals,differences,incomplete,invalidRows,matching};
  };
  if (typeof module !== "undefined" && module.exports) module.exports={parseAmount,summarize};
  if (typeof document === "undefined") return;
  const init=()=>{
    document.querySelectorAll("form[data-reconciliation-preview]").forEach(form=>{
      const box=form.querySelector("[data-preview-box]");
      if(!box || form.dataset.previewReady) return;
      form.dataset.previewReady="true";
      const expected=Object.fromEntries(fields.map(f=>[f,parseAmount(form.getAttribute("data-expected-"+f.replaceAll("_","-")))]));
      const status=box.querySelector("[data-preview-status]");
      const format=n=>new Intl.NumberFormat("es-PY",{maximumFractionDigits:0}).format(n);
      const refresh=()=>{
        const rows=Array.from(form.querySelectorAll("fieldset")).map(group=>Object.fromEntries(fields.map(f=>[f,group.querySelector('input[name="'+f+'"]')?.value||""])));
        const result=summarize(rows,expected);
        for(const f of fields){
          const metric=box.querySelector('[data-preview-field="'+f+'"]');
          if(!metric) continue;
          metric.querySelector("b").textContent=result.incomplete?"—":"Gs. "+format(result.totals[f]);
          metric.querySelector("[data-preview-difference]").textContent=result.incomplete?"Completá los tramos":result.differences[f]===null?"Original no disponible":result.differences[f]===0?"Coincide":"Diferencia: Gs. "+format(result.differences[f]);
          metric.dataset.state=result.incomplete?"pending":result.differences[f]===0?"match":"difference";
        }
        const message=result.incomplete?"Completá los cuatro importes de cada vínculo.":result.invalidRows?"Revisá los descuentos y el neto de "+result.invalidRows+" tramo(s).":result.matching?"Los importes coinciden con la nómina original.":"La distribución no coincide con los importes originales.";
        if(status.textContent!==message) status.textContent=message;
        status.dataset.state=result.incomplete?"pending":result.matching?"match":"difference";
      };
      box.hidden=false;
      form.addEventListener("input",refresh);
      form.addEventListener("reset",()=>setTimeout(refresh,0));
      refresh();
    });
  };
  if(document.readyState==="loading") document.addEventListener("DOMContentLoaded",init,{once:true}); else init();
})();
