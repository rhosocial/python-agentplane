/* apps/console/src/rhosocial/agentplane_console/static/console.js
 *
 * The console's only script: the language switcher. It is a separate file so a
 * strict script-src 'self' policy can hold; the pages work without it (the
 * select simply does nothing).
 */
(function () {
  "use strict";
  document.addEventListener("change", function (event) {
    var select = event.target;
    if (!select || !select.hasAttribute || !select.hasAttribute("data-locale-switch")) {
      return;
    }
    if (select.value) {
      window.location.assign(select.value);
    }
  });

  // Every instant is a UTC <time datetime>; show the reader's zone.
  var locale = document.documentElement.getAttribute("lang") || "en";
  var format;
  try {
    format = new Intl.DateTimeFormat(locale, {
      year: "numeric", month: "short", day: "2-digit",
      hour: "2-digit", minute: "2-digit", timeZoneName: "short"
    });
  } catch (error) {
    format = null;
  }
  if (format) {
    Array.prototype.forEach.call(document.querySelectorAll("time[datetime]"), function (node) {
      var at = new Date(node.getAttribute("datetime"));
      if (isNaN(at.getTime())) { return; }
      node.textContent = format.format(at);
      node.title = at.toISOString();
    });
  }
})();
