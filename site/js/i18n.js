// Every word of the page's own interface, in English and Arabic. Text from the run log and the
// result files is never translated: it is shown as the model wrote it.
window.I18N = (() => {
  const en = {
    title: 'Crewland · a recorded run',
    brand: 'Crewland',
    recorded: 'Recorded run — a real run replayed',
    live: 'Live run — following a log on this computer',
    noModel: 'model not in the log', cost: 'reported cost', noCost: 'no cost reported',
    events: '{n} events', length: '{d} long',
    managerDecided: 'Manager decided', nothingDecided: 'Nothing decided yet.',
    skipped: 'Skipped {n} bad line(s) of the log: {list}.',
    loadError: 'The run log could not be loaded: {why}',
    waitingLog: 'Waiting for the log to appear…',
    buildDept: 'Build department', designDept: 'Design department',
    island: 'Pirate Island', city: 'Mermaid City', hq: 'Headquarters',
    agentsWorking: 'Agents working',
    lineBuild: 'Researches, writes, reviews, tests, documents and packs the code. Porters carry each hand-off.',
    lineDesign: 'Draws, lays out and reviews the look. Pearls carry each hand-off.',
    lineDesignIdle: 'No design work in this run. Every mermaid is resting.',
    loading: 'Loading',
    play: 'Play', pause: 'Pause', restart: 'Restart', speed: 'Speed', scrub: 'Position in the run',
    chipRecorded: 'Recorded run', chipLive: 'Live', chipFollow: 'Follow live', chipFollowing: 'Following',
    langButton: 'العربية', langTitle: 'Language',
    mode_work: 'Working', mode_wait: 'Waiting', mode_done: 'Done', mode_fail: 'Failed', mode_rest: 'Idle',
    name_manager: 'Manager', name_user: 'User', name_porters: 'Porters (3)', name_porter: 'Porter',
    name_researcher: 'Researcher', name_coder: 'Coder', name_docs: 'Docs writer',
    name_reviewer: 'Reviewer', name_tester: 'Tester', name_packer: 'Packer',
    role_manager: 'Splits the request and hands out tasks', role_porter: 'Carries hand-offs',
    role_researcher: 'Pins down what to build', role_coder: 'Writes the code and its tests',
    role_docs: 'Writes the docs', role_reviewer: 'Reviews the code', role_tester: 'Runs the tests',
    role_packer: 'Checks and packs the result', role_member: 'Team member', role_resting: 'Resting',
    char_scout: 'the scout', char_cook: 'the cook', char_fisher: 'the fisher', char_judge: 'the appraiser',
    char_scale: 'the scale keeper', char_pack: 'the packer', char_none: 'no character on the island',
    name_designer: 'Designer', name_illustrator: 'Illustrator', name_critic: 'Critic',
    role_designer: 'Lays out the page', role_illustrator: 'Draws the pictures and icons', role_critic: 'Reviews the look',
    char_purple: 'the coral arranger', char_pigment: 'the colour mixer', char_navy: 'the pearl inspector',
    name_coral: 'Coral arranger', name_pigment: 'Colour mixer', name_scribe: 'Scribe',
    name_pearl: 'Pearl inspector', name_shell: 'Shell sorter', name_weaver: 'Pearl weaver',
    name_polisher: 'Shell polisher', name_mosaic: 'Mosaic setter',
    readingRequest: 'Reading the request',
    task: 'Task', log: 'Log', result: 'Result', files: 'Files it wrote',
    request: 'Request', decisions: 'Decisions', answer: 'Final answer',
    noTask: 'No task yet in this run.', nothingYet: 'Nothing yet.', noResult: 'No result yet.',
    noAnswer: 'Not answered yet.', resultLoading: 'Loading the result file…',
    resultMissing: 'The result file is not in this copy of the recording. The log keeps its start:',
    hashOk: 'Same bytes as the hash in the log', hashBad: 'Does not match the hash in the log',
    hashNA: 'Hash not checked in this browser', openRaw: 'Open the file', bytes: '{n} bytes',
    fileMissing: 'This file is not in this copy of the recording.',
    cutNote: 'The log keeps the first 160 characters of each line.',
    porterTask: 'Carry each hand-off from one agent to the next.', carried: 'Carried',
    nothingCarried: 'Nothing carried yet in this run.',
    spare: 'No member of this run stands for this mermaid. Resting.',
    parcelBrief: 'Brief', parcelResult: 'Result', arrow: ' → ',
  };
  const ar = {
    title: 'Crewland · تشغيل مسجَّل',
    brand: 'Crewland',
    recorded: 'تشغيل مسجَّل — تشغيل حقيقي يُعاد عرضه',
    live: 'تشغيل حي — يتابع سجلاً على هذا الجهاز',
    noModel: 'النموذج غير مذكور في السجل', cost: 'التكلفة المُبلَّغ عنها', noCost: 'لا تكلفة مُبلَّغ عنها',
    events: '{n} حدثاً', length: 'المدة {d}',
    managerDecided: 'قرار المدير', nothingDecided: 'لم يُتَّخذ قرار بعد.',
    skipped: 'تم تخطي {n} سطر غير صالح من السجل: {list}.',
    loadError: 'تعذّر تحميل سجل التشغيل: {why}',
    waitingLog: 'بانتظار ظهور السجل…',
    buildDept: 'قسم البناء', designDept: 'قسم التصميم',
    island: 'جزيرة القراصنة', city: 'مدينة حوريات البحر', hq: 'المقر',
    agentsWorking: 'الوكلاء العاملون',
    lineBuild: 'يبحث ويكتب ويراجع ويختبر ويوثّق ويحزم الكود. الحمّالون ينقلون كل تسليم.',
    lineDesign: 'يرسم وينسّق ويراجع الشكل. اللآلئ تنقل كل تسليم.',
    lineDesignIdle: 'لا عمل تصميم في هذا التشغيل. كل الحوريات في استراحة.',
    loading: 'جارٍ التحميل',
    play: 'تشغيل', pause: 'إيقاف مؤقت', restart: 'من البداية', speed: 'السرعة', scrub: 'الموضع في التشغيل',
    chipRecorded: 'تشغيل مسجَّل', chipLive: 'مباشر', chipFollow: 'تابِع المباشر', chipFollowing: 'متابعة',
    langButton: 'English', langTitle: 'اللغة',
    mode_work: 'يعمل', mode_wait: 'ينتظر', mode_done: 'أنهى', mode_fail: 'فشل', mode_rest: 'متوقف',
    name_manager: 'المدير', name_user: 'المستخدم', name_porters: 'الحمّالون (3)', name_porter: 'حمّال',
    name_researcher: 'الباحث', name_coder: 'المبرمج', name_docs: 'كاتب التوثيق',
    name_reviewer: 'المراجِع', name_tester: 'المختبِر', name_packer: 'المُحزِّم',
    role_manager: 'يقسّم الطلب ويوزّع المهام', role_porter: 'ينقل التسليمات',
    role_researcher: 'يحدّد ما يجب بناؤه', role_coder: 'يكتب الكود واختباراته',
    role_docs: 'يكتب التوثيق', role_reviewer: 'يراجع الكود', role_tester: 'يشغّل الاختبارات',
    role_packer: 'يتحقق من النتيجة ويحزمها', role_member: 'عضو في الفريق', role_resting: 'في استراحة',
    char_scout: 'الكشّاف', char_cook: 'الطبّاخ', char_fisher: 'الصيّاد', char_judge: 'المثمِّن',
    char_scale: 'حارس الميزان', char_pack: 'المُعبِّئ', char_none: 'بلا شخصية على الجزيرة',
    name_designer: 'المصمّم', name_illustrator: 'الرسّام', name_critic: 'الناقد',
    role_designer: 'ينسّق تصميم الصفحة', role_illustrator: 'يرسم الصور والأيقونات', role_critic: 'يراجع الشكل',
    char_purple: 'منسّقة المرجان', char_pigment: 'مازجة الألوان', char_navy: 'فاحصة اللؤلؤ',
    name_coral: 'منسّقة المرجان', name_pigment: 'مازجة الألوان', name_scribe: 'الكاتبة',
    name_pearl: 'فاحصة اللؤلؤ', name_shell: 'فارزة الأصداف', name_weaver: 'ناسجة اللؤلؤ',
    name_polisher: 'ملمّعة الأصداف', name_mosaic: 'راصفة الفسيفساء',
    readingRequest: 'يقرأ الطلب',
    task: 'المهمة', log: 'السجل', result: 'النتيجة', files: 'الملفات التي كتبها',
    request: 'الطلب', decisions: 'القرارات', answer: 'الجواب النهائي',
    noTask: 'لا مهمة بعد في هذا التشغيل.', nothingYet: 'لا شيء بعد.', noResult: 'لا نتيجة بعد.',
    noAnswer: 'لم يُجَب بعد.', resultLoading: 'جارٍ تحميل ملف النتيجة…',
    resultMissing: 'ملف النتيجة غير موجود في هذه النسخة من التسجيل. السجل يحفظ بدايته:',
    hashOk: 'البايتات مطابقة للبصمة في السجل', hashBad: 'غير مطابق للبصمة في السجل',
    hashNA: 'لم يتم فحص البصمة في هذا المتصفح', openRaw: 'افتح الملف', bytes: '{n} بايت',
    fileMissing: 'هذا الملف غير موجود في هذه النسخة من التسجيل.',
    cutNote: 'السجل يحفظ أول 160 حرفاً من كل سطر.',
    porterTask: 'ينقل كل تسليم من وكيل إلى الذي يليه.', carried: 'ما نقله',
    nothingCarried: 'لم يُنقل شيء بعد في هذا التشغيل.',
    spare: 'لا يمثّل أي عضو في هذا التشغيل هذه الحورية. في استراحة.',
    parcelBrief: 'مهمة', parcelResult: 'نتيجة', arrow: ' ← ',
  };
  const dict = { en, ar };
  let lang = 'en';
  const listeners = new Set();
  function t(key, vars) {
    let s = (dict[lang] && dict[lang][key]) ?? en[key] ?? key;
    if (vars) for (const [k, v] of Object.entries(vars)) s = s.split('{' + k + '}').join(String(v));
    return s;
  }
  function set(next) {
    lang = dict[next] ? next : 'en';
    const root = document.documentElement;
    root.lang = lang; root.dir = lang === 'ar' ? 'rtl' : 'ltr';
    document.title = t('title');
    for (const el of document.querySelectorAll('[data-t]')) el.textContent = t(el.dataset.t);
    for (const el of document.querySelectorAll('[data-t-title]')) { el.title = t(el.dataset.tTitle); el.setAttribute('aria-label', el.title); }
    try { localStorage.setItem('crewland-lang', lang); } catch (e) { /* storage may be off */ }
    for (const fn of listeners) fn(lang);
  }
  function initial() {
    const q = new URLSearchParams(location.search).get('lang');
    if (q && dict[q]) return q;
    try { const s = localStorage.getItem('crewland-lang'); if (s && dict[s]) return s; } catch (e) { /* storage may be off */ }
    return 'en';
  }
  return { t, set, initial, get lang() { return lang; }, on: fn => (listeners.add(fn), () => listeners.delete(fn)) };
})();
