// What opens under an agent in the org tree: its task brief, its log lines in order, its result
// file and the work files it wrote. Everything from the log or a file is model output and goes
// in as text only.
LAB.panel = (() => {
  const { el, T, clock } = LAB;
  const openFile = new Map();          // agent id -> work file shown inline

  const section = (cls, title, ...kids) => el('section', { class: cls }, el('h3', { text: T(title) }), ...kids);
  const empty = key => el('p', { class: 'd-empty', text: T(key) });
  const out = (tag, text, cls) => el(tag, { class: cls, dir: 'auto', text: LAB.shown(text) });
  function who(e) {
    if (e.kind === 'handoff' || e.kind === 'request') return LAB.nameOf(e.from) + T('arrow') + LAB.nameOf(e.to);
    return LAB.nameOf(e.agent);
  }
  function lines(list) {
    if (!list.length) return empty('nothingYet');
    return el('ol', null, ...list.map(e => el('li', { 'data-kind': e.kind === 'state' ? e.state : e.kind },
      el('time', { text: clock(e.t) }), el('b', { text: who(e) }), out('span', e.text))));
  }
  const anyCut = list => list.some(e => / \[cut\]$/.test(e.text));
  const cutNote = list => anyCut(list) ? el('p', { class: 'd-note', text: T('cutNote') }) : null;

  function head(id, replay) {
    const st = replay.state(id), a = LAB.byId[id];
    const dept = a.dept === 'design' ? T('designDept') : a.dept === 'build' ? T('buildDept') : T('hq');
    return el('header', { class: 'd-head' }, el('span', { class: 'd-state', 'data-mode': st.mode, text: T('mode_' + st.mode) }),
      el('h2', { text: LAB.nameOf(id) }), el('p', { class: 'd-role', text: [LAB.roleOf(id), LAB.charOf(id), dept].filter(Boolean).join(' · ') }));
  }

  function resultBlock(e) {
    const f = RUN.file(e.output.path, e.output.sha256);
    if (f.status === 'loading') return el('p', { class: 'd-empty', text: T('resultLoading') });
    if (f.status === 'missing') return el('div', null, el('p', { class: 'd-empty', text: T('resultMissing') }), out('p', e.text, 'd-quote'));
    const mark = f.hash === 'ok' ? 'hashOk' : f.hash === 'bad' ? 'hashBad' : 'hashNA';
    return el('div', null, el('pre', { class: 'd-file', dir: 'auto', text: LAB.redact(f.text) }),
      el('p', { class: 'd-hash', 'data-hash': f.hash, text: T(mark) + ' · ' + e.output.path.split('/').pop() }));
  }

  function filesBlock(id, replay, rerender) {
    const written = replay.written(id);
    if (!written.length) return null;
    const work = RUN.workFolder(), open = openFile.get(id);
    const items = written.map(({ name, bytes }) => {
      const label = [LAB.icon('file', 14), el('span', { text: name }), el('small', { text: T('bytes', { n: bytes }) })];
      if (!work) return el('li', null, el('span', { class: 'd-fname' }, ...label));
      const btn = el('button', { class: 'd-fname', 'aria-expanded': String(open === name), onclick: () => { openFile.set(id, open === name ? null : name); rerender(); } }, ...label);
      const li = el('li', null, btn);
      if (open === name) {
        const f = RUN.file(work + name);
        if (f.status === 'ok') li.append(el('pre', { class: 'd-file', dir: 'ltr', text: LAB.redact(f.text) }), el('a', { class: 'd-raw', href: RUN.fileUrl(work + name).href, target: '_blank', rel: 'noopener', text: T('openRaw') }));
        else li.append(el('p', { class: 'd-empty', text: T(f.status === 'loading' ? 'resultLoading' : 'fileMissing') }));
      }
      return li;
    });
    return section('d-files', 'files', el('ul', null, ...items));
  }

  function member(id, replay, rerender) {
    const brief = replay.brief(id), convo = replay.conversation(id), results = replay.results(id);
    return [
      section('d-task', 'task', brief ? out('p', brief.text) : empty('noTask')),
      section('d-convo', 'log', lines(convo), cutNote(convo)),
      section('d-result', 'result', ...(results.length ? results.map(resultBlock) : [empty('noResult')])),
      filesBlock(id, replay, rerender),
    ];
  }

  function manager(replay) {
    const past = replay.events().filter(e => e.t <= replay.t);
    const req = past.find(e => e.kind === 'request' && e.to === 'manager');
    const decisions = past.filter(e => e.agent === 'manager' && (e.kind === 'decision' || /^refused/.test(e.text)));
    const answer = past.filter(e => e.agent === 'manager' && e.to === 'user').at(-1);
    const shown = [req, ...decisions, answer].filter(Boolean);
    return [
      section('d-task', 'request', req ? out('p', req.text) : empty('nothingYet')),
      section('d-convo', 'decisions', lines(decisions)),
      section('d-result', 'answer', answer ? out('p', answer.text, 'd-quote') : empty('noAnswer')),
      cutNote(shown),
    ];
  }

  function porter(island) {
    const trips = island ? island.porterLog() : [];
    return [
      section('d-task', 'task', el('p', { text: T('porterTask') })),
      section('d-convo', 'carried', trips.length ? el('ol', null, ...trips.map(x => el('li', { 'data-kind': 'handoff' },
        el('time', { text: clock(x.t) }), el('b', { text: LAB.nameOf(x.from) + T('arrow') + LAB.nameOf(x.to) }), el('span', { text: x.item })))) : empty('nothingCarried')),
    ];
  }

  function render(id, replay, island, rerender) {
    const a = LAB.byId[id]; if (!a) return document.createDocumentFragment();
    const body = a.porter ? porter(island) : a.spare ? [section('d-task', 'task', empty('spare'))] : id === 'manager' ? manager(replay) : member(id, replay, rerender);
    const frag = document.createDocumentFragment();
    frag.append(head(id, replay), ...body.filter(Boolean));
    return frag;
  }
  // changes whenever what render() would show changes
  function signature(id, replay, island) {
    const a = LAB.byId[id]; if (!a) return '';
    return [id, window.I18N.lang, replay.pastCount(), replay.state(id).mode, RUN.version, openFile.get(id) || '', a.porter && island ? island.porterLog().length : 0].join('|');
  }
  return { render, signature };
})();
