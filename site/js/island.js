// Pirate Island as the Build department. Adapted from the island study (walkable sand grid,
// sprite sheets, camp seats). World units = pixels of the 1536x1024 island art.
LAB.createIsland = function (opts) {
  const { canvas, replay } = opts;
  const SOURCE_META = window.ISLAND_META;
  let META = {}, K = {};                        // frame bounds scaled to the sheets as served (see make_art.py)
  const g = canvas.getContext('2d');
  const LS = 2900 / 1536;                       // island study screen scale; divide its sizes by this
  const WALK_H = 124.8 / LS, REST_H = 96 / LS;
  const ANCHOR = { porter: 230, cook: 173, fisher: 178, judge: 193, porter2: 207, porter3: 204, scout: 218, pack: 172, scale: 168 };
  const DROP = { porter: 29, porter2: 24, porter3: 24, cook: 22, fisher: 18, judge: 25, scout: 25, pack: 25, scale: 24 };
  const campSeats = [[675, 507], [713, 463], [762, 447], [825, 455], [868, 483], [901, 510], [865, 550], [816, 579], [765, 567], [718, 550]];
  const seatSurfaces = [[675, 501], [708, 466], [763, 440], [822, 450], [871, 467], [905, 505], [870, 543], [817, 572], [767, 558], [714, 543]];
  const obstacles = [[220, 410, 395, 560], [965, 215, 1160, 345], [1090, 580, 1310, 725], [440, 125, 610, 240], [690, 55, 1030, 195]];
  const sites = { store: [530, 530], cook: [780, 718], pack: [1020, 500], scale: [1040, 347], appraiser: [1204, 492], treasure: [610, 295], harbour: [370, 700], fisher: [1412, 844] };
  const props = [['appraiser', 0, 130], ['treasure', 1, 165], ['cook', 2, 125], ['pack', 3, 130], ['scale', 4, 125], ['fisher', 5, 70], ['harbour', 6, 145], ['store', 7, 140]];
  const agents = LAB.C.agents.filter(a => a.dept === 'build' && a.sprite);
  const images = {}, frames = {};
  let landPixels, landArt, grid, ready = false, time = 0, hover = null, selected = null, lastT = replay.t;
  const view = { x: 0, y: 0, w: 1536, h: 1024, zoom: 1.25, cx: 890, cy: 545 };   // framed on the stations and the camp
  const vis = LAB.visibleWatcher(canvas);
  const porterLog = [];

  // ----- the art this world draws, and nothing else -----
  const FILES = {
    land: 'art/island/land.webp', props: 'art/island/workstations.webp',
    scout: 'art/island/scout.webp', cook: 'art/island/cook.webp', 'fisher-smooth': 'art/island/fisher-smooth.webp',
    judge: 'art/island/judge.webp', scale: 'art/island/scale.webp', pack: 'art/island/pack.webp',
    'walk-porter': 'art/island/walk-porter.webp', 'walk-porter2': 'art/island/walk-porter2.webp', 'walk-porter3': 'art/island/walk-porter3.webp',
    'walk-cook': 'art/island/walk-cook.webp', 'walk-fisher': 'art/island/walk-fisher.webp', 'walk-judge': 'art/island/walk-judge.webp',
    'walk-scout': 'art/island/walk-scout.webp', 'walk-pack': 'art/island/walk-pack.webp', 'walk-scale': 'art/island/walk-scale.webp',
    'rest-porter': 'art/island/rest-porter.webp', 'rest-porter2': 'art/island/rest-porter2.webp', 'rest-porter3': 'art/island/rest-porter3.webp',
    'rest-cook': 'art/island/rest-cook.webp', 'rest-fisher': 'art/island/rest-fisher.webp', 'rest-judge': 'art/island/rest-judge.webp',
    'rest-scout': 'art/island/rest-scout.webp', 'rest-pack': 'art/island/rest-pack.webp', 'rest-scale': 'art/island/rest-scale.webp',
  };

  function isolateFigure(data, w, h) {
    const seen = new Uint8Array(w * h); let best = [];
    for (let id = 0; id < seen.length; id++) {
      if (seen[id] || data[id * 4 + 3] < 40) continue; const q = [id]; seen[id] = 1;
      for (let k = 0; k < q.length; k++) { const p = q[k]; for (const d of [-w, w, -1, 1]) { const n = p + d; if (n >= 0 && n < seen.length && !seen[n] && Math.abs(n % w - p % w) <= 1 && data[n * 4 + 3] >= 40) { seen[n] = 1; q.push(n); } } }
      if (q.length > best.length) best = q;
    }
    const keep = new Uint8Array(w * h); for (const id of best) keep[id] = 1; for (let id = 0; id < keep.length; id++) if (!keep[id]) data[id * 4 + 3] = 0;
  }
  function scaleMeta(key) {
    const m = SOURCE_META[key], k = K[key] = m ? images[key].width / m.size[0] : 1, mul = v => v * k;
    META[key] = m && { ...m, size: m.size.map(mul), bounds: m.bounds && m.bounds.map(b => b && b.map(mul)), root: m.root && m.root.map(mul) };
  }
  function decodeFrames(key) {
    const img = images[key], cw = img.width / 4, ch = img.height / 2; frames[key] = [];
    for (let i = 0; i < 8; i++) {
      const x0 = Math.round(i % 4 * cw), x1 = Math.round((i % 4 + 1) * cw), y0 = Math.round(Math.floor(i / 4) * ch), y1 = Math.round((Math.floor(i / 4) + 1) * ch);
      const c = document.createElement('canvas'); c.width = x1 - x0; c.height = y1 - y0; const q = c.getContext('2d', { willReadFrequently: true });
      q.drawImage(img, x0, y0, c.width, c.height, 0, 0, c.width, c.height);
      const d = q.getImageData(0, 0, c.width, c.height); for (let p = 3; p < d.data.length; p += 4) if (d.data[p] < 22) d.data[p] = 0;
      if (key.startsWith('rest-') || key.startsWith('walk-')) isolateFigure(d.data, c.width, c.height);
      q.putImageData(d, 0, 0); frames[key].push(c);
    }
  }

  // ----- walkable sand grid (from the island study) -----
  function sand(x, y) {
    x = Math.round(x); y = Math.round(y);
    if (x < 0 || x >= 1536 || y < 0 || y >= 1024 || obstacles.some(([l, t, r, b]) => x >= l && x <= r && y >= t && y <= b)) return false;
    const d = landPixels; if (campSeats.some(p => Math.hypot(p[0] - x, p[1] - y) < 18)) return true; let votes = 0;
    for (const dy of [-2, 0, 2]) for (const dx of [-2, 0, 2]) { const i = ((y + dy) * 1536 + x + dx) * 4; if (d[i + 3] > 180 && d[i] > 125 && d[i + 1] > 90 && d[i] - d[i + 1] > 8 && d[i + 1] - d[i + 2] > 8) votes++; }
    return votes >= 4;
  }
  const safeFoot = (x, y) => sand(x, y) || [[-2, 0], [2, 0], [0, -2], [0, 2]].some(([dx, dy]) => sand(x + dx, y + dy));
  function makeGrid() {
    const n = 192, m = 128; grid = { n, m, data: new Uint8Array(n * m) };
    for (let y = 0; y < m; y++) for (let x = 0; x < n; x++) { const px = x * 8 + 4, py = y * 8 + 4; grid.data[y * n + x] = [[-4, 0], [4, 0], [0, -4], [0, 4], [0, 0]].every(([a, b]) => sand(px + a, py + b)) ? 1 : 0; }
    const seen = new Uint8Array(grid.data.length); let largest = [];
    for (let a = 0; a < seen.length; a++) {
      if (seen[a] || !grid.data[a]) continue; const q = [a]; seen[a] = 1;
      for (let k = 0; k < q.length; k++) { const id = q[k]; for (const d of [-n, n, -1, 1]) { const j = id + d; if (j >= 0 && j < seen.length && !seen[j] && grid.data[j] && Math.abs(j % n - id % n) <= 1) { seen[j] = 1; q.push(j); } } }
      if (q.length > largest.length) largest = q;
    }
    grid.data.fill(0); for (const id of largest) grid.data[id] = 1;
  }
  function nearest([x, y]) {
    let best = Infinity, node = -1;
    for (let j = Math.max(0, Math.floor(y / 8) - 14); j < Math.min(grid.m, Math.floor(y / 8) + 15); j++)
      for (let i = Math.max(0, Math.floor(x / 8) - 14); i < Math.min(grid.n, Math.floor(x / 8) + 15); i++) { const id = j * grid.n + i; if (!grid.data[id]) continue; const d = (i * 8 + 4 - x) ** 2 + (j * 8 + 4 - y) ** 2; if (d < best) { best = d; node = id; } }
    if (node < 0) throw Error('No sand near ' + x + ',' + y); return node;
  }
  function walkEdge(a, b) { const ax = a % grid.n * 8 + 4, ay = Math.floor(a / grid.n) * 8 + 4, bx = b % grid.n * 8 + 4, by = Math.floor(b / grid.n) * 8 + 4; for (let i = 1; i < 8; i++) if (!safeFoot(ax + (bx - ax) * i / 8, ay + (by - ay) * i / 8)) return false; return true; }
  const routeCache = new Map();
  function route(A, B) {
    const start = nearest(A), end = nearest(B), key = start + ':' + end;
    let pts = routeCache.get(key);
    if (!pts) {
      const n = grid.n, size = grid.data.length, dist = new Float64Array(size).fill(Infinity), prev = new Int32Array(size).fill(-1), open = [start], closed = new Uint8Array(size);
      const h = id => Math.abs(id % n - end % n) + Math.abs(Math.floor(id / n) - Math.floor(end / n)); dist[start] = 0;
      while (open.length) {
        let bi = 0; for (let i = 1; i < open.length; i++) if (dist[open[i]] + h(open[i]) < dist[open[bi]] + h(open[bi])) bi = i;
        const id = open.splice(bi, 1)[0]; if (id === end) break; if (closed[id]) continue; closed[id] = 1;
        for (const delta of [-n, n, -1, 1]) { const j = id + delta; if (j < 0 || j >= size || !grid.data[j] || closed[j] || Math.abs(j % n - id % n) > 1 || !walkEdge(id, j)) continue; const d = dist[id] + 1; if (d < dist[j]) { dist[j] = d; prev[j] = id; open.push(j); } }
      }
      pts = []; let id = end; while (id !== -1) { pts.push([id % n * 8 + 4, Math.floor(id / n) * 8 + 4]); if (id === start) break; id = prev[id]; }
      pts.reverse(); routeCache.set(key, pts);
    }
    return [...pts.map(p => [...p]), [...B]];
  }

  // ----- people -----
  const people = agents.map(a => ({ a, key: a.sprite, seat: a.seat, p: [...campSeats[a.seat]], path: [], target: 'rest', moving: false, right: true, distance: 0, job: null, jobs: [], carrying: null }));
  const P = Object.fromEntries(people.map(o => [o.a.id, o]));
  // the manager works from headquarters: its briefs leave from the harbour and results return there
  const pointOf = id => { const a = LAB.byId[id]; return a && a.dept === 'build' && a.site ? sites[a.site] : sites.harbour; };
  function setTarget(o, target, point) { if (o.target === target) return; o.target = target; o.path = route(o.p, point); }
  function stepAlong(o, speed, dt) {
    let left = speed * dt; o.moving = false;
    while (left > 1e-6 && o.path.length) {
      const d = o.path[0], dx = d[0] - o.p[0], dy = d[1] - o.p[1], len = Math.hypot(dx, dy);
      if (len < 1e-6) { o.path.shift(); continue; }
      const s = Math.min(left, len); o.p[0] += dx / len * s; o.p[1] += dy / len * s; o.distance += s; if (Math.abs(dx) > .01) o.right = dx > 0; o.moving = true; left -= s; if (s === len) o.path.shift();
    }
  }
  function assignHandoff(e) {
    const fromIn = LAB.byId[e.from]?.dept === 'build', toIn = LAB.byId[e.to]?.dept === 'build';
    if (!fromIn && !toIn) return;
    const porters = people.filter(o => o.a.porter).sort((x, y) => (x.job ? 1 + x.jobs.length : x.jobs.length) - (y.job ? 1 + y.jobs.length : y.jobs.length));
    porters[0].jobs.push({ e, item: LAB.T(e.from === 'manager' ? 'parcelBrief' : 'parcelResult'), from: pointOf(e.from), to: pointOf(e.to) });
  }
  const LEAD = 4;      // a porter sets off this many seconds before a hand-off, so it is there on time
  const LATE = 4;      // a hand-off seen this late (a live log, or a seek) is still carried
  let assigned = new Set();
  function reset(snap) {
    porterLog.length = 0; assigned = new Set();
    for (const o of people) {
      o.job = null; o.jobs = []; o.carrying = null; o.path = []; o.moving = false;
      const m = o.a.porter ? 'rest' : replay.state(o.a.id).mode;
      o.target = null;
      o.p = snap && m !== 'rest' && o.a.site ? [...sites[o.a.site]] : [...campSeats[o.seat]];
    }
    lastT = replay.t;
  }
  function advance(dt) {
    const t = replay.t;
    if (t < lastT - .001) reset(replay.t > 1);
    for (const e of replay.events()) {
      if (e.kind !== 'handoff' || assigned.has(e.i) || e.t - LEAD > t) continue;
      assigned.add(e.i); if (t < e.t + LATE) assignHandoff(e);
    }
    lastT = t;
    for (const o of people) {
      if (o.a.porter) {
        if (!o.job && o.jobs.length) { o.job = o.jobs.shift(); o.job.leg = 0; o.target = 'pickup'; o.path = route(o.p, o.job.from); }
        if (o.job) {
          stepAlong(o, o.job.leg ? 185 : 200, dt);
          if (!o.path.length && (o.job.leg === 1 || replay.t >= o.job.e.t)) {
            if (o.job.leg === 0) { o.job.leg = 1; o.carrying = o.job.item; o.target = 'drop'; o.path = route(o.p, o.job.to); porterLog.push({ porter: o.a.id, t: replay.t, from: o.job.e.from, to: o.job.e.to, item: o.job.item }); }
            else { o.carrying = null; o.job = null; o.target = 'x'; }
          }
        } else { setTarget(o, 'rest', campSeats[o.seat]); stepAlong(o, 90, dt); }
        continue;
      }
      const m = replay.state(o.a.id).mode;
      if (m === 'rest') setTarget(o, 'rest', campSeats[o.seat]); else setTarget(o, 'site', sites[o.a.site]);
      stepAlong(o, 85, dt);
    }
  }

  // ----- drawing -----
  function camera(w, h) {
    const zoom = view.zoom * (w < 640 ? 1.35 : 1);
    const s = Math.min(w / view.w, h / view.h) * zoom; return { s, ox: w / 2 - view.cx * s, oy: h / 2 - view.cy * s };
  }
  let cam = { s: 1, ox: 0, oy: 0 }, size = { w: 1, h: 1, dpr: 1 }, staticLayer = null, staticKey = '';
  const toScreen = (x, y) => [cam.ox + x * cam.s, cam.oy + y * cam.s];
  function buildStatic() {
    const key = [canvas.width, canvas.height, cam.s.toFixed(4), cam.ox.toFixed(1), cam.oy.toFixed(1)].join();
    if (key === staticKey) return; staticKey = key;
    staticLayer = staticLayer || document.createElement('canvas'); staticLayer.width = canvas.width; staticLayer.height = canvas.height;
    const q = staticLayer.getContext('2d'); q.setTransform(1, 0, 0, 1, 0, 0);
    q.fillStyle = opts.sea || '#0e2a31'; q.fillRect(0, 0, canvas.width, canvas.height);
    q.setTransform(cam.s * size.dpr, 0, 0, cam.s * size.dpr, cam.ox * size.dpr, cam.oy * size.dpr);
    q.strokeStyle = opts.seaLine || 'rgba(160,215,225,.08)'; q.lineWidth = 1.4 / cam.s;
    for (let y = -600; y < 1700; y += 46) { q.beginPath(); for (let x = -900; x < 2500; x += 24) { const yy = y + Math.sin(x * .012 + y) * 5; x === -900 ? q.moveTo(x, yy) : q.lineTo(x, yy); } q.stroke(); }
    q.imageSmoothingQuality = 'high'; q.drawImage(landArt, 0, 0, 1536, 1024);
    for (const [k, i, sz] of props) { const art = propArt(i), [x, y] = sites[k], side = k === 'fisher' ? -45 / LS : 28 / LS, s = sz / LS; q.drawImage(art, x + side - s / 2, y + 15 / LS - s * 4 / 3, s, s * 4 / 3); }
  }
  const propCache = {};
  function propArt(i) {
    if (propCache[i]) return propCache[i];
    const art = document.createElement('canvas'); art.width = 384; art.height = 512; const q = art.getContext('2d', { willReadFrequently: true });
    const cw = images.props.width / 4, ch = images.props.height / 2;
    q.drawImage(images.props, i % 4 * cw, Math.floor(i / 4) * ch, cw, ch, 0, 0, 384, 512);
    const d = q.getImageData(0, 0, 384, 512); for (let k = 3; k < d.data.length; k += 4) d.data[k] = d.data[k] < 200 ? 0 : Math.min(255, (d.data[k] - 200) * 5); q.putImageData(d, 0, 0);
    return propCache[i] = art;
  }
  let beachEdges;
  function beachWaves() {
    if (!beachEdges) { beachEdges = []; for (const [s0, e0] of [[120, 360], [670, 970], [1220, 1470]]) { const edge = []; for (let x = s0; x <= e0; x += 18) { let y = 1023; while (y > 300 && landPixels[(y * 1536 + x) * 4 + 3] < 220) y--; edge.push([x, y]); } beachEdges.push(edge); } }
    g.save(); g.lineCap = 'round';
    for (let j = 0; j < beachEdges.length; j++) for (let k = 0; k < 2; k++) {
      const ph = (time * .16 + j * .23 + k * .5) % 1, off = (1 - ph) * 31 + 3; g.strokeStyle = `rgba(230,248,252,${Math.sin(ph * Math.PI) * .42})`; g.lineWidth = 1.9;
      g.beginPath(); beachEdges[j].forEach(([x, y], i) => { const yy = y + off + Math.sin(x * .022 + time * .4) * 2; i ? g.lineTo(x, yy) : g.moveTo(x, yy); }); g.stroke();
    }
    g.restore();
  }
  function camp() {
    g.save(); g.translate(785, 520); g.scale(.69, .69);
    const glow = g.createRadialGradient(0, 0, 5, 0, 0, 65); glow.addColorStop(0, '#ffb64d48'); glow.addColorStop(1, '#ffb64d00'); g.fillStyle = glow; g.fillRect(-65, -65, 130, 130);
    for (let k = 0; k < 4; k++) { const h = 30 + Math.sin(time * 3 + k) * 5; g.fillStyle = ['#d75d28', '#ed8735', '#ffbd55', '#ffe392'][k]; g.beginPath(); g.moveTo(-17 + k * 6, 0); g.bezierCurveTo(-22 + k * 6, -15, Math.sin(time * 2 + k) * 6, -h, k * 5, -42 - k * 3); g.quadraticCurveTo(24 - k * 4, -10, 12 - k * 3, 0); g.fill(); }
    g.restore();
  }
  function sheetMax(key) { const m = META[key]; return m && m.bounds ? Math.max(...m.bounds.map(b => b ? b[3] - b[1] : 400)) : 400; }
  function drawWork(key, x, y, phase, active) {
    const fs = frames[key], meta = META[key], i = active ? Math.floor(phase * (key === 'fisher-smooth' ? 4 : 8)) % 8 : 0, f = fs[i];
    const bounds = meta.bounds && meta.bounds[i], s = WALK_H / sheetMax(key);
    const foot = key === 'fisher-smooth' ? meta.root[1] : bounds ? Math.min(bounds[3], f.height - 4 * K[key]) : f.height - 8 * K[key];
    const anchor = (ANCHOR[key] || (key === 'fisher-smooth' ? 160 : f.width / 2 / K[key])) * K[key];
    g.drawImage(f, x - anchor * s, y - foot * s, f.width * s, f.height * s);
  }
  function drawAtlas(key, x, y, phase, distance, mirror, height) {
    const fs = frames[key], meta = META[key], walk = key.startsWith('walk-');
    const i = walk ? Math.floor(distance * .15) % 8 : Math.floor(phase * (key === 'rest-fisher' ? .65 : key === 'rest-judge' ? 1 : 1.7)) % 8;
    const s = height / sheetMax(key), root = walk ? meta.root : [meta.root[0], meta.bounds[i][3]];
    g.save(); g.translate(x, y - (walk ? Math.abs(Math.sin(distance * .06)) * 1.2 : 0)); if (mirror) g.scale(-1, 1);
    g.drawImage(fs[i], -root[0] * s, -root[1] * s, fs[i].width * s, fs[i].height * s); g.restore();
  }
  function seated(o) { const p = seatSurfaces[o.seat]; return [p[0], p[1] + DROP[o.key] / LS]; }
  function placeOf(o) {
    if (o.moving) return { mode: 'walk', p: o.p };
    const atRest = o.target === 'rest' || o.target === 'x';
    return atRest ? { mode: 'rest', p: seated(o) } : { mode: 'still', p: o.p };
  }
  function draw() {
    size = LAB.fitCanvas(canvas); cam = camera(size.w, size.h); buildStatic();
    g.setTransform(1, 0, 0, 1, 0, 0); g.drawImage(staticLayer, 0, 0);
    g.setTransform(cam.s * size.dpr, 0, 0, cam.s * size.dpr, cam.ox * size.dpr, cam.oy * size.dpr);
    beachWaves(); camp();
    const list = people.map(o => ({ o, ...placeOf(o) })).sort((a, b) => a.p[1] - b.p[1]);
    for (const d of list) {
      const { o, p } = d;
      g.fillStyle = 'rgba(20,45,40,.25)'; g.beginPath(); g.ellipse(p[0], p[1] - 1, 9, 3.2, 0, 0, 7); g.fill();
      if (d.mode === 'walk') drawAtlas('walk-' + o.key, p[0], p[1], time, o.distance, !o.right, WALK_H);
      else if (d.mode === 'rest') drawAtlas('rest-' + o.key, p[0], p[1], time + o.seat * .31, 0, o.seat < 5, REST_H);
      else if (o.a.porter) drawAtlas('walk-' + o.key, p[0], p[1], time, 0, !o.right, WALK_H);
      else { const m = replay.state(o.a.id).mode; drawWork(o.key === 'fisher' ? 'fisher-smooth' : o.key, p[0], p[1], time + o.seat * .1, m === 'work'); }
      d.head = [p[0], p[1] - (d.mode === 'rest' ? REST_H * .9 : WALK_H)];
    }
    // screen-space overlay: selection, marks, parcels, names
    g.setTransform(size.dpr, 0, 0, size.dpr, 0, 0);
    for (const d of list) {
      const { o } = d, [hx, hy] = toScreen(...d.head), [fx, fy] = toScreen(...d.p);
      o.screen = { x: hx, y: hy, fx, fy };
      if (o.a.id === selected || o.a.id === opts.highlight?.()) { g.strokeStyle = '#f3e6c8'; g.lineWidth = 2; g.beginPath(); g.ellipse(fx, fy, 22, 7, 0, 0, 7); g.stroke(); }
      if (o.a.porter) { if (o.carrying) LAB.drawParcel(g, hx, hy - 6, time, o.carrying, true); }
      else if (!o.moving) { const st = replay.state(o.a.id); LAB.drawMark(g, st.mode, hx, hy, time, { showWork: opts.showWork }); }
      if (o.a.id === hover || o.a.id === selected) LAB.drawLabel(g, LAB.label(o.a.id), fx, fy + 16, { line: LAB.COLORS[replay.state(o.a.id).mode] });
    }
  }

  // ----- input -----
  function pick(cx, cy) {
    let best = null;
    for (const o of people) { if (!o.screen) continue; const d = Math.hypot(cx - o.screen.fx, cy - (o.screen.fy + o.screen.y) / 2); const r = Math.abs(o.screen.fy - o.screen.y) / 2 + 10; if (d < Math.max(34, r) && d < (best?.d ?? 1e9)) best = { id: o.a.id, d }; }
    return best && best.d < 60 ? best.id : null;
  }
  const local = e => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  canvas.addEventListener('pointermove', e => {
    const h = pick(...local(e)); if (h !== hover) { hover = h; canvas.style.cursor = h ? 'pointer' : ''; opts.onHover && opts.onHover(h); }
  });
  canvas.addEventListener('pointerleave', () => { hover = null; opts.onHover && opts.onHover(null); });
  canvas.addEventListener('pointerup', e => { const id = pick(...local(e)); if (id) { selected = id; opts.onPick && opts.onPick(id); } });

  // ----- boot -----
  const readyP = Promise.all(Object.entries(FILES).map(([k, f]) => LAB.loadImage(f).then(im => { images[k] = im; }))).then(() => {
    const art = document.createElement('canvas'); art.width = 1536; art.height = 1024; const q = art.getContext('2d', { willReadFrequently: true });
    q.drawImage(images.land, 0, 0, 1536, 1024); landPixels = q.getImageData(0, 0, 1536, 1024).data;
    for (let i = 3; i < landPixels.length; i += 4) landPixels[i] = landPixels[i] < 200 ? 0 : Math.min(255, (landPixels[i] - 200) * 5);
    const clean = q.getImageData(0, 0, 1536, 1024); clean.data.set(landPixels); q.putImageData(clean, 0, 0); landArt = art;
    makeGrid();
    for (const k of Object.keys(sites)) { const id = nearest(sites[k]); sites[k] = [id % grid.n * 8 + 4, Math.floor(id / grid.n) * 8 + 4]; }
    for (const k of Object.keys(images)) if (k !== 'land' && k !== 'props') { scaleMeta(k); decodeFrames(k); }
    reset(replay.t > 1); ready = true; replay.hold--;
    opts.onReady && opts.onReady();
  });
  replay.hold++;
  readyP.catch(e => { console.error(e); opts.onError && opts.onError(e); });
  replay.on(m => { if (ready && m.type === 'seek') reset(true); });
  // the world stands still while hidden, and while paused when the visitor asked for less motion
  LAB.loop(dt => { if (!ready) return; if (!(LAB.calm && replay.paused)) time += dt; advance(dt); if (vis.on && !canvas.hidden) draw(); });

  return {
    ready: readyP, view,
    select(id) { selected = id; }, clearSelection() { selected = null; },
    screenPos(id) { const o = P[id]; return o && o.screen ? { x: o.screen.x, y: o.screen.y, fx: o.screen.fx, fy: o.screen.fy } : null; },
    has: id => !!P[id], porterLog: () => porterLog,
    status: () => people.map(o => ({ id: o.a.id, p: o.p.map(Math.round), moving: o.moving, target: o.target, carrying: o.carrying, queued: o.jobs.length, onSand: safeFoot(...o.p) })),
  };
};
