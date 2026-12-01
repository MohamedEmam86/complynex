/* Carbon — simple pages: show / hide parts of the upload form (no inline handlers, CSP). */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  function show(el, on) { if (el) { el.classList.toggle('cs-hidden', !on); } }
  function sync() {
    var multi = document.querySelector('[data-cs-toggle="cs-multi"]');
    if (multi) { show($('cs-multi'), multi.checked); }
    var help = document.querySelector('[data-cs-help]');
    var byAmount = document.querySelector('[data-cs-fuel="amount"]');
    var amount = !!(byAmount && byAmount.checked);
    var helped = !!(help && help.checked);
    show($('cs-amount'), amount && !helped);
    show($('cs-qty'), !amount && !helped);
  }
  document.addEventListener('change', function (e) {
    if (e.target.matches('[data-cs-toggle], [data-cs-help], [data-cs-fuel]')) { sync(); }
  });
  document.addEventListener('DOMContentLoaded', sync);
  // one tap = one bill: block a second submit while the first is on its way
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (!f.matches('.cs-page form') || f.hasAttribute('data-cs-download')) { return; }
    if (f.dataset.sent) { e.preventDefault(); return; }
    f.dataset.sent = '1';
    f.querySelectorAll('button[type="submit"]').forEach(function (b) { b.disabled = true; });
  });
})();
