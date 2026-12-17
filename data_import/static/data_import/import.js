(function () {
  const page = document.getElementById('import-page');
  const form = document.getElementById('import-form');
  if (!page || !form) return;

  const type = document.getElementById('import_type');
  const session = document.getElementById('academic_session_id');
  const sessionField = document.getElementById('subject-session-field');
  const studentOptions = document.getElementById('student-options-field');
  const enrol = document.getElementById('enrol_students');
  const invoice = document.getElementById('generate_invoices');
  const file = document.getElementById('csv_file');
  const fileMeta = document.getElementById('file-meta');
  const help = document.getElementById('import-type-help');
  const preview = document.getElementById('import-preview');
  const status = document.getElementById('import-status');
  const networkError = document.getElementById('import-network-error');
  const hints = {
    classes: 'Classes are linked to existing academic stages. Blank or unknown sections are left unclassified for review.',
    subjects: 'Classes must already be offered in the chosen session. Select the session once here, instead of repeating it in your CSV.',
    students: 'Guardian information is optional. Leave those columns blank if the details are not available yet. Any class names must already exist. Choose whether to enrol students and generate invoices before previewing.',
    staff: 'Import teacher or administrator accounts. Use TEACHER or ADMIN for the role; a blank role defaults to TEACHER.'
  };

  function setStep(step) {
    page.dataset.step = step;
    page.querySelectorAll('[data-import-step]').forEach(function (item) {
      if (item.dataset.importStep === step) item.setAttribute('aria-current', 'step');
      else item.removeAttribute('aria-current');
    });
  }

  function updateInvoice() {
    if (!invoice) return;
    const students = type.value === 'students';
    if (students && enrol && !enrol.checked) {
      invoice.checked = false;
      invoice.disabled = true;
    } else {
      invoice.disabled = !students;
    }
  }

  function updateType() {
    const subjects = type.value === 'subjects';
    const students = type.value === 'students';
    form.dataset.enhanced = 'true';
    form.dataset.subject = String(subjects);
    sessionField.hidden = !subjects;
    session.disabled = !subjects;
    if (studentOptions) {
      studentOptions.hidden = !students;
      if (enrol) enrol.disabled = !students;
      updateInvoice();
    }
    help.textContent = hints[type.value] || 'Choose an import type to see what your file needs.';
  }

  function clearPreview() {
    if (preview.hasChildNodes()) {
      preview.replaceChildren();
      status.textContent = 'Import settings changed. Preview the file again before importing.';
    }
    networkError.hidden = true;
    setStep('prepare');
  }

  function scrollTo(element) {
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    element.scrollIntoView({ block: 'start', behavior: reducedMotion ? 'auto' : 'smooth' });
  }

  type.addEventListener('change', function () { clearPreview(); updateType(); });
  session.addEventListener('change', clearPreview);
  if (enrol) enrol.addEventListener('change', function () { updateInvoice(); clearPreview(); });
  if (invoice) invoice.addEventListener('change', clearPreview);
  file.addEventListener('change', function () {
    clearPreview();
    const chosen = file.files[0];
    fileMeta.hidden = !chosen;
    if (chosen) {
      const kb = Math.max(1, Math.ceil(chosen.size / 1024));
      fileMeta.textContent = kb.toLocaleString() + ' KB selected. Preview to check the rows.';
    }
  });

  page.addEventListener('click', function (event) {
    const link = event.target.closest('[data-import-edit]');
    if (!link) return;
    event.preventDefault();
    clearPreview();
    type.focus({ preventScroll: true });
    scrollTo(form);
  });

  function importForm(event) {
    const element = event.detail.elt;
    const submitted = element && element.closest('form');
    return submitted && (submitted.id === 'import-form' || submitted.id === 'import-confirm-form') ? submitted : null;
  }

  document.body.addEventListener('htmx:beforeRequest', function (event) {
    const submitted = importForm(event);
    if (!submitted) return;
    networkError.hidden = true;
    preview.setAttribute('aria-busy', 'true');
    submitted.querySelectorAll('select, input[type="file"]').forEach(function (input) {
      input.dataset.previouslyDisabled = String(input.disabled);
      input.disabled = true;
    });
    status.textContent = submitted.id === 'import-form' ? 'Checking your CSV. Nothing is being saved.' : 'Importing the ready rows. Please wait.';
  });

  document.body.addEventListener('htmx:afterRequest', function (event) {
    const submitted = importForm(event);
    if (!submitted) return;
    preview.removeAttribute('aria-busy');
    submitted.querySelectorAll('[data-previously-disabled]').forEach(function (input) {
      input.disabled = input.dataset.previouslyDisabled === 'true';
      delete input.dataset.previouslyDisabled;
    });
  });

  document.body.addEventListener('htmx:afterSwap', function (event) {
    if (event.detail.target !== preview) return;
    const stage = preview.querySelector('[data-import-state]');
    if (!stage) return;
    const state = stage.dataset.importState;
    setStep(state === 'error' ? 'prepare' : state);
    const heading = stage.querySelector('[data-import-focus]');
    if (heading) {
      heading.focus({ preventScroll: true });
      status.textContent = heading.textContent.trim();
    }
    scrollTo(preview);
  });

  ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach(function (name) {
    document.body.addEventListener(name, function (event) {
      if (!importForm(event)) return;
      preview.removeAttribute('aria-busy');
      networkError.hidden = false;
      document.getElementById('network-error-title').focus({ preventScroll: true });
      status.textContent = 'The request could not finish. Check your connection and import history before retrying an import.';
      scrollTo(networkError);
    });
  });

  updateType();
  setStep(page.dataset.step || 'prepare');
})();
