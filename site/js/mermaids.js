// Mermaid City as the Design department. Adapted from the city study: same stations, sheets, rest
// places and swim paths, driven by the replay. A mermaid a member stands for swims to her station
// while the member has work, works there, and swims back to rest; the rest always rest, and only
// the members' mermaids load work and swim art.
LAB.createMermaids = function (opts) {
  const { canvas, replay } = opts;
  const g = canvas.getContext('2d');
  const SCRIPTS = ['js/city/tree-layout.js', 'js/city/city-sprites.js', 'js/city/city-leisure-sprites.js', 'js/city/city-wildlife.js'];
  const FILES = {
    stations: 'art/city/city-empty-workstations.webp', wildlife: 'art/city/city-wildlife.webp',
    purpleA: 'art/city/purple-singing-a.webp', purpleB: 'art/city/purple-singing-b.webp',
    copper: 'art/city/leisure-copper.webp', teal: 'art/city/leisure-teal.webp', navy: 'art/city/leisure-navy.webp',
    fair: 'art/city/leisure-fair.webp', scribe: 'art/city/leisure-scribe.webp', pigment: 'art/city/leisure-pigment.webp',
    mosaic: 'art/city/leisure-mosaic.webp',
  };
  // work and swim sheets exist for the three mermaids the design members stand for
  const WORK = { purple: 'art/city/work-purple.webp', pigment: 'art/city/work-pigment.webp', navy: 'art/city/work-navy.webp' };
  const SWIM = { purple: 'art/city/swim-purple.webp', pigment: 'art/city/swim-pigment.webp', navy: 'art/city/swim-navy.webp' };
  const defs = [
    { key: 'purple', height: 130, base: .68, color: '#d7a4fa', cols: 2, rows: 4 },
    { key: 'copper', height: 132, base: .68, color: '#ffc9a3', cols: 2, rows: 4 },
    { key: 'teal', height: 128, base: .88, color: '#9ce8d7', cols: 4, rows: 2 },
    { key: 'navy', height: 120, base: .87, color: '#b7c5ff', cols: 2, rows: 4 },
    { key: 'fair', height: 145, base: .9, color: '#ffe4b4', cols: 4, rows: 2 },
    { key: 'scribe', height: 86, base: .9, color: '#f1b4d2', cols: 4, rows: 2 },
    { key: 'pigment', height: 145, base: .9, color: '#d4baff', cols: 4, rows: 2 },
    { key: 'mosaic', height: 150, base: .83, color: '#a6e7ed', cols: 2, rows: 4 },
  ];
  // face height in pixels of the source sheets, per mermaid in the order of defs
  const WORK_FACE = [79, 78, 50, 57, 58, 74, 73, 67], SWIM_FACE = [47, 40, 44, 39, 56, 68, 57, 53], LEISURE_FACE = [65, 80, 58, 72, 58, 70, 65, 70];
  // source sheet widths: the served sheets may be smaller (make_art.py), and faces scale with them
  const SOURCE_WIDTH = { purpleA: 1024, copper: 1024, teal: 1536, navy: 1536, fair: 1774, scribe: 1774, pigment: 1774, mosaic: 1536 };
  const WORK_SOURCE_WIDTH = { purple: 1024, pigment: 1774, navy: 1536 }, SWIM_SOURCE_WIDTH = { purple: 1024, pigment: 1774, navy: 1024 };
  const SURFACE = [1536, 140];   // where the manager's briefs come down and results go up
  const agentOf = Object.fromEntries(LAB.C.agents.filter(a => a.mermaid).map(a => [a.mermaid, a]));
  let W = 3072, H = 2048, FACE = 24, layout, background, props, wildlife, actors = [], ready = false, time = 0, hover = null, selected = null, lastT = replay.t;
  const view = { cx: 1536, cy: 1024, w: 3072, h: 2048, zoom: 1 };
  const vis = LAB.visibleWatcher(canvas);

  // ----- moving between rest and work: the same states as the study -----
  function route(points) { const lengths = [0]; for (let i = 1; i < points.length; i++) lengths.push(lengths.at(-1) + Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])); return { points, lengths, total: lengths.at(-1) }; }
  function pointAt(r, d) { d = Math.max(0, Math.min(r.total, d)); let i = 1; while (i < r.lengths.length - 1 && d > r.lengths[i]) i++; const a = r.points[i - 1], b = r.points[i], len = r.lengths[i] - r.lengths[i - 1], t = len ? (d - r.lengths[i - 1]) / len : 0; return { x: a[0] + (b[0] - a[0]) * t, y: a[1] + (b[1] - a[1]) * t, right: b[0] >= a[0] }; }
  function depart(a) { if (a.state !== 'work') return; a.state = 'swim'; a.distance = 0; a.changed = time; a.route = route([a.start, ...a.path, a.rest]); }
  function returnHome(a) { if (a.state === 'work' || a.state === 'return') return; const p = a.state === 'leisure' ? { x: a.rest[0], y: a.rest[1] } : pointAt(a.route, a.distance); a.route = route(a.state === 'leisure' ? [[p.x, p.y], ...a.path.slice().reverse(), a.start] : [[p.x, p.y], a.start]); a.distance = 0; a.state = 'return'; a.changed = time; }
  // the member's mode in the replay, read the same way the island reads it
  const modeOf = a => a.agent.spare || !a.workSheet ? 'rest' : replay.state(a.agent.id).mode;
  function reset() { for (const a of actors) { const m = modeOf(a); a.state = m === 'rest' ? 'leisure' : 'work'; a.changed = time - 1; a.distance = 0; } lastT = replay.t; }
  function advance(dt) {
    if (replay.t < lastT - .001) reset(); lastT = replay.t;
    for (const a of actors) {
      const m = modeOf(a);
      if (m === 'rest') { if (a.state === 'work') depart(a); else if (a.state === 'return') { const p = pointAt(a.route, a.distance); a.state = 'swim'; a.route = route([[p.x, p.y], a.rest]); a.distance = 0; } }
      else if (a.state === 'leisure' || a.state === 'swim') returnHome(a);
      if (a.state === 'swim' || a.state === 'return') {
        const rem = a.route.total - a.distance, v = Math.max(40, Math.min(320, a.distance * 2.4 + 40, rem * 2.4 + 40));
        a.distance = Math.min(a.route.total, a.distance + v * dt);
        if (a.distance >= a.route.total) { a.state = a.state === 'return' ? 'work' : 'leisure'; a.changed = time; }
      }
    }
  }

  // ----- drawing (world space) -----
  function sprite(sheet, i, x, y, scale, mirror = false, base = .5, alpha = 1) { const r = sheet.rects[i]; g.save(); g.globalAlpha *= alpha; g.translate(x, y); if (mirror) g.scale(-1, 1); g.drawImage(r.image || sheet.image, r.x, r.y, r.w, r.h, -r.w * scale / 2, -r.h * scale * base, r.w * scale, r.h * scale); g.restore(); }
  // the empty table cross-fades into the mermaid working at it
  function drawStation(a) {
    const working = a.state === 'work', blend = !a.workSheet ? 0 : working ? Math.min(1, (time - a.changed) / .5) : Math.max(0, 1 - (time - a.changed) / .5);
    if (blend < 1) { const r = props.rects[a.index], h = a.tableHeight * (a.key === 'teal' ? .57 : .43); sprite(props, a.index, a.home[0], a.home[1], h / r.h, false, 1, 1 - blend); }
    if (blend > 0) { const active = modeOf(a) === 'work', f = active ? Math.floor((time + a.index * .23) * 6) % 8 : 0; sprite(a.workSheet, f, a.home[0], a.home[1], a.height / a.workSheet.height, false, a.base, blend); }
  }
  function drawLeisure(a) {
    const frame = Math.floor((time + a.index * .31) * 5) % 8, scale = FACE / a.leisureFace;
    if (a.seat) { g.fillStyle = 'rgba(26,52,74,.25)'; g.beginPath(); g.ellipse(a.seat[0], a.seat[1], 24, 6, 0, 0, 7); g.fill(); }
    if (!a.water) { sprite(a.leisureSheet, frame, a.rest[0], a.rest[1], scale, false, .85); return; }
    const r = a.leisureSheet.rects[frame], wl = a.rest[1] - r.h * scale * .23;
    g.save(); g.beginPath(); g.rect(a.rest[0] - r.w * scale / 2 - 2, 0, r.w * scale + 4, wl); g.clip(); sprite(a.leisureSheet, frame, a.rest[0], a.rest[1], scale, false, .85); g.restore();
    g.save(); g.beginPath(); g.rect(a.rest[0] - r.w * scale / 2 - 2, wl, r.w * scale + 4, H - wl); g.clip(); sprite(a.leisureSheet, frame, a.rest[0], a.rest[1], scale, false, .85, .58); g.restore();
    g.save(); g.strokeStyle = 'rgba(195,255,255,.75)'; g.lineWidth = 2; for (let k = 0; k < 2; k++) { g.beginPath(); g.ellipse(a.rest[0], wl + 7 * k, 33 + k * 9 + Math.sin(time * 2 + a.index) * 3, 5 + k * 2, 0, 0, 7); g.stroke(); } g.restore();
  }
  function drawSwim(a, p) { sprite(a.swimSheet, Math.floor((time + a.index * .31) * 6) % 8, p.x, p.y, FACE / a.swimFace, !p.right, .5, Math.min(1, (time - a.changed) / .4)); }
  function posOf(a) {
    if (a.state === 'work') return { x: a.home[0], y: a.home[1], top: a.home[1] - a.height * a.base, foot: a.home[1] + a.height * (1 - a.base) * .3 };
    if (a.state === 'leisure') return { x: a.rest[0], y: a.rest[1], top: a.rest[1] - 120, foot: a.rest[1] + 10 };
    const p = pointAt(a.route, a.distance); return { x: p.x, y: p.y, top: p.y - 60, foot: p.y + 30, right: p.right };
  }
  function camera(w, h) { const s = Math.min(w / view.w, h / view.h) * view.zoom * (w < 640 ? 1.3 : 1); return { s, ox: w / 2 - view.cx * s, oy: h / 2 - view.cy * s }; }
  let cam = { s: 1, ox: 0, oy: 0 }, size = { w: 1, h: 1, dpr: 1 }, staticLayer, staticKey = '';
  const toScreen = (x, y) => [cam.ox + x * cam.s, cam.oy + y * cam.s];
  function buildStatic() {
    const key = [canvas.width, canvas.height, cam.s.toFixed(4), cam.ox.toFixed(1), cam.oy.toFixed(1)].join(); if (key === staticKey) return; staticKey = key;
    staticLayer = staticLayer || document.createElement('canvas'); staticLayer.width = canvas.width; staticLayer.height = canvas.height;
    const q = staticLayer.getContext('2d'); q.setTransform(1, 0, 0, 1, 0, 0); q.fillStyle = opts.deep || '#071b24'; q.fillRect(0, 0, canvas.width, canvas.height);
    q.setTransform(cam.s * size.dpr, 0, 0, cam.s * size.dpr, cam.ox * size.dpr, cam.oy * size.dpr); q.imageSmoothingQuality = 'high'; q.drawImage(background, 0, 0, W, H);
  }
  function draw() {
    size = LAB.fitCanvas(canvas); cam = camera(size.w, size.h); buildStatic();
    g.setTransform(1, 0, 0, 1, 0, 0); g.drawImage(staticLayer, 0, 0);
    g.setTransform(cam.s * size.dpr, 0, 0, cam.s * size.dpr, cam.ox * size.dpr, cam.oy * size.dpr);
    if (wildlife) wildlife.drawFish(g, time);
    const q = [];
    for (const a of actors) {
      q.push({ d: a.home[1], f: () => drawStation(a) });
      if (a.state !== 'work') { const p = posOf(a); q.push({ d: p.y + 12, f: () => a.state === 'leisure' ? drawLeisure(a) : drawSwim(a, p) }); }
    }
    q.sort((x, y) => x.d - y.d).forEach(o => o.f());
    if (wildlife) { wildlife.drawCrab(g, time); window.drawCityMusic && window.drawCityMusic(g, actors, time, FACE); }
    for (let i = 0; i < 26; i++) { const x = (i * 263 + Math.sin(time * .18 + i) * 7) % W, y = H - ((time * 9 + i * 97) % H); g.strokeStyle = 'rgba(213,248,255,.18)'; g.lineWidth = 1.2; g.beginPath(); g.arc(x, y, 2 + i % 3, 0, 7); g.stroke(); }
    // screen space: hand-offs, marks, selection and names
    g.setTransform(size.dpr, 0, 0, size.dpr, 0, 0);
    for (const h of replay.handoffs()) {
      // a pearl drifts from the giver to the receiver; the manager is up at the surface
      const { from, to } = h.e; if (LAB.byId[from]?.dept !== 'design' && LAB.byId[to]?.dept !== 'design') continue;
      const A = actorOf(from), B = actorOf(to);
      const pa = A ? toScreen(...(A.state === 'work' ? [A.home[0], A.home[1] - 60] : [posOf(A).x, posOf(A).y])) : toScreen(...SURFACE);
      const pb = B ? toScreen(B.home[0], B.home[1] - 60) : toScreen(...SURFACE);
      const k = Math.min(1, h.p * 1.25), e = k * k * (3 - 2 * k), mx = (pa[0] + pb[0]) / 2, my = Math.min(pa[1], pb[1]) - 60;
      const x = (1 - e) ** 2 * pa[0] + 2 * (1 - e) * e * mx + e * e * pb[0], y = (1 - e) ** 2 * pa[1] + 2 * (1 - e) * e * my + e * e * pb[1];
      g.save(); g.globalAlpha = .35; g.strokeStyle = '#cfeff4'; g.setLineDash([2, 6]); g.lineWidth = 1.4; g.beginPath(); g.moveTo(...pa); g.quadraticCurveTo(mx, my, ...pb); g.stroke(); g.restore();
      if (k < 1) LAB.drawPearl(g, x, y, time, LAB.T(from === 'manager' ? 'parcelBrief' : 'parcelResult'), true);
    }
    for (const a of actors) {
      const p = posOf(a), [hx, hy] = toScreen(p.x, p.top), [fx, fy] = toScreen(p.x, p.foot); a.screen = { x: hx, y: hy, fx, fy };
      if (a.agent.id === selected || a.agent.id === opts.highlight?.()) { g.strokeStyle = '#f3e6c8'; g.lineWidth = 2; g.beginPath(); g.ellipse(fx, fy, 24, 7, 0, 0, 7); g.stroke(); }
      if (!a.agent.spare && a.state === 'work') LAB.drawMark(g, replay.state(a.agent.id).mode, hx, hy, time, { showWork: opts.showWork });
      if (a.agent.id === hover || a.agent.id === selected) LAB.drawLabel(g, LAB.label(a.agent.id), fx, fy + 14, { line: LAB.COLORS[modeOf(a)] });
    }
  }
  const actorOf = id => actors.find(a => a.agent.id === id);

  // ----- input -----
  function pick(cx, cy) { let best = null; for (const a of actors) { if (!a.screen) continue; const d = Math.hypot(cx - a.screen.x, cy - (a.screen.y + a.screen.fy) / 2), r = Math.max(26, Math.abs(a.screen.fy - a.screen.y) / 2 + 8); if (d < r && (!best || d < best.d)) best = { id: a.agent.id, d }; } return best && best.id; }
  const local = e => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  canvas.addEventListener('pointermove', e => { const h = pick(...local(e)); if (h !== hover) { hover = h; canvas.style.cursor = h ? 'pointer' : ''; opts.onHover && opts.onHover(h); } });
  canvas.addEventListener('pointerleave', () => { hover = null; opts.onHover && opts.onHover(null); });
  canvas.addEventListener('pointerup', e => { const id = pick(...local(e)); if (id) { selected = id; opts.onPick && opts.onPick(id); } });

  // ----- boot: loaded the first time the tab is opened, only the art each mermaid needs -----
  const readyP = (async () => {
    for (const s of SCRIPTS) await LAB.loadScript(s);
    layout = window.cityLayout; [W, H] = layout.world; FACE = layout.faceSize; view.w = W; view.h = H;
    Object.assign(view, { cx: W / 2, cy: H * .52, zoom: 1.12 });   // trims empty sea at the edges
    for (const d of defs) Object.assign(d, layout.stations[d.key] || {});
    const im = {}, busy = d => agentOf[d.key] && !agentOf[d.key].spare && WORK[d.key];
    const wanted = [['bg', layout.background], ...Object.entries(FILES)];
    for (const d of defs) if (busy(d)) wanted.push(['work-' + d.key, WORK[d.key]], ['swim-' + d.key, SWIM[d.key]]);
    await Promise.all(wanted.map(([k, f]) => LAB.loadImage(f).then(x => { im[k] = x; })));
    actors = defs.map((d, index) => {
      let leisureSheet;
      if (d.key === 'purple') { const sh = [im.purpleA, im.purpleB].map(x => cityLeisureSheet(x, 2, 2)); leisureSheet = { rects: sh.flatMap(s => s.rects.map(r => ({ ...r, image: s.image }))), width: Math.max(...sh.map(s => s.width)), height: Math.max(...sh.map(s => s.height)) }; }
      else leisureSheet = cityLeisureSheet(im[d.key], 4, 2);
      const k = d.key === 'purple' ? im.purpleA.naturalWidth / SOURCE_WIDTH.purpleA : im[d.key].naturalWidth / SOURCE_WIDTH[d.key];
      const work = im['work-' + d.key], swim = im['swim-' + d.key];
      const workSheet = work ? citySheet(work, 4, 2) : null, swimSheet = swim ? citySheet(swim, d.cols, d.rows) : null;
      const workFace = work ? WORK_FACE[index] * work.naturalWidth / WORK_SOURCE_WIDTH[d.key] : 0;
      const height = workSheet ? workSheet.height * FACE / workFace : d.height;
      const start = [d.home[0], d.home[1] - height * d.base + height * .3];
      return {
        ...d, agent: agentOf[d.key], index, tableHeight: d.height, height, workSheet, swimSheet, start, route: route([start, start]), distance: 0, state: 'leisure', changed: -1,
        swimFace: swim ? SWIM_FACE[index] * swim.naturalWidth / SWIM_SOURCE_WIDTH[d.key] : 0, leisureFace: LEISURE_FACE[index] * k, leisureSheet,
      };
    });
    background = im.bg; props = citySheet(im.stations, 4, 2); wildlife = createCityWildlife(citySheet(im.wildlife, 2, 2), W, H);
    reset(); ready = true; opts.onReady && opts.onReady();
  })();
  readyP.catch(e => { console.error(e); opts.onError && opts.onError(e); });
  replay.on(m => { if (ready && m.type === 'seek') reset(); });
  // the city stands still while hidden, and while paused when the visitor asked for less motion
  LAB.loop(dt => { if (!ready) return; if (!(LAB.calm && replay.paused)) { time += dt; wildlife && wildlife.tick(dt); } advance(dt); if (vis.on && !canvas.hidden) draw(); });

  return {
    ready: readyP, view,
    select(id) { selected = id; }, clearSelection() { selected = null; },
    screenPos(id) { const a = actorOf(id); return a && a.screen ? { ...a.screen } : null; },
    has: id => !!actorOf(id),
    status: () => actors.map(a => ({ id: a.agent.id, key: a.key, state: a.state, mode: modeOf(a), working: !!a.workSheet })),
  };
};
