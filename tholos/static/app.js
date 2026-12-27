/* Tholos UI helpers: toasts, grid keyboard editing, form reset after htmx posts. */
(function () {
  "use strict";

  function showToast(message) {
    if (!message) return;
    var box = document.getElementById("toasts");
    if (!box) return;
    var toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = typeof message === "string" ? message : message.message || "";
    box.appendChild(toast);
    window.setTimeout(function () {
      toast.remove();
    }, 4000);
  }

  document.body.addEventListener("toast", function (event) {
    showToast(event.detail && event.detail.value !== undefined ? event.detail.value : event.detail);
  });

  document.body.addEventListener("reset-form", function (event) {
    var id = event.detail && event.detail.value !== undefined ? event.detail.value : event.detail;
    var form = id ? document.getElementById(id) : null;
    if (form && form.tagName === "FORM") {
      form.reset();
    }
  });

  document.body.addEventListener("htmx:afterRequest", function (event) {
    var form = event.detail && event.detail.elt;
    if (form && form.tagName === "FORM" && form.hasAttribute("data-reset")) {
      form.reset();
    }
  });

  // Lane refreshes replace their HTML. Keep only drafts for forms that still
  // exist in the new response; a decision made elsewhere must remove its card.
  var laneDrafts = new WeakMap();

  function draftFields(lane) {
    return lane.querySelectorAll('form[hx-post] textarea[name], form[hx-post] input[type="text"][name]');
  }

  function draftKey(field) {
    return JSON.stringify([field.form.getAttribute("hx-post"), field.name]);
  }

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    var lane = detail.target;
    if (!detail.shouldSwap || !detail.requestConfig || detail.requestConfig.verb !== "get" ||
        !lane || (lane.id !== "waiting-cards" && lane.id !== "working-cards")) return;

    var drafts = new Map();
    draftFields(lane).forEach(function (field) {
      drafts.set(draftKey(field), {
        value: field.value,
        focused: document.activeElement === field,
        start: field.selectionStart,
        end: field.selectionEnd,
        direction: field.selectionDirection
      });
    });
    laneDrafts.set(detail.xhr, drafts);
  });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    var detail = event.detail;
    var drafts = laneDrafts.get(detail.xhr);
    if (!drafts) return;
    laneDrafts.delete(detail.xhr);

    draftFields(detail.target).forEach(function (field) {
      var draft = drafts.get(draftKey(field));
      if (!draft) return;
      field.value = draft.value;
      if (draft.focused) {
        field.focus({preventScroll: true});
        field.setSelectionRange(draft.start, draft.end, draft.direction);
      }
    });
  });

  document.addEventListener("keydown", function (event) {
    var input = event.target;
    if (!input.classList || !input.classList.contains("cell")) return;
    if (event.key === "Enter") {
      event.preventDefault();
      input.form.requestSubmit();
    } else if (event.key === "Escape") {
      input.value = input.defaultValue;
      input.blur();
    }
  });

  document.addEventListener("dblclick", function (event) {
    var input = event.target;
    if (input.classList && input.classList.contains("cell")) {
      input.focus();
      input.select();
    }
  });
})();
