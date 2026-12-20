(() => {
  const authority = document.querySelector('[data-authority-select]');
  const eventType = document.querySelector('[data-event-type-select]');
  if (authority && eventType) {
    const rebuild = () => {
      const source = authority.value === 'REI' ? eventType.dataset.reiTypes : eventType.dataset.reopTypes;
      let values = [];
      try { values = JSON.parse(source || '[]'); } catch (_) {}
      const previous = eventType.value;
      eventType.innerHTML = '';
      values.forEach(value => {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = value;
        eventType.appendChild(option);
      });
      if (values.includes(previous)) eventType.value = previous;
    };
    authority.addEventListener('change', rebuild);
    rebuild();
  }

  document.querySelectorAll('form[data-section-navigation]').forEach(form => {
    const sections = Array.from(form.querySelectorAll(form.dataset.sectionNavigation));
    if (sections.length < 2) return;
    const nav = document.createElement('nav');
    nav.className = 'form-section-nav';
    nav.setAttribute('aria-label', 'Secciones del formulario');
    sections.forEach(section => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = section.textContent.trim();
      button.addEventListener('click', () => {
        section.scrollIntoView({block:'start', behavior:'auto'});
      });
      nav.appendChild(button);
    });
    form.insertBefore(nav, sections[0]);
  });

  // Only native navigation owns this loading state. AJAX and validation
  // handlers own their own buttons, including their error recovery.
  const pending = new Map();
  document.addEventListener('submit', event => {
    const form = event.target;
    const button = event.submitter;
    if (!button || button.tagName !== 'BUTTON' || button.disabled ||
        button.hasAttribute('data-keep-enabled') ||
        form.hasAttribute('data-download-form') ||
        (button.getAttribute('formmethod') || form.method) === 'dialog' ||
        !['', '_self'].includes(button.getAttribute('formtarget') || form.target || '')) return;
    // Wait until all listeners (including deferred scripts) have run and
    // native submission has captured the named submitter's value.
    window.setTimeout(() => {
      if (event.defaultPrevented || button.disabled || !button.isConnected || pending.has(button)) return;
      pending.set(button, Array.from(button.childNodes));
      button.disabled = true;
      button.textContent = 'Procesando…';
    }, 0);
  });
  window.addEventListener('pageshow', () => {
    for (const [button, children] of pending) {
      button.replaceChildren(...children);
      button.disabled = false;
    }
    pending.clear();
  });
})();
