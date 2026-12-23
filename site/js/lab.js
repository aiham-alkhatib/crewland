// The page engine: replay clock over the run's events, one frame loop, canvas marks and labels,
// and small DOM helpers. All page text goes in through textContent; no HTML strings are parsed.
window.LAB = (() => {
  const T = (k, v) => window.I18N.t(k, v);
  const COLORS = { work: '#f0b456', wait: '#8db4dc', done: '#6fd1a3', fail: '#ff7c68', rest: '#7d8f96' };
  const DONE_HOLD = 6;      // seconds a finished agent keeps its "done" mark before it reads as idle
  const HANDOFF_SPAN = 5;   // seconds a hand-off stays "in transit"
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const MODE = { working: 'work', queued: 'wait', waiting: 'wait', stopping: 'wait', done: 'done', failed: 'fail', cancelled: 'fail', idle: 'rest' };
  const lab = { C: null, byId: {}, COLORS, DONE_HOLD, HANDOFF_SPAN, calm, T };

  lab.init = model => { lab.C = model; lab.byId = Object.fromEntries(model.agents.map(a => [a.id, a])); };
  lab.nameOf = id => { const a = lab.byId[id]; if (!a) return id; if (a.porter) return T('name_porter'); return a.key ? T('name_' + a.key) : id; };
  lab.roleOf = id => { const a = lab.byId[id]; if (!a) return ''; if (a.porter) return T('role_porter'); if (a.spare) return T('role_resting'); if (a.member && !a.key) return T('role_member'); return T('role_' + a.key); };
  lab.charOf = id => { const a = lab.byId[id]; return a && a.member ? T('char_' + (a.sprite || a.mermaid || 'none')) : ''; };
  // the name drawn under a character: "Coder · the cook"
  lab.label = id => { const c = lab.charOf(id); return lab.nameOf(id) + (c ? ' · ' + c : lab.byId[id] && lab.byId[id].mermaid ? ' · ' + T('role_resting') : ''); };
  lab.shown = s => String(s || '').replace(/ \[cut\]$/, ' …');

  // ---------- replay ----------
  function createReplay(model, opts = {}) {
    const listeners = new Set();
    const r = { t: 0, speed: 1, paused: !!opts.paused, loops: 0, hold: 0, live: !!opts.live, follow: !!opts.live };
    Object.defineProperty(r, 'length', { get: () => Math.max(model.length, r.live ? r.t : 0) });
    let last = 0, indexed = -1, byAgent = new Map();
    function index() {
      if (indexed === model.events.length) return;
      byAgent = new Map(); indexed = model.events.length;
      model.events.forEach((e, i) => { e.i = i; if (!byAgent.has(e.agent)) byAgent.set(e.agent, []); byAgent.get(e.agent).push(e); });
    }
    function fire(msg) { for (const fn of listeners) fn(msg); }
    function cross(from, to) { for (const e of model.events) if (e.t > from && e.t <= to) fire({ type: 'event', e }); }
    r.tick = dt => {
      if (r.hold > 0) return;
      if (r.live && r.follow && !r.paused) {
        const now = Date.now() / 1000 - model.started;
        const cap = model.ended ? model.lastT + 2 : model.lastT + 60;
        const next = Math.max(r.t, Math.min(now, cap));
        cross(last, next); r.t = next; last = r.t; return;
      }
      if (r.paused) return;
      r.t += dt * r.speed;
      if (r.t >= r.length) {
        if (r.live) { r.t = r.length; r.paused = true; fire({ type: 'end' }); }
        else { r.t = 0; r.loops++; last = 0; fire({ type: 'loop' }); return; }
      }
      cross(last, r.t); last = r.t;
    };
    r.seek = t => { r.t = Math.max(0, Math.min(r.length - .01, t)); last = r.t; if (r.live) r.follow = false; fire({ type: 'seek' }); };
    r.on = fn => (listeners.add(fn), () => listeners.delete(fn));
    r.events = () => model.events;
    r.state = (id, at = r.t) => {
      index();
      const list = byAgent.get(id) || [];
      let k = -1;
      for (let i = 0; i < list.length; i++) { if (list[i].t > at) break; k = i; }
      if (id === 'manager') {
        // the log has no line for the manager between the request and its first decision
        const req = model.events.find(e => e.kind === 'request' && e.to === 'manager' && e.t <= at);
        if (req && (k < 0 || list[k].t < req.t)) return { state: 'working', mode: 'work', task: null, since: req.t, text: T('readingRequest'), inferred: true };
      }
      if (k < 0) return { state: 'idle', mode: 'rest', task: null, since: 0, text: '' };
      const cur = list[k];
      let mode = MODE[cur.state] || 'rest', shown = cur;
      if (cur.state === 'idle' && k > 0) {
        const prev = list[k - 1];
        if ((prev.state === 'done' || prev.state === 'failed' || prev.state === 'cancelled') && at - prev.t < DONE_HOLD) { mode = MODE[prev.state]; shown = prev; }
      }
      let j = list.indexOf(shown);
      while (j > 0 && list[j - 1].state === shown.state) j--;
      return { state: shown.state, mode, task: shown.task, since: list[j].t, text: shown.text, event: shown };
    };
    // the brief of the agent's current (or last) task: the hand-off that queued it
    r.brief = (id, at = r.t) => { let b = null; for (const e of model.events) { if (e.t > at) break; if (e.kind === 'handoff' && e.to === id && e.from !== id) b = e; } return b; };
    r.handoffs = (at = r.t) => model.events.filter(e => e.kind === 'handoff' && e.t <= at && at < e.t + HANDOFF_SPAN).map(e => ({ e, p: (at - e.t) / HANDOFF_SPAN }));
    r.pastCount = (at = r.t) => { let n = 0; for (const e of model.events) { if (e.t > at) break; n++; } return n; };
    // every line about an agent up to `at`, without empty idle lines and repeats
    r.conversation = (id, at = r.t) => {
      const out = [];
      for (const e of model.events) {
        if (e.t > at) break;
        if (!(e.agent === id || e.from === id || e.to === id)) continue;
        if (!e.text) continue;
        const prev = out.at(-1);
        if (prev && prev.text === e.text && prev.agent === e.agent) continue;
        out.push(e);
      }
      return out;
    };
    r.latest = (at = r.t) => { let l = null; for (const e of model.events) { if (e.t > at) break; if (e.text) l = e; } return l; };
    r.results = (id, at = r.t) => model.events.filter(e => e.t <= at && e.agent === id && e.output);
    r.written = (id, at = r.t) => {
      const out = new Map();
      for (const e of model.events) { if (e.t > at) break; if (e.agent !== id) continue; const m = /^write_file ([A-Za-z0-9._-]{1,80}) \((\d+) bytes\)/.exec(e.text); if (m) out.set(m[1], +m[2]); }
      return [...out].map(([name, bytes]) => ({ name, bytes }));
    };
    if (opts.auto !== false) loop(dt => r.tick(dt));
    return r;
  }

  // ---------- frame loop: one rAF for the page, stops while the page is hidden ----------
  const jobs = new Set();
  let raf = 0, lastFrame = 0;
  const stats = { frames: 0, hiddenStops: 0, running: false };
  function frame(now) {
    raf = 0;
    if (document.hidden) { stats.running = false; return; }
    const dt = lastFrame ? Math.min(.1, (now - lastFrame) / 1000) : 0;
    if (now - lastFrame >= 30 || !lastFrame) {      // about 30 frames a second is enough for 6-8 fps sprites
      lastFrame = now; stats.frames++;
      for (const fn of jobs) fn(dt, now / 1000);
    }
    raf = requestAnimationFrame(frame);
    stats.running = true;
  }
  function start() { if (!raf && !document.hidden) { lastFrame = 0; raf = requestAnimationFrame(frame); } }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { if (raf) cancelAnimationFrame(raf); raf = 0; stats.running = false; stats.hiddenStops++; }
    else start();
  });
  function loop(fn) { jobs.add(fn); start(); return () => jobs.delete(fn); }

  // ---------- canvas helpers ----------
  function fitCanvas(canvas) {
    const r = canvas.getBoundingClientRect(), dpr = Math.min(2, devicePixelRatio || 1);
    const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
    const changed = canvas.width !== w || canvas.height !== h;
    if (changed) { canvas.width = w; canvas.height = h; }
    return { w: r.width, h: r.height, dpr, changed };
  }
  function visibleWatcher(el) {
    const v = { on: true };
    if ('IntersectionObserver' in window) new IntersectionObserver(es => { v.on = es[0].isIntersecting; }, { rootMargin: '80px' }).observe(el);
    return v;
  }
  function loadImage(src) {
    return new Promise((res, rej) => { const im = new Image(); im.decoding = 'async'; im.onload = () => res(im); im.onerror = () => rej(Error('Could not load ' + src)); im.src = src; });
  }
  function loadScript(src) {
    return new Promise((res, rej) => {
      if (document.querySelector(`script[data-src="${src}"]`)) return res();
      const s = document.createElement('script'); s.src = src; s.dataset.src = src; s.onload = res; s.onerror = () => rej(Error('Could not load ' + src)); document.head.append(s);
    });
  }

  // ---------- marks over characters (screen space, CSS px) ----------
  function rr(g, x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }
  function glyph(g, mode, x, y, s, time) {
    g.save(); g.translate(x, y); g.lineCap = 'round'; g.lineJoin = 'round'; g.lineWidth = 1.8 * s; g.strokeStyle = '#0d1418'; g.fillStyle = '#0d1418';
    if (mode === 'wait') { for (let i = 0; i < 3; i++) { const k = (Math.sin(time * 5 - i * .9) + 1) / 2; g.globalAlpha = .35 + .65 * k; g.beginPath(); g.arc((i - 1) * 4.2 * s, 0, 1.6 * s, 0, 7); g.fill(); } }
    else if (mode === 'done') { g.beginPath(); g.moveTo(-4 * s, 0); g.lineTo(-1 * s, 3 * s); g.lineTo(4.5 * s, -3.5 * s); g.stroke(); }
    else if (mode === 'fail') { g.beginPath(); g.moveTo(0, -4 * s); g.lineTo(0, 1 * s); g.stroke(); g.beginPath(); g.arc(0, 4 * s, 1.1 * s, 0, 7); g.fill(); }
    else if (mode === 'work') { const a = time * 3; for (let i = 0; i < 3; i++) { g.beginPath(); g.arc(0, 0, 3.6 * s, a + i * 2.1, a + i * 2.1 + 1.1); g.stroke(); } }
    g.restore();
  }
  // the page uses the flag style: a small pennant on a pole beside the character
  function drawMark(g, mode, x, y, time, info = {}) {
    if (mode === 'rest' || (mode === 'work' && !info.showWork)) return;
    const col = COLORS[mode], top = y - 34, wave = Math.sin(time * 4 + x * .1);
    g.save();
    g.strokeStyle = '#e9dfc8'; g.lineWidth = 1.6; g.beginPath(); g.moveTo(x + 10, y - 4); g.lineTo(x + 10, top); g.stroke();
    g.fillStyle = col; g.beginPath(); g.moveTo(x + 10, top); g.quadraticCurveTo(x + 22, top + 2 + wave * 2, x + 32, top + 6 + wave); g.lineTo(x + 10, top + 14); g.closePath(); g.fill();
    if (mode !== 'done') glyph(g, mode, x + 18, top + 7, .6, time);
    g.restore();
  }
  function drawLabel(g, text, x, y, opts = {}) {
    g.save(); g.font = (opts.font || '600 12px Bahnschrift, "Segoe UI", sans-serif'); g.textAlign = 'center'; g.textBaseline = 'middle';
    const w = g.measureText(text).width + 14;
    g.fillStyle = opts.bg || 'rgba(9,15,18,.88)'; rr(g, x - w / 2, y - 10, w, 20, 3); g.fill();
    if (opts.line) { g.fillStyle = opts.line; g.fillRect(x - w / 2, y + 8, w, 2); }
    g.fillStyle = opts.color || '#f0e8d8'; g.fillText(text, x, y + .5); g.restore();
  }
  function drawParcel(g, x, y, time, item, showTag) {
    g.save(); g.translate(x, y + Math.sin(time * 9) * 1.2);
    g.fillStyle = '#b98348'; rr(g, -8, -7, 16, 12, 2); g.fill(); g.strokeStyle = '#5c3a1b'; g.lineWidth = 1.3; g.stroke();
    g.beginPath(); g.moveTo(-8, -2); g.lineTo(8, -2); g.moveTo(0, -7); g.lineTo(0, 5); g.stroke();
    g.restore();
    if (showTag && item) drawLabel(g, item, x, y - 18, { bg: '#f3e6c8', color: '#2a1b0c', font: '600 11px Bahnschrift, "Segoe UI", sans-serif' });
  }
  // the city's hand-off: a pearl that glows as it drifts through the water
  function drawPearl(g, x, y, time, item, showTag) {
    g.save(); g.translate(x, y + Math.sin(time * 5) * 1.6);
    const glow = g.createRadialGradient(0, 0, 2, 0, 0, 16); glow.addColorStop(0, 'rgba(225,250,255,.55)'); glow.addColorStop(1, 'rgba(225,250,255,0)');
    g.fillStyle = glow; g.beginPath(); g.arc(0, 0, 16, 0, 7); g.fill();
    const body = g.createRadialGradient(-2.5, -2.5, 1, 0, 0, 7); body.addColorStop(0, '#ffffff'); body.addColorStop(.55, '#f2e4f1'); body.addColorStop(1, '#b9a6c4');
    g.fillStyle = body; g.beginPath(); g.arc(0, 0, 7, 0, 7); g.fill(); g.strokeStyle = 'rgba(70,52,86,.55)'; g.lineWidth = 1; g.stroke();
    g.restore();
    if (showTag && item) drawLabel(g, item, x, y - 18, { bg: '#e4f4f6', color: '#10303a', font: '600 11px Bahnschrift, "Segoe UI", sans-serif' });
  }

  // ---------- DOM helpers ----------
  const clock = t => { t = Math.max(0, Math.floor(t)); return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0'); };
  // el('p', {class: 'x', dir: 'auto'}, 'text', child) -- strings become text nodes
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) { if (v === null || v === undefined || v === false) continue; if (k === 'text') n.textContent = v; else if (k.startsWith('on')) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? '' : v); }
    for (const k of kids) if (k !== null && k !== undefined && k !== false) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
    return n;
  }
  // hand-drawn line icons (one family: 1.6 stroke, round caps, 16 grid)
  const ICONS = {
    play: [['path', { d: 'M5 3.5v9l7.5-4.5z' }]],
    pause: [['path', { d: 'M5.5 3.5v9M10.5 3.5v9' }]],
    restart: [['path', { d: 'M3.5 8a4.5 4.5 0 1 0 1.4-3.3' }], ['path', { d: 'M3.5 2.8v2.4h2.4' }]],
    live: [['circle', { cx: 8, cy: 8, r: 2 }], ['path', { d: 'M4.5 4.5a5 5 0 0 0 0 7M11.5 4.5a5 5 0 0 1 0 7' }]],
    tape: [['circle', { cx: 5, cy: 8, r: 2.2 }], ['circle', { cx: 11, cy: 8, r: 2.2 }], ['path', { d: 'M5 10.2h6' }]],
    file: [['path', { d: 'M4 2.5h5l3 3v8H4z' }], ['path', { d: 'M9 2.5v3h3' }]],
    globe: [['circle', { cx: 8, cy: 8, r: 5.8 }], ['path', { d: 'M2.2 8h11.6M8 2.2c-2 2-2 9.6 0 11.6M8 2.2c2 2 2 9.6 0 11.6' }]],
  };
  function icon(name, size = 16) {
    const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg');
    for (const [k, v] of Object.entries({ class: 'ic', width: size, height: size, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) s.setAttribute(k, v);
    for (const [tag, at] of ICONS[name] || []) { const p = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(at)) p.setAttribute(k, v); s.append(p); }
    return s;
  }
  // absolute machine paths inside model output are shortened to their last part
  const ABS = /(?:[A-Za-z]:[\\/]|\\\\)[^\s"'<>|`*]+|(?<![\w/.~:-])\/(?:[\w.-]+\/)+[\w.-]+/g;
  lab.redact = s => String(s).replace(ABS, m => '[path]/' + m.split(/[\\/]/).filter(Boolean).pop());

  function weight() {
    const list = performance.getEntriesByType('resource'), nav = performance.getEntriesByType('navigation')[0];
    let bytes = nav ? (nav.encodedBodySize || 0) : 0; for (const r of list) bytes += r.encodedBodySize || r.transferSize || 0;
    return { requests: list.length + 1, mb: +(bytes / 1048576).toFixed(2), api: list.filter(r => /\/api\//.test(r.name)).length, offsite: list.filter(r => new URL(r.name).origin !== location.origin).length };
  }

  return Object.assign(lab, { createReplay, loop, stats, fitCanvas, visibleWatcher, loadImage, loadScript, drawMark, drawLabel, drawParcel, drawPearl, rr, clock, el, icon, weight });
})();
