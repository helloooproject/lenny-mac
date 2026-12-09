/* iPhone in Low Power Mode won't autoplay video, and paints its own play icon over each one (his face included).
   When a video is refused, hide it and show its still frame instead; the first tap anywhere starts them all. */
(function () {
  const st = document.createElement('style');
  st.textContent = 'video.np{visibility:hidden!important}';
  document.head.appendChild(st);
  const blocked = new Set();
  const hide = v => {
    if (blocked.has(v)) return;
    blocked.add(v); v.classList.add('np');
    const p = v.getAttribute('poster');
    if (p && v.parentElement && !v.parentElement.style.backgroundImage) v.parentElement.style.background = `#111 url("${p}") center/cover no-repeat`;
  };
  const show = v => { if (blocked.delete(v)) v.classList.remove('np'); };
  const check = v => {
    if (!v.autoplay) return;
    const p = v.play();
    if (p) p.then(() => show(v), e => { if (e && e.name === 'NotAllowedError') hide(v); });
  };
  addEventListener('load', () => setTimeout(() => document.querySelectorAll('video').forEach(check), 300));
  document.addEventListener('playing', e => { if (e.target.tagName === 'VIDEO') show(e.target); }, true);
  const wake = () => blocked.forEach(v => v.play().then(() => show(v), () => {}));
  ['touchend', 'pointerdown'].forEach(t => addEventListener(t, wake, { passive: true }));
})();
