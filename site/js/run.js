// Loads ONE run log (JSONL, the format of company_log.py), checks every line, and turns it into the
// model the page draws: agents, departments, events. A bad line is skipped and reported, never
// fatal. In live mode the same log is fetched again every 1.5 s and new lines are appended.
window.RUN = (() => {
  const KINDS = new Set(['state', 'handoff', 'request', 'decision']);
  const STATES = new Set(['idle', 'queued', 'working', 'waiting', 'stopping', 'done', 'failed', 'cancelled']);
  const NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/, TASK = /^[A-Za-z0-9_-]{1,80}$/, SHA = /^[0-9a-f]{64}$/;
  const TEXT_LIMIT = 400, TAIL = 8, POLL_MS = 1500;

  // Who stands for whom on Pirate Island: a member id of the log -> a character of the island.
  const CAST = {
    researcher: { sprite: 'scout', site: 'treasure', seat: 6 },
    coder: { sprite: 'cook', site: 'cook', seat: 3 },
    docs: { sprite: 'fisher', site: 'fisher', seat: 4 },
    reviewer: { sprite: 'judge', site: 'appraiser', seat: 5 },
    tester: { sprite: 'scale', site: 'scale', seat: 8 },
    packer: { sprite: 'pack', site: 'pack', seat: 7 },
  };
  // Who stands for whom in Mermaid City: a member id of the log -> a mermaid of the city.
  const DESIGN = {
    designer: { mermaid: 'purple' },      // the coral arranger: lays out the page
    illustrator: { mermaid: 'pigment' },  // the colour mixer: draws the pictures
    critic: { mermaid: 'navy' },          // the pearl inspector: reviews the look
  };
  const PORTERS = [['porter1', 'porter', 0], ['porter2', 'porter2', 1], ['porter3', 'porter3', 2]];
  const MERMAIDS = [['coral', 'purple'], ['pigment', 'pigment'], ['scribe', 'scribe'], ['pearl', 'navy'],
    ['shell', 'copper'], ['weaver', 'teal'], ['polisher', 'fair'], ['mosaic', 'mosaic']];

  const isName = s => typeof s === 'string' && (NAME.test(s) || s === 'manager' || s === 'user');
  function safeRelative(p) {
    if (typeof p !== 'string' || !p || p.length > 300) return false;
    if (p.startsWith('/') || p.includes('\\') || p.includes(':') || p.includes('?') || p.includes('#')) return false;
    return p.split('/').every(part => part && part !== '..' && part !== '.');
  }

  // One event line -> a clean event, or a reason it is refused.
  function checkEvent(o, prevT) {
    if (!o || typeof o !== 'object' || Array.isArray(o)) return 'not an object';
    if (typeof o.t !== 'number' || !Number.isFinite(o.t) || o.t < 0) return 'bad time';
    if (o.t < prevT) return 'time goes backwards';
    if (!KINDS.has(o.kind)) return 'unknown kind';
    if (!isName(o.agent)) return 'bad agent';
    if (!STATES.has(o.state)) return 'unknown state';
    if (o.task !== null && o.task !== undefined && !(typeof o.task === 'string' && TASK.test(o.task))) return 'bad task';
    if (o.text !== undefined && o.text !== null && typeof o.text !== 'string') return 'bad text';
    let output = null;
    if (o.output !== null && o.output !== undefined) {
      if (typeof o.output !== 'object' || !safeRelative(o.output.path) || !SHA.test(String(o.output.sha256))) return 'bad output';
      output = { path: o.output.path, sha256: o.output.sha256 };
    }
    const e = { t: o.t, kind: o.kind, agent: o.agent, state: o.state, task: o.task || null, text: (o.text || '').slice(0, TEXT_LIMIT), output };
    if (o.kind === 'handoff' || o.kind === 'request') {
      if (!isName(o.from) || !isName(o.to)) return 'bad from or to';
      e.from = o.from; e.to = o.to;
    }
    return e;
  }

  // The whole file. `growing` (live): a last line without its newline may still be being written.
  function parse(text, growing = false) {
    const lines = String(text).split('\n');
    const finished = lines.at(-1) === '';
    if (finished) lines.pop();
    if (!lines.length) throw Error('empty log');
    let header;
    try { header = JSON.parse(lines[0]); } catch (e) { throw Error('line 1 is not JSON'); }
    if (!header || header.v !== 1 || header.kind !== 'run' || typeof header.started !== 'number') throw Error('line 1 is not a run header of version 1');
    const members = Array.isArray(header.members) ? header.members.filter(m => typeof m === 'string' && NAME.test(m)) : [];
    const events = [], bad = [];
    let prevT = 0;
    for (let i = 1; i < lines.length; i++) {
      const raw = lines[i].replace(/\r$/, '');
      if (!raw.trim()) continue;
      const last = i === lines.length - 1 && !finished;
      let o;
      try { o = JSON.parse(raw); } catch (err) {
        if (last && growing) break;                 // still being written: read it on the next poll
        bad.push({ line: i + 1, reason: last ? 'cut last line' : 'not JSON' }); continue;
      }
      const e = checkEvent(o, prevT);
      if (typeof e === 'string') { bad.push({ line: i + 1, reason: e }); continue; }
      e.line = i + 1; prevT = e.t; events.push(e);
    }
    return {
      header: {
        started: header.started, company: typeof header.company === 'string' ? header.company : '', members,
        model: typeof header.model === 'string' ? header.model : null,
        cost: typeof header.cost_usd === 'number' ? header.cost_usd : null,
      }, events, bad,
    };
  }

  function buildModel(parsed, meta) {
    const { header, events } = parsed;
    const seen = new Set(header.members);
    for (const e of events) for (const id of [e.agent, e.from, e.to]) if (id && id !== 'manager' && id !== 'user') seen.add(id);
    // members in the order they first got work, then the ones that never did
    const first = id => { const e = events.find(x => x.agent === id && x.state !== 'idle'); return e ? e.t : Infinity; };
    const order = [...seen].sort((a, b) => first(a) - first(b) || a.localeCompare(b));
    const agents = [{ id: 'manager', dept: 'hq', key: 'manager' }, { id: 'user', dept: 'user', key: 'user', hidden: true }];
    for (const id of order) {
      if (DESIGN[id]) { agents.push({ id, dept: 'design', key: id, member: true, ...DESIGN[id] }); continue; }
      const cast = CAST[id];
      agents.push({ id, dept: 'build', key: cast ? id : null, member: true, ...(cast || {}) });
    }
    for (const [id, sprite, seat] of PORTERS) agents.push({ id, dept: 'build', key: 'porter', sprite, seat, porter: true });
    // a mermaid no member stands for rests through the whole run
    const taken = new Set(agents.filter(a => a.mermaid).map(a => a.mermaid));
    for (const [id, mermaid] of MERMAIDS) if (!taken.has(mermaid)) agents.push({ id, dept: 'design', key: id, mermaid, spare: true });
    const model = {
      agents, events, bad: parsed.bad, header, meta: meta || {},
      model: header.model || (meta && meta.model) || null,
      cost: header.cost ?? (meta && typeof meta.cost_usd === 'number' ? meta.cost_usd : null),
      started: header.started, lastT: 0, length: TAIL, ended: false,
    };
    refresh(model);
    return model;
  }
  function refresh(model) {
    const ev = model.events;
    model.lastT = ev.length ? ev.at(-1).t : 0;
    model.ended = ev.some(e => e.agent === 'manager' && (e.state === 'done' || e.state === 'failed') && e.to === 'user');
    model.length = model.lastT + TAIL;
  }

  // ----- where the log comes from -----
  const params = new URLSearchParams(location.search);
  function logUrl() {
    const raw = params.get('log');
    if (raw === null) return null;
    if (!/^[A-Za-z0-9._/-]+\.jsonl$/.test(raw) || raw.startsWith('/') || raw.includes('//')) throw Error('the log parameter must be a relative path to a .jsonl file');
    const u = new URL(raw, location.href);
    if (u.origin !== location.origin) throw Error('the log must come from this page\'s own server');
    return u;
  }
  async function getText(url) {
    const r = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
    if (!r.ok) throw Error('HTTP ' + r.status);
    return r.text();
  }
  async function loadRuns() {
    try { const r = await fetch(new URL('runs.json', location.href), { cache: 'no-cache' }); return r.ok ? await r.json() : null; } catch (e) { return null; }
  }

  const api = { parse, checkEvent, buildModel, CAST, DESIGN, live: params.get('live') === '1', url: null, model: null, onChange: new Set() };

  api.load = async function load(onWait) {
    const runs = await loadRuns();
    let url = logUrl(), meta = null;
    const entries = runs && runs.runs ? Object.values(runs.runs) : [];
    if (!url) {
      const def = runs && runs.runs && runs.runs[runs.default];
      if (!def) throw Error('no run named in runs.json');
      url = new URL(def.log, location.href);
    }
    meta = entries.find(r => new URL(r.log, location.href).href === url.href) || null;
    api.url = url;
    let text;
    for (;;) {
      try { text = await getText(url); break; } catch (e) {
        if (!api.live) throw e;
        onWait && onWait();
        await new Promise(r => setTimeout(r, POLL_MS));
      }
    }
    api.model = buildModel(parse(text, api.live), meta);
    if (api.live) poll();
    return api.model;
  };

  function poll() {
    let busy = false;
    const timer = setInterval(async () => {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const p = parse(await getText(api.url), true), m = api.model;
        if (p.events.length < m.events.length) { m.events.splice(0, m.events.length, ...p.events); }
        else if (p.events.length > m.events.length) m.events.push(...p.events.slice(m.events.length));
        else { busy = false; if (m.ended) clearInterval(timer); return; }
        m.bad = p.bad; refresh(m);
        for (const fn of api.onChange) fn(m);
      } catch (e) { /* the file may be mid-write; the next poll reads it again */ }
      busy = false;
    }, POLL_MS);
  }

  // ----- files next to the log: results and work files -----
  const files = new Map();
  api.version = 0;
  api.fileUrl = rel => new URL(rel, api.url);
  async function sha256(buf) {
    if (!(window.crypto && crypto.subtle)) return null;
    const h = await crypto.subtle.digest('SHA-256', buf);
    return [...new Uint8Array(h)].map(b => b.toString(16).padStart(2, '0')).join('');
  }
  // A result or work file: {status: loading | ok | missing, text, hash: ok | bad | na}
  api.file = function file(rel, expectSha) {
    const key = rel + '|' + (expectSha || '');
    if (files.has(key)) return files.get(key);
    const entry = { status: 'loading', text: '', hash: 'na' };
    files.set(key, entry);
    (async () => {
      try {
        const r = await fetch(api.fileUrl(rel), { cache: 'no-cache', credentials: 'same-origin' });
        if (!r.ok) throw Error('HTTP ' + r.status);
        const buf = await r.arrayBuffer();
        entry.text = new TextDecoder('utf-8').decode(buf);
        if (expectSha) { const h = await sha256(buf); entry.hash = h === null ? 'na' : h === expectSha ? 'ok' : 'bad'; }
        entry.status = 'ok';
      } catch (e) { entry.status = 'missing'; }
      api.version++;
    })();
    return entry;
  };
  // The work folder of the run: named in runs.json, or (live, served by http.server) read from the
  // folder listing next to the log. null when it cannot be known.
  let work;
  api.workFolder = function workFolder() {
    if (work !== undefined) return work instanceof Promise ? null : work;
    const named = api.model && api.model.meta && api.model.meta.work;
    if (named && safeRelative(named.replace(/\/$/, ''))) { work = named.replace(/\/?$/, '/'); return work; }
    work = (async () => {
      try {
        const r = await fetch(api.fileUrl('work/'), { cache: 'no-cache', credentials: 'same-origin' });
        if (!r.ok || !/text\/html/.test(r.headers.get('content-type') || '')) return null;
        const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
        const dirs = [...doc.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).filter(h => /^[0-9a-f]{8,64}\/$/.test(h));
        return dirs.length === 1 ? 'work/' + dirs[0] : null;
      } catch (e) { return null; }
    })().then(v => { work = v; api.version++; return v; });
    return null;
  };
  return api;
})();
