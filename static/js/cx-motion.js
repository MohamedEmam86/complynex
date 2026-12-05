/* Soft ripple where a button is clicked (style in css/complynex-brand.css). Never on "reduce motion".
   The ripple lives in its own clipped layer, so badges or menus attached to a button are never cut off. */
(function () {
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) { return; }
  document.addEventListener('pointerdown', function (e) {
    var b = e.target.closest && e.target.closest('.btn');
    if (!b || b.disabled || b.classList.contains('dropdown-toggle')) { return; }
    if (window.getComputedStyle(b).position === 'static') { b.style.position = 'relative'; }
    var r = b.getBoundingClientRect(), d = Math.max(r.width, r.height);
    var w = document.createElement('span'), s = document.createElement('span');
    w.className = 'cx-rip-wrap';
    s.className = 'cx-ripple';
    s.style.width = s.style.height = d + 'px';
    s.style.left = (e.clientX - r.left - d / 2) + 'px';
    s.style.top = (e.clientY - r.top - d / 2) + 'px';
    w.appendChild(s);
    b.appendChild(w);
    setTimeout(function () { if (w.parentNode) { w.parentNode.removeChild(w); } }, 600);
  }, { passive: true });
})();
