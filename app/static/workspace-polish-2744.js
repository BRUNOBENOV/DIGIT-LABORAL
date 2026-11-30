/* Shared navigation and optional density. Never stores or searches personnel data. */
(() => {
  "use strict";
  const normalize = value => String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g,"").toLocaleLowerCase("es").trim();
  const filterModules = (items, query) => {
    const terms = normalize(query).split(/\s+/).filter(Boolean);
    return items.filter(item => terms.every(term => normalize(item.label + " " + item.group).includes(term)));
  };
  if (typeof module !== "undefined" && module.exports) module.exports = {normalize, filterModules};
  if (typeof document === "undefined") return;
  const init = () => {
    const dialog = document.getElementById("workspaceQuickDialog");
    const sidebar = document.getElementById("modernMobileNav");
    const trigger = document.querySelector("[data-workspace-quick]");
    if (!dialog || !sidebar || !trigger || typeof dialog.showModal !== "function" || dialog.dataset.ready) return;
    dialog.dataset.ready = "true";
    const input = dialog.querySelector("[data-workspace-query]");
    const results = dialog.querySelector("#workspaceQuickResults");
    const count = dialog.querySelector("[data-workspace-count]");
    const density = dialog.querySelector("[data-workspace-density]");
    const items = [...sidebar.querySelectorAll("a.workspace-nav-link,a.workspace-home-link")]
      .filter(link => !link.hasAttribute("data-download-action") && link.origin === location.origin)
      .map(link => {
        const copy = link.cloneNode(true);
        copy.querySelectorAll(".notification-count,.workspace-home-symbol").forEach(el=>el.remove());
        return {href:link.href,label:copy.textContent.trim(),group:link.closest("details")?.querySelector(".workspace-group-name")?.textContent.trim() || "Inicio", active:link.classList.contains("active")};
      });
    sidebar.querySelectorAll("a.active").forEach(link => link.setAttribute("aria-current","page"));
    let opener = null;
    const render = () => {
      const found = filterModules(items,input.value);
      results.replaceChildren();
      for (const item of found) {
        const link = document.createElement("a");
        link.href = item.href;
        const title = document.createElement("strong");
        title.textContent = item.label;
        const group = document.createElement("small");
        group.textContent = item.group;
        link.append(title, group);
        if (item.active) link.setAttribute("aria-current","page");
        results.append(link);
      }
      count.textContent = found.length ? found.length + (found.length===1?" módulo":" módulos") : "No hay módulos que coincidan.";
    };
    const open = () => {
      if (dialog.open || document.querySelector(".modal.open,.modal.is-open,.modal[aria-hidden=false]")) return;
      opener = document.activeElement;
      input.value = "";
      render();
      dialog.showModal();
      input.focus();
    };
    trigger.hidden = false;
    trigger.addEventListener("click",open);
    dialog.querySelector("[data-workspace-close]").addEventListener("click",()=>dialog.close());
    dialog.addEventListener("close",()=>{ if (opener instanceof HTMLElement && opener.isConnected) opener.focus(); });
    input.addEventListener("input",render);
    input.addEventListener("keydown",event=>{
      if(event.key==="ArrowDown"){event.preventDefault();results.querySelector("a")?.focus();}
      if(event.key==="Enter" && results.children.length===1){event.preventDefault();results.querySelector("a")?.click();}
    });
    results.addEventListener("keydown",event=>{
      if(!["ArrowUp","ArrowDown"].includes(event.key))return;
      const link=event.target.closest("a");
      if(!link)return;
      event.preventDefault();
      const next=event.key==="ArrowDown"?link.nextElementSibling:link.previousElementSibling;
      (next || input).focus();
    });
    document.addEventListener("keydown",event=>{
      if(event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && event.key.toLowerCase()==="k" && !event.repeat){
        event.preventDefault();open();
      }
    });
    const applyDensity = value => { document.body.classList.toggle("workspace-compact",value);density.setAttribute("aria-pressed",String(value)); };
    try {applyDensity(localStorage.getItem("digit-workspace-density")==="compact");} catch (_) {applyDensity(false);}
    density.addEventListener("click",()=>{const value=density.getAttribute("aria-pressed")!=="true";applyDensity(value);try{localStorage.setItem("digit-workspace-density",value?"compact":"comfortable");}catch(_){}});
  };
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init,{once:true});else init();
})();
