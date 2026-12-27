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

  // The Working lane reloads on every live event. Hold that reload while a task
  // result is being typed, then reload once the field loses focus or the mark-done
  // form finishes its own request.
  var pendingWorkingRefresh = false;

  function resultField(el) {
    return el && el.matches && el.matches(".task-done-form input[name='result']") ? el : null;
  }

  function refreshWorking() {
    pendingWorkingRefresh = false;
    var cards = document.getElementById("working-cards");
    if (cards && window.htmx) {
      window.htmx.ajax("GET", cards.getAttribute("hx-get"), { target: "#working-cards" });
    }
  }

  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var elt = event.detail && event.detail.elt;
    if (elt && elt.id === "working-cards" && resultField(document.activeElement)) {
      event.preventDefault();
      pendingWorkingRefresh = true;
    }
  });

  document.body.addEventListener("htmx:afterRequest", function (event) {
    var elt = event.detail && event.detail.elt;
    if (elt && elt.matches && elt.matches(".task-done-form") && pendingWorkingRefresh) {
      pendingWorkingRefresh = false;
    }
  });

  document.body.addEventListener("focusout", function (event) {
    if (!resultField(event.target) || !pendingWorkingRefresh) return;
    window.setTimeout(function () {
      if (!pendingWorkingRefresh || resultField(document.activeElement)) return;
      var active = document.activeElement;
      // A click on "Mark done" submits the form, whose response reloads the lane.
      if (active && active.closest && active.closest(".task-done-form")) return;
      refreshWorking();
    }, 0);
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
