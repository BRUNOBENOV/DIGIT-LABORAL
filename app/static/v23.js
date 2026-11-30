(() => {
  const closeNavMenus = except => {
    document.querySelectorAll('details.nav-more[open]').forEach(menu => {
      if (menu !== except) menu.removeAttribute('open');
    });
  };

  document.addEventListener('click', event => {
    const menu = event.target.closest('details.nav-more');
    if (!menu) closeNavMenus();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') closeNavMenus();
  });

  const zone = document.querySelector('[data-logo-dropzone]');
  const input = zone?.querySelector('input[type="file"][name="logo"]');
  const preview = document.getElementById('companyLogoPreview');
  const placeholder = document.getElementById('companyLogoPlaceholder');
  const filename = document.getElementById('companyLogoFileName');
  const error = document.getElementById('companyLogoClientError');
  const form = zone?.closest('form');
  const submit = form?.querySelector('button[type="submit"]');
  const allowedExtensions = ['png', 'jpg', 'jpeg', 'webp'];
  const maxBytes = 8 * 1024 * 1024;

  const showError = message => {
    if (error) {
      error.textContent = message || '';
      error.hidden = !message;
    }
  };

  const acceptableFile = file => {
    if (!file) return false;
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    const extensionOk = allowedExtensions.includes(ext);
    const typeOk = !file.type || ['image/png', 'image/jpeg', 'image/webp'].includes(file.type);
    if (!extensionOk || !typeOk) {
      showError('Usá una imagen PNG, JPG/JPEG o WEBP.');
      return false;
    }
    if (file.size > maxBytes) {
      showError('El logo supera 8 MB. Elegí una imagen más liviana.');
      return false;
    }
    if (file.size === 0) {
      showError('El archivo seleccionado está vacío.');
      return false;
    }
    showError('');
    return true;
  };

  const loadPreview = file => {
    if (!acceptableFile(file)) {
      if (input) input.value = '';
      return;
    }
    if (filename) filename.textContent = `${file.name} · ${(file.size / 1024 / 1024).toFixed(file.size > 1024 * 1024 ? 1 : 2)} MB`;
    const reader = new FileReader();
    reader.onload = () => {
      if (preview) {
        preview.src = reader.result;
        preview.classList.remove('hidden');
      }
      placeholder?.classList.add('hidden');
      zone?.classList.add('has-file');
    };
    reader.onerror = () => {
      showError('El navegador no pudo leer ese archivo. Probá con otra imagen PNG, JPG o WEBP.');
      if (input) input.value = '';
      zone?.classList.remove('has-file');
    };
    reader.readAsDataURL(file);
  };

  if (zone && input) {
    zone.addEventListener('click', event => {
      if (event.target === input || event.target.closest('button,a')) return;
      input.click();
    });
    zone.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        input.click();
      }
    });
    input.addEventListener('change', () => loadPreview(input.files?.[0]));

    ['dragenter', 'dragover'].forEach(type => zone.addEventListener(type, event => {
      event.preventDefault();
      zone.classList.add('dragging');
    }));
    ['dragleave', 'drop'].forEach(type => zone.addEventListener(type, event => {
      event.preventDefault();
      zone.classList.remove('dragging');
    }));
    zone.addEventListener('drop', event => {
      const file = event.dataTransfer?.files?.[0];
      if (!file || !acceptableFile(file)) return;
      const transfer = new DataTransfer();
      transfer.items.add(file);
      input.files = transfer.files;
      loadPreview(file);
    });

    form?.addEventListener('submit', event => {
      const file = input.files?.[0];
      if (!file || !acceptableFile(file)) {
        event.preventDefault();
        if (!file) showError('Seleccioná el logo antes de guardar.');
        return;
      }
      if (submit) {
        submit.disabled = true;
        submit.dataset.originalText = submit.textContent;
        submit.textContent = 'Subiendo logo…';
      }
    });
  }


  // Company-specific logo presentation controls with immediate visual preview.
  const logoSettingsForm = document.querySelector('[data-logo-settings-form]');
  if (logoSettingsForm) {
    const fitField = logoSettingsForm.querySelector('[data-logo-fit]');
    const scaleField = logoSettingsForm.querySelector('[data-logo-scale]');
    const alignmentField = logoSettingsForm.querySelector('[data-logo-alignment]');
    const backgroundField = logoSettingsForm.querySelector('[data-logo-background]');
    const scaleOutput = document.getElementById('logoScaleValue');
    const displays = [...logoSettingsForm.querySelectorAll('[data-logo-display]')];
    let previewTimer;
    const fitValues = ['contain', 'cover'];
    const alignmentValues = ['left', 'center', 'right'];
    const backgroundValues = ['white', 'transparent', 'soft', 'navy'];
    const updateLogoPreviews = () => {
      const fit = fitValues.includes(fitField?.value) ? fitField.value : 'contain';
      const scale = Math.max(60, Math.min(140, Number(scaleField?.value) || 100));
      const alignment = alignmentValues.includes(alignmentField?.value) ? alignmentField.value : 'center';
      const background = backgroundValues.includes(backgroundField?.value) ? backgroundField.value : 'white';
      const origin = alignment === 'left' ? 'left center' : alignment === 'right' ? 'right center' : 'center center';
      displays.forEach(display => {
        display.classList.remove(
          ...fitValues.map(value => 'logo-fit-' + value),
          ...alignmentValues.map(value => 'logo-align-' + value),
          ...backgroundValues.map(value => 'logo-bg-' + value)
        );
        display.classList.add('logo-fit-' + fit, 'logo-align-' + alignment, 'logo-bg-' + background);
        display.style.setProperty('--logo-scale', String(scale / 100));
        display.style.setProperty('--logo-transform-origin', origin);
      });
      clearTimeout(previewTimer);
      previewTimer = setTimeout(() => {
        displays.forEach(display => {
          const img = display.querySelector('img');
          if (!img || !display.hasAttribute('data-rendered-logo')) return;
          const url = new URL(img.src, window.location.href);
          url.searchParams.set('render', '1');
          url.searchParams.set('variant', 'letterhead');
          url.searchParams.set('fit', fit);
          url.searchParams.set('scale', String(scale));
          url.searchParams.set('alignment', alignment);
          url.searchParams.set('background', background);
          if (img.src !== url.href) img.src = url.href;
        });
      }, 180);
      if (scaleOutput) scaleOutput.value = scale + '%';
      if (scaleOutput) scaleOutput.textContent = scale + '%';
    };
    [fitField, scaleField, alignmentField, backgroundField].forEach(field => {
      field?.addEventListener('input', updateLogoPreviews);
      field?.addEventListener('change', updateLogoPreviews);
    });
    logoSettingsForm.querySelector('[data-logo-reset]')?.addEventListener('click', () => {
      if (fitField) fitField.value = 'contain';
      if (scaleField) scaleField.value = '100';
      if (alignmentField) alignmentField.value = 'center';
      if (backgroundField) backgroundField.value = 'white';
      updateLogoPreviews();
    });
    updateLogoPreviews();
  }

  const params = new URLSearchParams(window.location.search);
  if (params.get('logo_error')) showError(params.get('logo_error'));
  if (params.get('open') === 'brandingModal' || params.get('logo_error')) {
    const modal = document.getElementById('brandingModal');
    modal?.classList.add('show');
    modal?.setAttribute('aria-hidden', 'false');
    document.body.classList.add('modal-open');
  }
})();
