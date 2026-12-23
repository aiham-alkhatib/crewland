// The page: org tree on one side, one world at a time on the other, a playback bar, and the
// language switch. Reads one real run log through RUN; no other network use.
(() => {
  const $ = id => document.getElementById(id), { el, T, clock } = LAB;
  const I18N = window.I18N;
  I18N.set(I18N.initial());

  function fail(msg) { const l = $('load'); l.hidden = false; l.removeAttribute('data-t'); l.textContent = msg; }
  RUN.load(() => fail(T('waitingLog'))).then(start, e => { console.error(e); fail(T('loadError', { why: e.message })); });

  function start(model) {
    LAB.init(model);
    $('load').textContent = T('loading'); $('load').setAttribute('data-t', 'loading');
    const replay = LAB.createReplay(model, { live: RUN.live, paused: LAB.calm && !RUN.live });
    window.replay = replay;   // for the page's own checks in a headless browser
    document.body.classList.toggle('live', RUN.live);

    // ----- the honest header: what this is, read from the data -----
    function header() {
      $('honest-kind').textContent = T(RUN.live ? 'live' : 'recorded');
      const cost = model.cost === null ? T('noCost') : [T('cost') + ' ', el('bdi', { dir: 'ltr', text: '$' + model.cost.toFixed(4) })];
      const parts = [model.model || T('noModel'), cost, T('events', { n: model.events.length }), T('length', { d: clock(model.lastT) })];
      $('honest-meta').replaceChildren(...parts.flatMap((p, i) => [i ? ' · ' : '', Array.isArray(p) ? el('bdi', null, ...p) : el('bdi', { text: p })]).filter(Boolean));
      const req = model.events.find(e => e.kind === 'request');
      $('req').textContent = req ? LAB.shown(req.text) : '';
      const s = $('skipped');
      s.hidden = !model.bad.length;
      s.textContent = model.bad.length ? T('skipped', { n: model.bad.length, list: model.bad.slice(0, 4).map(b => b.line + ': ' + b.reason).join(', ') }) : '';
      if (model.bad.length) console.warn('run log: skipped lines', model.bad);
    }

    // ----- controls -----
    const controls = $('controls'); controls.classList.add('lab-controls');
    const chip = el(RUN.live ? 'button' : 'span', { class: 'chip' });
    const playBtn = el('button', { class: 'ic-btn' }), restartBtn = el('button', { class: 'ic-btn' }, LAB.icon('restart'));
    const speedBtn = el('button', { class: 'ic-btn speed' }), clockOut = el('output', { class: 'clock', dir: 'ltr' });
    controls.append(chip, playBtn, restartBtn, speedBtn, clockOut);
    playBtn.onclick = () => { replay.paused = !replay.paused; if (RUN.live && !replay.paused && replay.t >= model.lastT) replay.follow = true; sync(); };
    restartBtn.onclick = () => { replay.seek(0); replay.paused = false; sync(); };
    speedBtn.onclick = () => { replay.speed = replay.speed === 1 ? 2 : replay.speed === 2 ? 4 : 1; sync(); };
    if (RUN.live) chip.onclick = () => { replay.follow = true; replay.paused = false; sync(); };
    function sync() {
      playBtn.replaceChildren(LAB.icon(replay.paused ? 'play' : 'pause'));
      playBtn.title = T(replay.paused ? 'play' : 'pause'); playBtn.setAttribute('aria-label', playBtn.title);
      restartBtn.title = T('restart'); restartBtn.setAttribute('aria-label', restartBtn.title);
      speedBtn.textContent = replay.speed + 'x'; speedBtn.title = T('speed'); speedBtn.setAttribute('aria-label', T('speed'));
      chip.replaceChildren(LAB.icon(RUN.live ? 'live' : 'tape'), el('span', { text: RUN.live ? T(replay.follow ? 'chipFollowing' : 'chipFollow') : T('chipRecorded') }));
      if (RUN.live) chip.setAttribute('aria-pressed', String(replay.follow));
    }

    // ----- scrub: position plus a tick for every hand-off -----
    const pos = $('pos'); let dragging = false;
    pos.addEventListener('pointerdown', () => { dragging = true; });
    addEventListener('pointerup', () => { dragging = false; });
    pos.addEventListener('input', () => { replay.seek(+pos.value); });
    function ticks() {
      const box = $('ticks'), L = replay.length; box.replaceChildren();
      for (const e of model.events) {
        const kind = e.kind === 'handoff' ? (e.to === 'user' ? 'end' : '') : e.state === 'failed' ? 'fail' : null;
        if (kind === null) continue;
        const i = el('i', { class: kind || null, title: clock(e.t) + ' ' + LAB.nameOf(e.from || e.agent) + (e.to ? T('arrow') + LAB.nameOf(e.to) : '') });
        i.style.left = (e.t / L * 100).toFixed(2) + '%';
        box.append(i);
      }
    }

    // ----- the org tree -----
    let hot = null, hoverWorld = null, current = null, city = null, openId = null;
    const hasDesign = model.agents.some(a => a.dept === 'design' && a.member);
    const rows = {}, depts = {};
    function node(id, cls = '') {
      const a = LAB.byId[id];
      const st = el('span', { class: 'st' }), small = el('small', { dir: 'auto' }), t = el('span', { class: 't' });
      const nm = el('span', { class: 'nm' }, el('b', { text: id === 'porter1' ? T('name_porters') : LAB.nameOf(id) }), LAB.charOf(id) ? el('i', { text: LAB.charOf(id) }) : null, small);
      const row = el('button', { class: 'row', 'aria-expanded': 'false' }, st, nm, t);
      const inner = el('div', { class: 'in' });
      const n = el('div', { class: 'node ' + cls + (a.spare ? ' spare' : ''), 'data-dept': a.dept }, row, el('div', { class: 'acc' }, el('div', null, inner)));
      row.onmouseenter = () => { hot = id; }; row.onmouseleave = () => { hot = null; }; row.onclick = () => toggle(id);
      rows[id] = { n, row, st, small, t, in: inner, sig: '' };
      return n;
    }
    function tree() {
      for (const k of Object.keys(rows)) delete rows[k];
      const mgr = node('manager', 'mgr'), kidsM = el('div', { class: 'kids' }); mgr.append(kidsM);
      for (const d of ['build', 'design']) {
        const head = el('button', { class: 'row', onclick: () => show(d) }, el('span', { class: 'st' }),
          el('span', { class: 'nm' }, el('b', { text: T(d === 'build' ? 'island' : 'city') }), el('small', { text: T(d + 'Dept') })), el('span'));
        const dn = el('div', { class: 'node dept', 'data-dept': d }, head); depts[d] = dn;
        if (d === 'design' && !hasDesign) dn.append(el('p', { class: 'dept-note', text: T('lineDesignIdle') }));
        const kids = el('div', { class: 'kids' });
        for (const a of model.agents.filter(a => a.dept === d && !a.hidden && !(a.porter && a.id !== 'porter1'))) kids.append(node(a.id));
        dn.append(kids); kidsM.append(dn);
        dn.classList.toggle('away', current !== null && d !== current);
      }
      $('tree').replaceChildren(mgr);
      if (openId && rows[openId]) { rows[openId].n.classList.add('open'); rows[openId].row.setAttribute('aria-expanded', 'true'); }
      update(true);
    }
    function toggle(id) {
      const r = rows[id]; if (!r) return; const was = r.n.classList.contains('open');
      for (const x of Object.values(rows)) { x.n.classList.remove('open'); x.row.setAttribute('aria-expanded', 'false'); }
      island.clearSelection(); city && city.clearSelection(); openId = null;
      if (was) return;
      const dept = LAB.byId[id].dept;
      if (dept === 'build' || dept === 'design') show(dept);
      r.n.classList.add('open'); r.row.setAttribute('aria-expanded', 'true'); openId = id; r.sig = '';
      renderOpen(); island.select(id); city && city.select(id);
    }
    function renderOpen() {
      const r = openId && rows[openId]; if (!r) return;
      const sig = LAB.panel.signature(openId, replay, island);
      if (sig === r.sig) return;
      const scroll = [...r.in.querySelectorAll('.d-file')].map(p => p.scrollTop);
      r.in.replaceChildren(LAB.panel.render(openId, replay, island, () => { r.sig = ''; renderOpen(); }));
      r.in.querySelectorAll('.d-file').forEach((p, i) => { if (scroll[i]) p.scrollTop = scroll[i]; });
      r.sig = sig;
    }
    const pick = id => { const k = rows[id] ? id : LAB.byId[id]?.porter ? 'porter1' : null; if (!k) return; if (!rows[k].n.classList.contains('open')) toggle(k); rows[k].row.scrollIntoView({ block: 'nearest', behavior: LAB.calm ? 'auto' : 'smooth' }); };
    addEventListener('keydown', e => { if (e.key === 'Escape' && openId) toggle(openId); });

    // ----- one world at a time; the city loads the first time it is opened -----
    const css = getComputedStyle(document.documentElement), v = n => css.getPropertyValue(n).trim();
    const island = LAB.createIsland({ canvas: $('island'), replay, sea: v('--sea'), highlight: () => hot, onHover: id => { hoverWorld = id; }, onPick: pick, onReady: () => { $('load').hidden = true; }, onError: e => fail(e.message) });
    window.island = island;
    function show(w) {
      if (current === w) { line(); return; }
      current = w;
      document.querySelectorAll('.tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.w === w)));
      $('island').hidden = w !== 'build'; $('city').hidden = w !== 'design';
      for (const d in depts) depts[d].classList.toggle('away', d !== w);
      if (w === 'design' && !city) {
        $('load').hidden = false;
        city = LAB.createMermaids({ canvas: $('city'), replay, deep: v('--lagoon'), highlight: () => hot, onHover: id => { hoverWorld = id; }, onPick: pick, onReady: () => { $('load').hidden = true; openId && city.select(openId); }, onError: e => fail(e.message) });
        window.city = city;
      }
      line();
    }
    function line() {
      $('line').dataset.w = current; $('line').dir = I18N.lang === 'ar' ? 'rtl' : 'ltr';
      $('line-dept').textContent = T(current === 'design' ? (hasDesign ? 'lineDesign' : 'lineDesignIdle') : 'lineBuild');
    }
    document.querySelectorAll('.tab').forEach(t => { t.onclick = () => show(t.dataset.w); });
    show('build');

    // a ping on the other tab when one of its agents receives work
    replay.on(m => {
      if (m.type !== 'event' || m.e.kind !== 'handoff') return;
      const d = LAB.byId[m.e.to]?.dept;
      if ((d === 'build' || d === 'design') && d !== current) { const t = document.querySelector(`.tab[data-w=${d}]`); t.classList.remove('ping'); void t.offsetWidth; t.classList.add('ping'); }
    });

    // ----- legend -----
    function legend() {
      const box = $('legend'); box.classList.add('lab-legend'); box.replaceChildren();
      for (const m of ['work', 'wait', 'done', 'fail', 'rest']) {
        const c = el('canvas', { 'data-m': m, 'aria-hidden': 'true' }), w = 40, h = 36;
        c.width = w * 2; c.height = h * 2; c.style.width = w + 'px'; c.style.height = h + 'px';
        const g = c.getContext('2d'); g.setTransform(2, 0, 0, 2, 0, 0);
        if (m === 'rest') { g.strokeStyle = LAB.COLORS.rest; g.lineWidth = 2; g.lineCap = 'round'; g.beginPath(); g.arc(w / 2, 20, 6, Math.PI * .1, Math.PI * .9); g.stroke(); g.beginPath(); g.moveTo(w / 2 - 9, 30); g.lineTo(w / 2 + 9, 30); g.stroke(); }
        else LAB.drawMark(g, m, w / 2, 40, 1.2, { showWork: true });
        box.append(el('span', { class: 'lg', 'data-mode': m }, c, T('mode_' + m)));
      }
    }

    // ----- language -----
    const langBtn = $('lang');
    function langLabel() { langBtn.replaceChildren(LAB.icon('globe', 14), el('span', { lang: I18N.lang === 'ar' ? 'en' : 'ar', text: T('langButton') })); }
    langBtn.onclick = () => I18N.set(I18N.lang === 'ar' ? 'en' : 'ar');
    I18N.on(() => { langLabel(); header(); sync(); tree(); line(); legend(); ticks(); });

    // ----- live: new lines in the log -----
    RUN.onChange.add(() => { header(); ticks(); });

    // ----- the steady refresh of the tree, tabs, clock and scrub -----
    let acc = 1;
    function update(force) {
      $('clk').textContent = clock(replay.t);
      for (const [id, r] of Object.entries(rows)) {
        const st = id === 'porter1' ? { mode: model.agents.filter(a => a.porter).some(a => island.status().find(s => s.id === a.id && s.carrying)) ? 'work' : 'rest' } : replay.state(id);
        r.st.dataset.mode = st.mode;
        const text = st.mode !== 'rest' && st.text ? LAB.shown(st.text) : LAB.roleOf(id);
        if (r.small.textContent !== text) r.small.textContent = text;
        r.t.textContent = st.mode !== 'rest' && st.since !== undefined && st.mode !== 'done' && st.mode !== 'fail' ? clock(replay.t - st.since) : '';
        r.row.classList.toggle('hot', id === hoverWorld || (!!hoverWorld && !!LAB.byId[hoverWorld]?.porter && id === 'porter1'));
      }
      renderOpen();
      let dec = null; for (const e of model.events) { if (e.t > replay.t) break; if (e.kind === 'decision') dec = e; }
      $('decision').textContent = dec ? LAB.shown(dec.text) : T('nothingDecided');
      for (const d of ['build', 'design']) $('a-' + d).textContent = model.agents.filter(a => a.dept === d && !a.porter && replay.state(a.id).mode === 'work').length;
      const l = replay.latest();
      const now = (current === 'build' || hasDesign) && l ? [clock(l.t) + ' ', el('b', { text: (l.from && l.to ? LAB.nameOf(l.from) + T('arrow') + LAB.nameOf(l.to) : LAB.nameOf(l.agent)) + ': ' }), el('bdi', { text: LAB.shown(l.text) })] : [];
      const key = l ? l.i + current + I18N.lang : '';
      if ($('line-now').dataset.k !== key) { $('line-now').replaceChildren(...now); $('line-now').dataset.k = key; }
      if (force) acc = 0;
    }
    LAB.loop(dt => {
      clockOut.textContent = clock(replay.t) + ' / ' + clock(replay.length);
      if (!dragging) { pos.max = replay.length.toFixed(2); pos.value = replay.t.toFixed(2); }
      acc += dt; if (acc < .3) return; acc = 0;
      update(false);
      if (RUN.live) { const f = String(replay.follow); if (chip.getAttribute('aria-pressed') !== f) sync(); }
    });
    replay.on(m => { if (m.type === 'seek' || m.type === 'loop') { if (RUN.live) sync(); update(true); } });

    langLabel(); header(); sync(); tree(); line(); legend(); ticks();
  }
})();
