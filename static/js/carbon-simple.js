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
  // who is responsible for what: filter the branch list, tick / untick the shown ones, live count
  function picked() {
    var out = document.querySelector('[data-cs-picked]');
    if (out) { out.textContent = document.querySelectorAll('.cs-pick input:checked').length; }
  }
  document.addEventListener('input', function (e) {
    if (!e.target.matches('[data-cs-filter]')) { return; }
    var q = e.target.value.trim().toLowerCase();
    document.querySelectorAll('.cs-pick').forEach(function (l) {
      l.classList.toggle('cs-hidden', q !== '' && l.getAttribute('data-name').indexOf(q) === -1);
    });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-cs-all]');
    if (!b) { return; }
    var on = b.getAttribute('data-cs-all') === '1';
    document.querySelectorAll('.cs-pick:not(.cs-hidden) input:not(:disabled)').forEach(function (c) { c.checked = on; });
    picked();
  });
  document.addEventListener('change', function (e) { if (e.target.matches('.cs-pick input')) { picked(); } });

  // show the chosen photo's name in our own words (the browser's "Choose file" is hidden)
  document.addEventListener('change', function (e) {
    if (!e.target.matches('.cs-file input[type=file]')) { return; }
    var lbl = e.target.closest('.cs-file').querySelector('[data-cs-file-name]');
    if (!lbl) { return; }
    var f = e.target.files && e.target.files[0];
    lbl.textContent = f ? f.name : lbl.getAttribute('data-cs-empty');
  });

  // copy a sign-in link to send by WhatsApp or e-mail
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-cs-copy]');
    if (!b) { return; }
    var box = document.getElementById(b.getAttribute('data-cs-copy'));
    if (!box) { return; }
    box.select();
    var done = function () { b.textContent = b.getAttribute('data-cs-done') || b.textContent; };
    if (navigator.clipboard) { navigator.clipboard.writeText(box.value).then(done, function () { document.execCommand('copy'); done(); }); }
    else { document.execCommand('copy'); done(); }
  });

  // one tap = one bill: block a second submit while the first is on its way
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (!f.matches('.cs-page form') || f.hasAttribute('data-cs-download')) { return; }
    if (f.dataset.sent) { e.preventDefault(); return; }
    f.dataset.sent = '1';
    f.querySelectorAll('button[type="submit"]').forEach(function (b) { b.disabled = true; });
  });
})();
