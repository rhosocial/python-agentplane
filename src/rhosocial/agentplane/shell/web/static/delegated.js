/* src/rhosocial/agentplane/shell/web/static/delegated.js
 *
 * The one implementation of in-page submission for a delegated link.
 *
 * Both pages load this file; nothing about a decision, the CSRF token, the
 * link's lifetime or the target lives here. The script only moves the server's
 * answer onto the page:
 *
 * - a link is redeemed by the POST, so navigating afterwards would reopen a
 *   consumed URL; the answer stays where it was asked for;
 * - the only navigation performed is a step-up redirect the server asked for;
 * - a `data-window` form is reusable: a completed use leaves it enabled, and
 *   only expiry/invalidity locks the page;
 * - the copy comes from the rendered catalogue (`_delegated_messages.html`),
 *   never from this file.
 *
 * Submission is handled by one listener on the document, so a form a page
 * renders later (after redrawing a region, for example) is submitted the same
 * way without being bound again. An application that needs more listens for
 * the `delegated:settled` event this script dispatches on the form; the event
 * carries the sentence and its kind, so the application never re-derives them.
 */
(function () {
  "use strict";
  if (typeof window.fetch !== "function") { return; }

  var messages = {};
  var template = document.querySelector("template[data-delegated-messages]");
  if (template) {
    Array.prototype.forEach.call(
      template.content.querySelectorAll("[data-state]"),
      function (node) {
        messages[node.getAttribute("data-state")] = node.textContent.trim();
      }
    );
  }

  /* A one-time page is spent by any terminal answer. A window page is spent
   * only by expiry or invalidity: a completed use is just one use. */
  var TERMINAL = ["approved", "denied", "completed", "failed", "expired", "invalid"];
  var WINDOW_TERMINAL = ["expired", "invalid"];
  var KIND = {
    approved: "ok",
    completed: "ok",
    denied: "muted",
    failed: "danger",
    expired: "danger",
    invalid: "danger"
  };

  function setBusy(form, busy) {
    Array.prototype.forEach.call(
      form.querySelectorAll("button, input, select, textarea"),
      function (item) { item.disabled = busy; }
    );
  }

  function show(form, text, kind) {
    var slot = form.querySelector("[data-delegated-status]");
    if (!slot) { return; }
    slot.textContent = text || "";
    if (kind) {
      slot.setAttribute("data-kind", kind);
    } else {
      slot.removeAttribute("data-kind");
    }
    slot.hidden = !text;
  }

  function showResult(form, value) {
    var slot = form.querySelector("[data-delegated-result]");
    if (!slot || value === undefined || value === null) { return; }
    slot.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    slot.hidden = false;
  }

  function settle(form, data) {
    var message = data.error_message || messages[data.state] || messages.failed || "";
    var kind = KIND[data.state] || "danger";
    show(form, message, kind);
    showResult(form, data.result);

    var note = document.querySelector("[data-delegated-remaining]");
    if (note && data.note) { note.textContent = data.note; }

    var reusable = form.hasAttribute("data-window");
    var terminal = reusable ? WINDOW_TERMINAL : TERMINAL;
    if (terminal.indexOf(data.state) === -1) {
      setBusy(form, false);
    } else {
      Array.prototype.forEach.call(
        document.querySelectorAll("form[data-delegated-form]"),
        function (item) {
          item.setAttribute("data-delegated-settled", "yes");
          setBusy(item, true);
        }
      );
    }

    /* Applications extend this by listening, not by copying the script.
     * The resolved sentence travels with the event. */
    form.dispatchEvent(new CustomEvent("delegated:settled", {
      bubbles: true,
      detail: {state: data.state, kind: kind, message: message, answer: data}
    }));
  }

  function submit(form, event) {
    var body = new FormData(form);
    var submitter = event && event.submitter;
    if (submitter && submitter.name) {
      /* A submit button's own name/value is not part of FormData. */
      body.append(submitter.name, submitter.value);
    }
    setBusy(form, true);
    show(form, messages.busy || "", "muted");
    fetch(form.getAttribute("action"), {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
    }).then(function (response) {
      return response.json().catch(function () { return null; });
    }).then(function (data) {
      if (!data) {
        show(form, messages.network || messages.failed || "", "danger");
        setBusy(form, false);
        return;
      }
      if (data.redirect) {
        /* Step-up is the one navigation the server may ask for. */
        window.location.assign(data.redirect);
        return;
      }
      settle(form, data);
    }).catch(function () {
      show(form, messages.network || messages.failed || "", "danger");
      setBusy(form, false);
    });
  }

  /* Every instant the page carries is a UTC <time datetime>; show it in the
   * reader's zone and name that zone. This is the last step only: the
   * attribute keeps the UTC instant and `title` keeps it visible. */
  function localizeTimes() {
    var locale = document.documentElement.getAttribute("lang") || "en";
    var format;
    try {
      format = new Intl.DateTimeFormat(locale, {
        year: "numeric",
        month: "short",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        timeZoneName: "short"
      });
    } catch (error) {
      return;
    }
    Array.prototype.forEach.call(
      document.querySelectorAll("time[datetime]"),
      function (node) {
        var at = new Date(node.getAttribute("datetime"));
        if (isNaN(at.getTime())) { return; }
        node.textContent = format.format(at);
        node.title = at.toISOString();
      }
    );
  }
  localizeTimes();

  /* Delegated at the document, so a form swapped in later still works. */
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || form.nodeName !== "FORM" || !form.hasAttribute("data-delegated-form")) {
      return;
    }
    event.preventDefault();
    if (form.getAttribute("data-delegated-settled") === "yes") { return; }
    submit(form, event);
  });
})();
