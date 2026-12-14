/* HTMX enhances ordinary forms; failed requests keep a visible recovery path. */
(function () {
  'use strict';
  var workspaceIds = ['teacher-workspace', 'teacher-assignment-browser'];

  function workspaceFor(event) {
    var detail = event.detail || {};
    var element = detail.target || detail.elt || event.target;
    return element && element.closest ? element.closest('[data-assignment-workspace]') : null;
  }

  document.addEventListener('htmx:beforeSwap', function (event) {
    var target = event.detail.target;
    if (target && workspaceIds.indexOf(target.id) !== -1 && event.detail.xhr.status === 400) {
      event.detail.shouldSwap = true;
      event.detail.isError = false;
    }
  });

  document.addEventListener('htmx:beforeRequest', function (event) {
    var workspace = workspaceFor(event);
    if (workspace) workspace.setAttribute('aria-busy', 'true');
  });

  document.addEventListener('htmx:afterRequest', function (event) {
    var workspace = workspaceFor(event);
    if (workspace) workspace.removeAttribute('aria-busy');
  });

  document.addEventListener('htmx:afterSwap', function (event) {
    var workspace = workspaceFor(event);
    if (!workspace) return;
    var error = workspace.querySelector('[data-form-errors]');
    if (error) error.focus();
  });

  function showRequestError(event) {
    var workspace = workspaceFor(event);
    if (!workspace) return;
    workspace.removeAttribute('aria-busy');
    var error = workspace.querySelector('[data-assignment-error]');
    if (!error) return;
    error.textContent = 'The request could not be completed. Check your connection and try again. If it persists, reload this page.';
    error.hidden = false;
    error.focus();
  }
  ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach(function (eventName) {
    document.addEventListener(eventName, showRequestError);
  });
}());
