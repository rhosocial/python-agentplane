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
})();
