/* Assignment board: keep selection feedback and let pickers refresh the board. */
(function () {
  'use strict';

  function enhance(root) {
    root.querySelectorAll('[data-js-only]').forEach(function (element) { element.hidden = false; });
    root.querySelectorAll('form').forEach(syncSelection);
  }
  enhance(document);
  document.addEventListener('htmx:afterSwap', function () { enhance(document); });

  function syncSelection(form) {
    var output = form.querySelector('[data-selection-count]');
    var submit = form.querySelector('[data-assign-selected]');
    if (!output && !submit) return;
    var count = form.querySelectorAll('input[name="class_subject_ids"]:checked:not(:disabled)').length;
    if (output) output.textContent = count ? count + ' subject' + (count === 1 ? '' : 's') + ' selected' : 'Select at least one subject.';
    if (submit) submit.disabled = count === 0;
  }

  document.addEventListener('click', function (event) {
    var cancel = event.target.closest('[data-close-details]');
    if (cancel) {
      var details = cancel.closest('details');
      details.open = false;
      details.querySelector('summary').focus();
    }
  });

  document.addEventListener('change', function (event) {
    var picker = event.target.closest('[data-autosubmit]');
    if (picker && picker.form) {
      picker.form.requestSubmit();
      return;
    }
    if (event.target.name !== 'class_subject_ids') return;
    syncSelection(event.target.closest('form'));
  });
}());
