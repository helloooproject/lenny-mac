/* Stage: no blinking on a swap.
   Swapping video.src blanks the frame while the new clip loads and seeks, so every cut blinked.
   Instead, both clips (idle and talking) stay loaded and playing, stacked in the same box.
   A swap seeks the target first and only shows it once its new frame is ready, then a short sideways
   glitch with no brightness flash. Usage: const stage = Stage(box); stage.show('man-idle', 8.1);       */
(function () {
  const CLIPS = ['man-idle', 'man'];
  const css = document.createElement('style');
  css.textContent = `
    .stg-box{isolation:isolate}
    .stg-box video.stg{transition:none}
    .stg-box video.stg+video.stg,.stg-box video.stg.stg-over{position:absolute;inset:0;width:100%;height:100%}
    .stg-glitch video.stg{animation:stg-jit .2s steps(1,end)}
    @keyframes stg-jit{
      0%{transform:translateX(-1.4%);clip-path:inset(0 0 52% 0)}
      25%{transform:translateX(1.1%) skewX(-1.5deg);clip-path:inset(38% 0 0 0)}
      50%{transform:translateX(-.6%);clip-path:none}
      75%{transform:translateX(.3%)}
      100%{transform:none}}
    @media (prefers-reduced-motion: reduce){.stg-glitch video.stg{animation:none}}`;
  document.head.append(css);

  window.Stage = function (box, clips) {   // clips: which faces this box plays (default: his idle + talking)
    clips = clips || CLIPS;
    const old = box.querySelector('video');
    if (getComputedStyle(box).position === 'static') box.style.position = 'relative';
    box.classList.add('stg-box');
    const vids = {};
    clips.forEach((k, i) => {
      const v = document.createElement('video');
      v.muted = true; v.loop = true; v.playsInline = true; v.autoplay = true; v.preload = 'auto';
      v.setAttribute('muted', ''); v.setAttribute('playsinline', '');
      v.className = (old.className ? old.className + ' ' : '') + 'stg' + (i ? ' stg-over' : '');
      v.poster = `assets/${k.replace(/-idle$/, '')}-idle.jpg`;
      v.src = `assets/${k}.mp4`;
      v.style.opacity = k === clips[0] ? '1' : '0';
      box.insertBefore(v, old);
      v.play().catch(() => {});
      vids[k] = v;
    });
    old.remove();
    let cur = vids[clips[0]], token = 0, last = '';
    const glitch = () => {
      if (cv.isConnected) { burstUntil = performance.now() + 260; return; }   // the shader does it
      box.classList.remove('stg-glitch'); void box.offsetWidth; box.classList.add('stg-glitch');
      setTimeout(() => box.classList.remove('stg-glitch'), 220);
    };
    // show clip k from t seconds (wrapped to its length); key dedupes repeat calls for the same shot
    const show = (k, t, key) => {
      key = key || k + '@' + t;
      if (key === last) return; last = key;
      const v = vids[k], my = ++token;
      const reveal = () => {
        if (my !== token) return;
        if (cur !== v) { v.style.opacity = '1'; cur.style.opacity = '0'; cur = v; }
        glitch();
      };
      const go = () => {
        if (my !== token) return;
        const d = v.duration;
        if (t != null && d && isFinite(d)) {
          let done = false; const fin = () => { if (!done) { done = true; reveal(); } };
          v.addEventListener('seeked', fin, { once: true });
          setTimeout(fin, 400);                       // never hang on a slow seek
          v.currentTime = t % d;
        } else reveal();
      };
      v.play().catch(() => {});
      if (v.readyState >= 2) go(); else v.addEventListener('loadeddata', go, { once: true });
    };
    /* the app's hologram glitch, drawn over the box: the visible clip goes through the same shader as Lenny.app.
       Their voice's loudness, frame by frame, tears the picture into sideways bands and splits its colour, so every
       syllable lands on screen. Every swap is a short burst of the same. Quiet = clean picture. */
    let level = 0, burstUntil = 0, meter = null, ac = null, voiceEl = null;
    const cv = document.createElement('canvas');
    cv.setAttribute('aria-hidden', 'true');
    cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:2;display:block';
    const gl = !matchMedia('(prefers-reduced-motion: reduce)').matches && cv.getContext('webgl', { premultipliedAlpha: false });
    const buf = new Float32Array(1024);
    let speakSince = 0, wasTalking = false, peak = 0;
    const voice = el => {   // hook the line player to a level meter (once; needs a user gesture, so on its first play)
      voiceEl = el;
      el.addEventListener('play', () => {
        if (ac) { ac.resume(); return; }
        try {
          ac = new (window.AudioContext || window.webkitAudioContext)();
          const src = ac.createMediaElementSource(el); meter = ac.createAnalyser(); meter.fftSize = 1024;
          src.connect(meter); meter.connect(ac.destination);
        } catch (e) { meter = null; }
      });
    };
    if (gl) {
      box.append(cv);
      const vs = 'attribute vec2 p; varying vec2 uv; void main(){ uv = p * .5 + .5; uv.y = 1. - uv.y; gl_Position = vec4(p, 0., 1.); }';
      const fs = `precision mediump float;
        varying vec2 uv; uniform sampler2D tex; uniform float level, time, aspect, va, px, py;
        float h(float n){ return fract(sin(n) * 43758.5453); }
        void main(){
          vec2 q = uv;   // cover-fit like the video's object-fit/object-position
          if (aspect > va) { float s = va / aspect; q.y = q.y * s + (1. - s) * py; }
          else { float s = aspect / va; q.x = q.x * s + (1. - s) * px; }
          float band = floor(q.y * 46.) + floor(time * 14.);
          float tear = step(.86 - level * .55, h(band)) * (h(band + 7.) - .5) * level * .06;
          tear = clamp(tear, -.024, .024);
          float body = 1. - .92 * smoothstep(.55, .66, q.y);   // the face tears, the body barely
          q.x += tear * body;
          float sp = min(.0012 + level * .009 * body, .0082) * step(.001, level);
          gl_FragColor = vec4(texture2D(tex, q + vec2(sp, 0.)).r, texture2D(tex, q).g, texture2D(tex, q - vec2(sp, 0.)).b, 1.);
        }`;
      const sh = (t, src) => { const x = gl.createShader(t); gl.shaderSource(x, src); gl.compileShader(x); return x; };
      const pr = gl.createProgram();
      gl.attachShader(pr, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, fs)); gl.linkProgram(pr);
      if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) { cv.remove(); }
      else {
        gl.useProgram(pr);
        gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        const loc = gl.getAttribLocation(pr, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
        const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
        [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]
          .forEach(([a, b]) => gl.texParameteri(gl.TEXTURE_2D, a, b));
        const U = n => gl.getUniformLocation(pr, n), uL = U('level'), uT = U('time'), uA = U('aspect'), uV = U('va'), uX = U('px'), uY = U('py');
        const pct = (s, i) => { const v = (s || '50% 50%').split(' ')[i] || '50%'; return v.endsWith('%') ? parseFloat(v) / 100 : .5; };
        const frame = now => {
          const v = cur, r = Math.min(devicePixelRatio, 2), w = cv.clientWidth * r | 0, hh = cv.clientHeight * r | 0;
          if (w && hh && (cv.width !== w || cv.height !== hh)) { cv.width = w; cv.height = hh; gl.viewport(0, 0, w, hh); }
          // talking = his talking clip is on screen. Not gated on the voice playing: muted, blocked (Safari) or not yet
          // hooked, the voice can be paused while he talks, and then he never glitched at all
          const talking = !/-idle/.test(v.src);
          let raw = 0;
          if (meter && talking && voiceEl && !voiceEl.paused) { meter.getFloatTimeDomainData(buf); let s2 = 0; for (const x of buf) s2 += x * x; raw = Math.min(1, Math.sqrt(s2 / buf.length) * 7); }
          if (talking && !wasTalking) { speakSince = now; peak = 0; }
          wasTalking = talking; peak = Math.max(peak, raw);
          // no meter, or it reads flat (sound off, blocked, some browsers hand it silence): fake syllables so the glitch still goes
          if (talking && peak < .08 && now - speakSince > 300) raw = .2 + .55 * Math.abs(Math.sin(now / 95) * Math.sin(now / 41));
          if (now < burstUntil) raw = Math.max(raw, .75 * Math.sin((burstUntil - now) / 260 * Math.PI));
          level += (raw - level) * (raw > level ? .5 : .15);
          // quiet and clean: let the video show through and skip the upload (cheap with several faces on a page)
          const live = level > .003 || talking || now < burstUntil;
          if (cv.style.visibility !== (live ? 'visible' : 'hidden')) cv.style.visibility = live ? 'visible' : 'hidden';
          if (live && v.readyState >= 2 && v.videoWidth) {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, v);
            const cs = getComputedStyle(v);
            if (cv.style.filter !== cs.filter) cv.style.filter = cs.filter === 'none' ? '' : cs.filter;
            gl.uniform1f(uL, level * (matchMedia('(prefers-reduced-motion:reduce)').matches ? .4 : 1));   // gentler for reduced motion
            gl.uniform1f(uT, now / 1000); gl.uniform1f(uA, w / hh); gl.uniform1f(uV, v.videoWidth / v.videoHeight);
            gl.uniform1f(uX, pct(cs.objectPosition, 0)); gl.uniform1f(uY, pct(cs.objectPosition, 1));
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
          }
          requestAnimationFrame(frame);
        };
        requestAnimationFrame(frame);
      }
    }
    return { show, glitch, voice, current: () => cur };
  };
  /* a portrait that glitches now and then on its own (every few seconds, at random, like the app's idle cuts) */
  window.Portrait = function (box, clip) {
    const st = Stage(box, [clip]);
    const again = () => setTimeout(() => { if (!document.hidden) st.glitch(); again(); }, 3000 + Math.random() * 5000);
    again();
    return st;
  };
})();
