/* Text links: the letters lift one after another, then each pops a colour and settles back to ink, with a few
   dots bursting off the end. The text is split into per-letter <i>s (aria-hidden); the link keeps its words as
   aria-label. Long links go word by word so the wave stays under the cap. Timings live in CSS (--wv-*). Reduced motion: a colour only. */
(() => {
  const PALETTE = ['#e5251b', '#ff8a00', '#f2c200', '#2bb673', '#2f7cf6', '#b45cf0'];
  const calm = matchMedia('(prefers-reduced-motion:reduce)');
  const cs = getComputedStyle(document.documentElement), num = (k, d) => parseFloat(cs.getPropertyValue(k)) || d;
  const STEP = num('--wv-step', 30), CAP = num('--wv-cap', 450), LIFT = num('--wv-lift', 380), DOTS = num('--wv-dots', 500);
  const links = document.querySelectorAll('.bar a, .foot a, .about a, #replay2, .top a, main a');
  let n = 0;
  links.forEach(a => {
    if ((a.closest('#screen') && a.id !== 'replay2') || a.children.length || !a.textContent.trim()) return;   // only plain-text links, never the film's own UI
    const text = a.textContent, letters = [...text];
    const nl = letters.filter(c => c !== ' ').length, words = text.trim().split(/\s+/).length;
    const byWord = nl * STEP > CAP, step = byWord ? Math.min(120, CAP / Math.max(1, words - 1)) : STEP;   // long links: the wave goes word by word, capped
    const wrap = document.createElement('span'); wrap.setAttribute('aria-hidden', 'true');
    let k = 0, w = 0, last = 0, word = null;
    letters.forEach(ch => {
      if (ch === ' ') { wrap.append(' '); w++; word = null; return; }   // real spaces stay, so long links still wrap between words
      if (!word) { word = document.createElement('span'); word.className = 'w'; wrap.append(word); }
      const d = Math.round((byWord ? w : k) * step); k++; last = d;
      const i = document.createElement('i'); i.textContent = ch; i.style.setProperty('--d', d + 'ms'); word.append(i);
    });
    a.setAttribute('aria-label', text.trim()); a.textContent = ''; a.append(wrap);
    a.classList.add('wv'); a.style.setProperty('--c', PALETTE[n++ % PALETTE.length]);
    const total = last + LIFT * .4;   // the colour pops as the last letter lands (the spring has done its work by then)
    let t = 0;
    const burst = () => {
      if (calm.matches) return;
      a.classList.remove('pop'); void a.offsetWidth; a.classList.add('pop');
      const w = a.offsetWidth, h = a.offsetHeight;
      for (let d = 0; d < 4; d++) {
        const dot = document.createElement('i'); dot.className = 'dot'; dot.setAttribute('aria-hidden', 'true');
        const ang = (-60 + d * 40) * Math.PI / 180, r = 10 + Math.random() * 6;
        dot.style.left = (w + 2) + 'px'; dot.style.top = (h / 2 - 2) + 'px';
        dot.style.setProperty('--dx', (Math.cos(ang) * r).toFixed(1) + 'px'); dot.style.setProperty('--dy', (Math.sin(ang) * r).toFixed(1) + 'px');
        a.append(dot); setTimeout(() => dot.remove(), DOTS + 50);
      }
    };
    const enter = () => { clearTimeout(t); t = setTimeout(burst, total); };
    const leave = () => { clearTimeout(t); a.classList.remove('pop'); };
    a.addEventListener('mouseenter', enter); a.addEventListener('focus', enter);
    a.addEventListener('mouseleave', leave); a.addEventListener('blur', leave);
  });
})();
