/* Guard exports against unapplied filters. Never rebuild export URLs from edited form data. */
(() => {
  "use strict";
  const keys=["q","company_id","employee_id","status","year","period","sort"];
  const signature=(values,direction="asc")=>JSON.stringify(keys.map(key=>{
    let value=String(values[key]??"").trim();
    if(key==="sort"&&value&&direction==="desc"&&!value.startsWith("-"))value="-"+value;
    return value;
  }));
  if(typeof module!=="undefined"&&module.exports)module.exports={signature};
  if(typeof document==="undefined")return;
  const init=()=>{
    const form=document.getElementById("reportFilters"),notice=document.querySelector("[data-report-dirty]");
    if(!form||!notice||form.dataset.reportGuardReady)return;
    form.dataset.reportGuardReady="true";
    const links=Array.from(document.querySelectorAll("[data-report-export]")).map(link=>[link,link.getAttribute("href")]);
    const print=document.querySelector("[data-report-print]");
    const baseline=()=>{
      const values={};
      for(const key of keys) {
        const field=form.elements.namedItem(key);
        if(!field)continue;
        // Default attributes remain server-rendered even if entity selectors
        // replace their displayed controls or the browser restores values.
        if(field.tagName==="SELECT") values[key]=Array.from(field.options).find(o=>o.defaultSelected)?.value??field.options[0]?.value??"";
        else values[key]=field.defaultValue??"";
      }
      return signature(values,form.elements.namedItem("sort")?.dataset.sortDirection);
    };
    const original=baseline();
    const current=()=>signature(Object.fromEntries(new FormData(form)),form.elements.namedItem("sort")?.dataset.sortDirection);
    const refresh=()=>{
      const dirty=current()!==original;
      notice.hidden=!dirty;
      for(const [link,href] of links){
        if(dirty){link.removeAttribute("href");link.setAttribute("aria-disabled","true");}
        else {if(href)link.setAttribute("href",href);link.removeAttribute("aria-disabled");}
      }
      if(print)print.disabled=dirty;
    };
    form.addEventListener("input",refresh);
    form.addEventListener("change",refresh);
    form.addEventListener("digit:page-navigation",refresh);
    form.addEventListener("digit:entity-interaction",refresh);
    window.addEventListener("pageshow",refresh);
    refresh();
  };
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init,{once:true});else init();
})();
