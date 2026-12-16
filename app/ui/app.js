{
const T = window.__TAURI__;
const invoke = T.core.invoke;
const $ = (id) => document.getElementById(id);

// Small DOM builder: text always goes in as text, never markup.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'style') el.setAttribute('style', v);
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v);
  }
  for (const c of kids.flat()) if (c != null) el.append(c instanceof Node ? c : String(c));
  return el;
}

const state = { settings: {}, niches: [], clients: [], current: null, file: null, filter: 'review', live: {}, clips: [], accounts: [], posts: [], posting: false };
const engine = (...args) => invoke('engine', { args: args.map(String) });
const engineIn = (input, ...args) => invoke('engine', { args: args.map(String), input: JSON.stringify(input) });
const PLAT = { youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram' };

function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove('show'), 3200);
}

const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const base = (p) => (p || '').split('/').pop();

async function boot() {
  try {
    const init = await engine('init');
    state.settings = init.settings;
    state.niches = init.niches;
    state.styles = init.styles || { hook: [], caption: [] };
  } catch (e) {
    toast('Engine not reachable: ' + e);
  }
  $('fNiche').replaceChildren(...state.niches.map((n) => h('option', { value: n }, n[0] + n.slice(1).toLowerCase())));
  $('fCount').value = state.settings.clip_count || 6;
  await refreshKey();
  loadScheduler();
  await loadClients();
}

async function refreshKey() {
  const has = await invoke('has_api_key');
  state.hasKey = has;
  $('keyState').replaceChildren(has ? h('span', {}, 'Grok: ', h('b', {}, 'connected')) : h('span', {}, 'Grok: offline scorer'));
}

async function loadClients(select) {
  state.clients = await engine('clients');
  const saved = select || localStorage.getItem('ws.client');
  state.current = state.clients.find((c) => c.code === saved) || state.clients[0] || null;
  renderClients();
  await openClient();
}

function renderClients() {
  $('clients').replaceChildren(...state.clients.map((c) =>
    h('button', { type: 'button', class: state.current?.code === c.code ? 'on' : '', onclick: () => { state.current = c; renderClients(); openClient(); } },
      h('i', { style: `background:${/^#[0-9a-f]{6}$/i.test(c.color) ? c.color : '#c8371e'}` }), c.name, h('small', {}, c.code))));
}

async function openClient() {
  const c = state.current;
  $('empty').hidden = !!c;
  $('work').hidden = !c;
  $('editClient').hidden = !c;
  if (!c) { $('clientName').textContent = 'Watermelon Seeds'; $('clientMeta').textContent = ''; return; }
  localStorage.setItem('ws.client', c.code);
  $('clientName').textContent = c.name;
  $('clientMeta').textContent = c.authorisation ? `Rights basis: ${c.authorisation}` : 'No rights basis recorded yet. Add one under Edit workspace.';
  await Promise.all([loadJobs(), loadAccounts(), loadPosts()]);
  await loadClips();
  await loadStrategy();
  await loadTests();
  if (state.view === 'perf') await loadPerf();
}

// ---------- jobs ----------
async function loadJobs() {
  if (!state.current) return;
  const jobs = await engine('jobs', '--client', state.current.code);
  state.jobs = jobs;
  renderLoop();
  const recent =jobs.filter((j) => j.status === 'running' || state.live[j.id] || (Date.now() / 1000 - (j.finished || 0) < 3600)).slice(0, 5);
  $('jobs').replaceChildren(...recent.map((j) => {
    const live = state.live[j.id] || {};
    const status = live.status || j.status;
    const pct = status === 'done' ? 1 : (live.pct ?? (status === 'running' ? 0.03 : 0));
    const label = status === 'running' ? `${Math.round(pct * 100)}%` : status === 'done' ? 'Done' : status === 'failed' ? 'Failed' : status;
    return h('div', { class: 'job' },
      h('b', {}, `${j.channel} · ${/^https?:/.test(j.source_path || '') ? 'YouTube ' + j.video_id : base(j.source_path)}`),
      h('span', { class: `st ${status}` }, label),
      status === 'running' ? h('div', { class: 'bar' }, h('i', { style: `width:${Math.max(3, pct * 100)}%` })) : null,
      h('div', { class: 'msg' }, status === 'failed' ? (j.error || live.msg || 'Failed') : (live.msg || (status === 'done' ? 'Clips ready for review' : j.stage))));
  }));
}

T.event.listen('engine-event', async (e) => {
  const ev = e.payload || {};
  if (ev.event === 'metrics') { $('perfUpdated').textContent = ev.msg; return; }
  if (ev.event === 'metrics_done') {
    state.collecting = false;
    if (ev.errors?.length) toast(ev.errors[0]);
    await loadPosts(); renderClips();
    if (state.view === 'perf') await loadPerf();
    await autoPropose();
    await checkTests();
    return;
  }
  if (ev.event === 'posts_done') { state.posting = false; await loadPosts(); renderClips(); return; }
  if (ev.event === 'post') {
    if (ev.status !== 'posting') toast(ev.msg);
    await loadPosts(); renderClips();
    return;
  }
  if (!ev.job) return;
  const L = (state.live[ev.job] ||= { status: 'running' });
  if (ev.event === 'progress') Object.assign(L, { pct: ev.pct, msg: ev.msg });
  if (ev.event === 'warning') toast(ev.msg);
  if (ev.event === 'clip') await loadClips();
  if (ev.event === 'done') { Object.assign(L, { status: 'done', pct: 1, msg: ev.msg }); toast('Clips ready for review'); await loadClips(); }
  if (ev.event === 'error') { Object.assign(L, { status: 'failed', msg: ev.msg }); toast(ev.msg); }
  await loadJobs();
});
T.event.listen('engine-exit', () => loadJobs());

// ---------- new job ----------
// The source is a YouTube link (downloaded by the engine when the job runs), or a file as a fallback.
const YT_ID = /(?:youtu\.be\/|[?&]v=|\/(?:shorts|live|embed|v|e)\/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])/;
const SRC_HINT = "Paste a link to one of your videos or a client's.";
state.src = null;  // {kind:'url', url, info} | {kind:'file', path}

function fmtDur(s) {
  if (!s) return '';
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`;
}

function srcMsg(text, bad) {
  $('srcMsg').textContent = text;
  $('srcMsg').classList.toggle('bad', !!bad);
}

// What happens to a link when you start: Klap in the cloud, or downloaded and clipped here.
function srcHint() {
  if (state.settings?.clip_engine !== 'klap') return 'Downloaded to this Mac when you start, up to 4K.';
  const n = Math.max(1, +$('fCount').value || +state.settings.clip_count || 1);
  return `Sent to Klap to clip in the cloud: about $${(0.44 + 0.8 * n).toFixed(2)} for ${n} clip${n === 1 ? '' : 's'}.`;
}
$('fCount').addEventListener('input', () => { if (state.src?.kind === 'url') srcMsg(srcHint()); });

function setSource(src) {
  state.src = src;
  $('run').disabled = !src;
  $('srcBox').classList.toggle('has', !!src);
  $('ytPrev').hidden = !src;
  if (!src) return;
  if (src.kind === 'url') {
    const i = src.info;
    $('ytThumb').hidden = !i.thumbnail;
    if (i.thumbnail) $('ytThumb').src = i.thumbnail;
    $('ytTitle').textContent = i.title || i.id;
    $('ytMeta').textContent = [i.channel, fmtDur(i.duration), i.availability === 'unlisted' ? 'unlisted' : ''].filter(Boolean).join(' · ');
    if (i.channel) $('fChannel').value = i.channel;
    srcMsg(srcHint());
  } else {
    $('ytThumb').hidden = true;
    $('ytTitle').textContent = base(src.path);
    $('ytMeta').textContent = 'Video file on this Mac';
    if (!$('fChannel').value) $('fChannel').value = base(src.path).replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').slice(0, 40);
    srcMsg('');
  }
}

let linkSeq = 0;
async function checkLink() {
  const v = $('fUrl').value.trim();
  const seq = ++linkSeq;
  if (state.src?.kind === 'url') setSource(null);
  if (!v) { srcMsg(SRC_HINT); return; }
  if (!YT_ID.test(v) && !/^[A-Za-z0-9_-]{11}$/.test(v)) {
    srcMsg(/youtube\.com\/playlist|[?&]list=/.test(v) ? "That's a playlist link. Paste a link to one video." : "That isn't a YouTube video link.", true);
    return;
  }
  srcMsg('Checking the link…');
  try {
    const info = await engine('yt-info', '--url', v);
    if (seq === linkSeq) setSource({ kind: 'url', url: info.url, info });
  } catch (e) {
    if (seq === linkSeq) srcMsg(String(e), true);
  }
}
let linkTimer;
$('fUrl').addEventListener('input', () => { clearTimeout(linkTimer); linkTimer = setTimeout(checkLink, 450); });
$('fUrl').addEventListener('paste', () => { clearTimeout(linkTimer); setTimeout(checkLink, 0); });
$('fUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') { clearTimeout(linkTimer); checkLink(); } });

function setFile(path) {
  if (!path) return;
  if (!/\.(mp4|mov|m4v|mkv|webm)$/i.test(path)) { toast('That is not a video file this app reads.'); return; }
  $('fUrl').value = '';
  linkSeq++;
  setSource({ kind: 'file', path });
}
$('useFile').addEventListener('click', async () => setFile(await invoke('pick_video')));
T.event.listen('tauri://drag-enter', () => $('srcBox').classList.add('over'));
T.event.listen('tauri://drag-leave', () => $('srcBox').classList.remove('over'));
T.event.listen('tauri://drag-drop', (e) => { $('srcBox').classList.remove('over'); setFile(e.payload?.paths?.[0]); });

$('run').addEventListener('click', async () => {
  const src = state.src;
  if (!src || !state.current) return;
  const args = ['process', '--client', state.current.code, ...(src.kind === 'url' ? ['--url', src.url] : ['--file', src.path]),
    '--channel', $('fChannel').value.trim() || 'Unknown', '--niche', $('fNiche').value,
    '--count', String(Math.min(15, Math.max(1, +$('fCount').value || 6)))];
  try {
    await invoke('start_job', { args });
    toast(src.kind === 'url' ? 'Started. Downloading, then transcribing on this Mac.' : 'Started. Transcribing on this Mac.');
    $('fUrl').value = '';
    setSource(null);
    srcMsg(SRC_HINT);
    setTimeout(loadJobs, 600);
  } catch (e) { toast(String(e)); }
});

// ---------- clips ----------
async function loadClips() {
  if (!state.current) return;
  state.clips = await engine('clips', '--client', state.current.code);
  renderClips();
}

// ---------- seed loop ----------
// One strip that shows where everything is: input, cut, QC, review, post, learn, and back to cut.
function showClips(filter) {
  state.filter = filter;
  if (state.view !== 'clips') document.querySelector('#viewTabs [data-v="clips"]').click();
  renderClips();
  $('filter').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function renderLoop() {
  if (!state.current) return;
  const clips = state.clips || [], posts = (state.posts || []).filter((p) => p.status !== 'cancelled');
  const jobs = state.jobs || [];
  const running = jobs.find((j) => j.status === 'running' || state.live[j.id]?.status === 'running');
  const live = running ? state.live[running.id] || {} : {};
  const pct = running ? Math.round((live.pct ?? 0.03) * 100) : 0;
  const issues = clips.filter((c) => c.status !== 'rejected' && (c.qc_status === 'failed' || c.qc_status === 'warnings')).length;
  const checked = clips.filter((c) => c.qc_status).length;
  const review = clips.filter((c) => c.status === 'review').length;
  const postedIds = new Set(posts.map((p) => p.clip_id));
  const waiting = clips.filter((c) => c.status === 'approved' && !postedIds.has(c.id)).length;
  const out = posts.filter((p) => ['posted', 'draft', 'scheduled'].includes(p.status)).length;
  const queued = posts.filter((p) => ['queued', 'posting', 'processing'].includes(p.status)).length;
  const failed = posts.filter((p) => p.status === 'failed').length;
  const views = posts.reduce((s, p) => s + (p.views || 0), 0);
  const st = state.strategy;
  const learn = st?.proposal ? 'New playbook to review' : st?.active ? 'Playbook on' : st ? ((st.rated ?? 0) >= (st.min_rated ?? 0) ? 'Enough data for a playbook' : `${st.rated ?? 0} of ${st.min_rated ?? 0} posts to a playbook`) : 'Tracking views';
  const S = [
    { k: 'input', n: '01', name: 'Input', v: jobs.length, unit: jobs.length === 1 ? 'video' : 'videos', sub: running ? running.channel : 'Paste a link', go: () => $('fUrl').focus() },
    { k: 'cut', n: '02', name: 'Cut', v: running ? `${pct}%` : clips.length, unit: running ? 'running' : 'clips', sub: running ? (live.msg || running.stage || 'Working') : (state.settings?.clip_engine === 'klap' ? 'With Klap' : 'On this Mac'), go: () => showClips('all'), pct: running ? pct : null },
    { k: 'qc', n: '03', name: 'QC', v: issues || checked, unit: issues ? (issues === 1 ? 'issue' : 'issues') : 'checked', sub: issues ? 'Worth a look' : 'All clear', go: () => showClips('qc'), warn: issues > 0 },
    { k: 'review', n: '04', name: 'Review', v: review, unit: 'waiting', sub: review ? 'Needs your call' : 'Nothing waiting', go: () => showClips('review') },
    { k: 'post', n: '05', name: 'Post', v: out, unit: 'out', sub: failed ? `${failed} failed` : queued ? `${queued} queued` : waiting ? `${waiting} approved, not posted` : `${state.accounts?.length || 0} channels linked`, go: () => showClips('approved'), warn: failed > 0 },
    { k: 'learn', n: '06', name: 'Learn', v: fmtN(views), unit: 'views', sub: learn, go: () => document.querySelector('#viewTabs [data-v="perf"]').click() },
  ];
  const [focus, next] = running ? ['cut', `Cutting clips from ${running.channel}: ${pct}%`]
    : failed ? ['post', `${failed} post${failed === 1 ? '' : 's'} failed. Open Approved to retry.`]
    : issues ? ['qc', `${issues} clip${issues === 1 ? ' has' : 's have'} QC notes to look at.`]
    : review ? ['review', `${review} clip${review === 1 ? ' is' : 's are'} waiting for your review.`]
    : waiting ? ['post', `${waiting} approved clip${waiting === 1 ? ' is' : 's are'} ready to post.`]
    : st?.proposal ? ['learn', 'A new playbook is ready in Performance.']
    : ['input', 'All caught up. Paste a link to start the next video.'];
  $('loopNext').replaceChildren(h('b', {}, 'Next'), next);
  $('stages').replaceChildren(...S.map((s) => h('li', { class: `stage${s.k === focus ? ' focus' : ''}${s.warn ? ' warn' : ''}${s.pct != null ? ' live' : ''}` },
    h('button', { type: 'button', onclick: s.go, 'aria-current': s.k === focus ? 'step' : null },
      h('span', { class: 'node', 'aria-hidden': 'true' }),
      h('span', { class: 'sn' }, s.n, ' ', s.name),
      h('span', { class: 'sv' }, String(s.v), h('small', {}, s.unit)),
      h('span', { class: 'ss' }, s.sub),
      s.pct != null ? h('span', { class: 'sbar' }, h('i', { style: `width:${Math.max(3, s.pct)}%` })) : null))));
}

function renderClips() {
  renderLoop();
  const inView = (c, f) => f === 'all' || (f === 'qc' ? c.status !== 'rejected' && (c.qc_status === 'failed' || c.qc_status === 'warnings') : c.status === f);
  const list = state.clips.filter((c) => inView(c, state.filter));
  for (const b of $('filter').children) {
    const n = state.clips.filter((c) => inView(c, b.dataset.f)).length;
    b.classList.toggle('on', b.dataset.f === state.filter);
    b.textContent = `${b.textContent.replace(/ \(\d+\)$/, '')} (${n})`;
  }
  if (!list.length) {
    $('clips').replaceChildren(h('p', { class: 'none' }, state.clips.length ? 'Nothing here.' : 'No clips yet. Drop a video above to make some.'));
    return;
  }
  $('clips').replaceChildren(...list.map(clipCard));
}

// Lean list: one row per clip with what matters at a glance. Click a row to dig deeper and preview it.
const QC_SHORT = { passed: ['ok', '✓', 'QC passed'], warnings: ['warn', '!', 'QC warning'], failed: ['bad', '✕', 'QC failed'] };
function clipCard(c) {
  let posts = {};
  try { posts = JSON.parse(c.posts || '{}'); } catch {}
  const setStatus = async (s, override) => {
    try { await engine('clip-status', '--id', c.id, '--status', s, ...(override ? ['--override'] : [])); }
    catch (e) { toast(String(e)); return; }
    c.status = s;
    if (override) c.qc_override = 1;
    renderClips();
  };
  const qcFailed = c.qc_status === 'failed' && !c.qc_override;
  const open = state.openClip === c.id;
  const toggle = () => { state.openClip = open ? null : c.id; renderClips(); };
  const qc = QC_SHORT[c.qc_status];
  const ps = (state.posts || []).filter((p) => p.clip_id === c.id && p.status !== 'cancelled');
  const thumb = c.thumb
    ? h('img', { class: 'th', src: T.core.convertFileSrc(c.thumb), alt: '', loading: 'lazy' })
    : h('video', { class: 'th', src: `${T.core.convertFileSrc(c.path)}#t=1`, preload: 'metadata', muted: true, 'aria-hidden': 'true' });
  // The one next step for this clip, kept on the row so you rarely need to open it.
  // Only on a closed row: an open clip shows the same action in its details.
  const quick = open ? null : c.status === 'approved'
    ? (qcFailed ? null : (ps.length ? null : h('button', { type: 'button', class: 'q post', onclick: () => openPostDlg(c, posts) }, 'Post…')))
    : c.status === 'review' && !qcFailed ? h('button', { type: 'button', class: 'q ap', onclick: () => setStatus('approved') }, 'Approve') : null;
  const head = h('div', { class: 'rowHead' },
    h('button', { type: 'button', class: 'rowMain', 'aria-expanded': String(open), onclick: toggle },
      thumb,
      h('span', { class: 'rt' }, h('b', {}, c.title || c.id),
        h('span', { class: 'rs' }, `${Math.round(c.end - c.start)}s`, h('i', {}, '·'), c.type === 'Klap' ? 'made by Klap' : `${fmt(c.start)}–${fmt(c.end)}`,
          c.score != null ? [h('i', {}, '·'), `${c.type === 'Klap' ? 'virality' : 'score'} ${Number(c.score).toFixed(2)}`] : null)),
      h('span', { class: `qcb ${qc ? qc[0] : 'none'}`, title: qc ? qc[2] + (c.qc_override ? ' · approved anyway' : '') : 'QC not run' }, qc ? qc[1] : '–'),
      h('span', { class: 'pmarks' }, ...ps.map((p) => { const m = mark(p.platform); m.classList.add('mini', p.status); m.title = `${PLAT[p.platform]}: ${STATUS[p.status] || p.status}`; return m; })),
      h('span', { class: `pill ${c.status}` }, c.status === 'review' ? 'To review' : c.status[0].toUpperCase() + c.status.slice(1))),
    h('span', { class: 'quick' }, quick),
    h('button', { type: 'button', class: 'chev', 'aria-label': open ? 'Close details' : 'Open details', onclick: toggle }, open ? '−' : '+'));
  if (!open) return h('article', { class: 'clip row' }, head);

  const names = { tiktok: 'TikTok', instagram: 'Reels', youtube_shorts: 'Shorts' };
  const keys = Object.keys(names).filter((k) => posts[k]);
  const post = h('div', { class: 'post' }, keys.length ? posts[keys[0]] : 'No captions generated.');
  const tabs = h('div', { class: 'tabs' }, ...keys.map((k, i) => h('button', {
    type: 'button', class: i === 0 ? 'on' : '',
    onclick: (e) => { post.textContent = posts[k]; for (const b of tabs.children) b.classList.toggle('on', b === e.currentTarget); },
  }, names[k])));
  return h('article', { class: 'clip row open' }, head,
    h('div', { class: 'deep' },
      h('video', { src: T.core.convertFileSrc(c.path), poster: c.thumb ? T.core.convertFileSrc(c.thumb) : null, controls: true, preload: 'metadata', playsInline: true }),
      h('div', { class: 'body' },
        h('div', { class: 'meta' },
          c.type ? h('span', {}, c.type) : null,
          c.caption_style ? h('span', { class: 'tag', title: c.caption_exp ? 'In a caption style test' : 'Caption style' }, `${styleLabel('caption', c.caption_style)} captions${c.caption_exp ? ' · test' : ''}`) : null,
          c.hook_style ? h('span', { class: 'tag', title: c.hook_exp ? 'In a hook style test' : 'Hook style' }, `${styleLabel('hook', c.hook_style)} hook${c.hook_exp ? ' · test' : ''}`) : null),
        c.hook ? h('p', {}, h('span', { class: 'k' }, 'Hook'), c.hook) : null,
        c.reason ? h('p', { class: 'muted small' }, h('span', { class: 'k' }, 'Why'), c.reason) : null,
        qcBlock(c),
        tabs, post,
        postChips(c),
        h('div', { class: 'acts' },
          c.status === 'approved' ? (qcFailed
            ? h('button', { type: 'button', class: 'ap anyway', title: 'This clip failed QC after it was approved. Approve it anyway to post it.', onclick: () => setStatus('approved', true) }, 'Approve anyway to post')
            : h('button', { type: 'button', class: 'post', onclick: () => openPostDlg(c, posts) }, 'Post…')) : null,
          c.status !== 'approved' ? (qcFailed
            ? h('button', { type: 'button', class: 'ap anyway', title: 'This clip failed QC. Approving it anyway lets it be posted.', onclick: () => setStatus('approved', true) }, 'Approve anyway')
            : h('button', { type: 'button', class: 'ap', onclick: () => setStatus('approved') }, 'Approve')) : null,
          c.status !== 'rejected' ? h('button', { type: 'button', class: 'rj', onclick: () => setStatus('rejected') }, 'Reject') : null,
          c.status !== 'review' ? h('button', { type: 'button', onclick: () => setStatus('review') }, 'Back to review') : null,
          h('button', { type: 'button', onclick: async () => { try { await navigator.clipboard.writeText(post.textContent); toast('Caption copied'); } catch { toast('Copy failed'); } } }, 'Copy caption'),
          h('button', { type: 'button', onclick: () => invoke('reveal', { path: c.path }) }, 'Show in Finder')))));
}

const QC_ICON = { pass: '✓', warn: '!', fail: '✕' };
function qcBlock(c) {
  let q = null;
  try { q = JSON.parse(c.qc || 'null'); } catch {}
  if (!q) {
    return h('div', { class: 'qc' }, 'QC: not checked',
      h('button', { type: 'button', class: 'ghost sm run', onclick: async (e) => {
        e.currentTarget.disabled = true; e.currentTarget.textContent = 'Checking…';
        try { await engine('qc', '--clip', c.id); } catch (err) { toast(String(err)); }
        await loadClips();
      } }, 'Run checks'));
  }
  const bad = q.checks.filter((x) => x.status !== 'pass');
  const fails = bad.filter((x) => x.status === 'fail'), warns = bad.filter((x) => x.status === 'warn');
  const head = q.status === 'passed' ? `✓ QC passed: all ${q.checks.length} checks`
    : q.status === 'failed' ? `✕ QC failed: ${fails.map((x) => x.label).join(', ')}${warns.length ? ` (and ${warns.length} warning${warns.length > 1 ? 's' : ''})` : ''}`
    : `! ${warns.length} QC warning${warns.length > 1 ? 's' : ''}: ${warns.map((x) => x.label).join(', ')}`;
  const order = { fail: 0, warn: 1, pass: 2 };
  return h('details', { class: `qc ${q.status}`, open: q.status === 'failed' && !c.qc_override && c.status !== 'rejected' },
    h('summary', {}, head, c.qc_override ? ' · approved anyway' : ''),
    h('ul', {}, ...[...q.checks].sort((a, b) => order[a.status] - order[b.status]).map((x) =>
      h('li', { class: x.status }, h('span', { class: 'i', 'aria-label': x.status }, QC_ICON[x.status]), h('b', {}, x.label), h('span', {}, x.detail)))));
}

$('filter').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  state.filter = b.dataset.f;
  renderClips();
});

// ---------- workspace dialog ----------
function openClientDlg(edit) {
  const c = edit ? state.current : null;
  $('clientDlgTitle').textContent = c ? 'Edit workspace' : 'New workspace';
  $('cName').value = c?.name || '';
  $('cCode').value = c?.code || '';
  $('cCode').readOnly = !!c;
  $('cColor').value = c?.color || '#c8371e';
  $('cCap').value = c?.caption_color || '#ffffff';
  $('cHi').value = c?.highlight_color || '#ffd400';
  $('cAuth').value = c?.authorisation || '';
  $('cCapStyle').replaceChildren(...state.styles.caption.map((s) => h('option', { value: s.id, title: s.about }, s.label)));
  $('cCapStyle').value = c?.caption_style || 'bold';
  $('cHookStyle').replaceChildren(h('option', { value: '' }, "Grok's choice"), ...state.styles.hook.map((s) => h('option', { value: s.id, title: s.about }, s.label)));
  $('cHookStyle').value = c?.hook_style || '';
  $('cHookOn').checked = c ? c.hook_overlay !== 0 : true;
  $('cKids').checked = !!c?.kids;
  $('cLayout').value = c?.layout || '';
  $('clientErr').textContent = '';
  $('clientDlg').showModal();
}
$('addClient').addEventListener('click', () => openClientDlg(false));
$('emptyAdd').addEventListener('click', () => openClientDlg(false));
$('editClient').addEventListener('click', () => openClientDlg(true));
$('clientCancel').addEventListener('click', () => $('clientDlg').close());
$('cName').addEventListener('input', () => {
  if (!$('cCode').readOnly) $('cCode').value = $('cName').value.replace(/[^A-Za-z0-9]/g, '').toUpperCase().slice(0, 8);
});
$('clientForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const r = await engine('client-save', '--code', $('cCode').value, '--name', $('cName').value.trim(),
      '--color', $('cColor').value, '--caption-color', $('cCap').value, '--highlight-color', $('cHi').value,
      '--authorisation', $('cAuth').value.trim(), '--caption-style', $('cCapStyle').value,
      '--hook-style', $('cHookStyle').value, '--hook-overlay', $('cHookOn').checked ? 'on' : 'off', '--kids', $('cKids').checked ? 'on' : 'off', '--layout', $('cLayout').value);
    $('clientDlg').close();
    await loadClients(r.code);
  } catch (err) { $('clientErr').textContent = String(err); }
});

// ---------- settings dialog ----------
$('openSettings').addEventListener('click', () => {
  const s = state.settings;
  $('sKey').value = '';
  $('sKeyClear').checked = false;
  $('sEngine').value = s.clip_engine || 'local';
  $('sKlap').value = '';
  $('sKlapClear').checked = false;
  $('sModel').value = s.grok_model || '';
  $('sLib').value = s.library || '';
  $('sCount').value = s.clip_count;
  $('sMin').value = s.min_len;
  $('sMax').value = s.max_len;
  $('sWhisper').value = s.whisper_model || '';
  $('sReframe').value = s.reframe || 'speaker';
  for (const id of ['aYtId', 'aYtSec', 'aTtKey', 'aTtSec']) $(id).value = '';
  $('bgState').textContent = '';
  loadScheduler().then(() => {
    const st = state.scheduler;
    if (!st) return;
    $('sBg').checked = st.on; $('sNotify').checked = st.notify;
    $('sBg').dataset.was = String(st.on); $('sNotify').dataset.was = String(st.notify);
    $('bgState').textContent = schedulerText(st);
  });
  engine('apps-get').then((a) => {
    $('appsState').textContent = `YouTube app: ${a.youtube ? 'saved' : 'not set'}. TikTok app: ${a.tiktok ? 'saved' : 'not set'}.`;
    $('klapState').textContent = a.klap ? 'saved in your Keychain' : 'not set';
    $('sKlap').dataset.saved = String(!!a.klap);
    $('ttRedirect').textContent = a.tiktok_redirect;
  }).catch(() => {});
  $('setErr').textContent = '';
  $('setDlg').showModal();
});
$('setCancel').addEventListener('click', () => $('setDlg').close());
$('sLibPick').addEventListener('click', async () => { const p = await invoke('pick_folder'); if (p) $('sLib').value = p; });
$('setForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    if (+$('sMin').value >= +$('sMax').value) throw 'Min seconds must be below max seconds.';
    const klapKey = $('sKlap').value.trim(), klapClear = $('sKlapClear').checked;
    if ($('sEngine').value === 'klap' && (klapClear || (!klapKey && $('sKlap').dataset.saved !== 'true'))) throw 'Add your Klap API key, or make clips on this Mac.';
    if (klapClear) await engineIn({ clear: true }, 'apps-set', '--platform', 'klap');
    else if (klapKey) await engineIn({ api_key: klapKey }, 'apps-set', '--platform', 'klap');
    if ($('sKeyClear').checked) await invoke('set_api_key', { key: '' });
    else if ($('sKey').value.trim()) await invoke('set_api_key', { key: $('sKey').value.trim() });
    const pairs = { grok_model: $('sModel').value.trim(), library: $('sLib').value.trim(), clip_count: $('sCount').value,
      min_len: $('sMin').value, max_len: $('sMax').value, whisper_model: $('sWhisper').value.trim(), reframe: $('sReframe').value, clip_engine: $('sEngine').value };
    for (const [k, v] of Object.entries(pairs)) if (v) await engine('settings-set', k, v);
    const yt = [$('aYtId').value.trim(), $('aYtSec').value.trim()], tt = [$('aTtKey').value.trim(), $('aTtSec').value.trim()];
    if (yt[0] || yt[1]) await engineIn({ client_id: yt[0], client_secret: yt[1] }, 'apps-set', '--platform', 'youtube');
    if (tt[0] || tt[1]) await engineIn({ client_key: tt[0], client_secret: tt[1] }, 'apps-set', '--platform', 'tiktok');
    const bg = $('sBg').checked, nt = $('sNotify').checked;
    if (String(bg) !== $('sBg').dataset.was || String(nt) !== $('sNotify').dataset.was) {
      state.scheduler = await engine('scheduler-set', '--state', bg ? 'on' : 'off', '--notify', nt ? 'on' : 'off');
      if (bg && String(bg) !== $('sBg').dataset.was) toast('Background running is on. macOS may show a "Background item added" notice.');
    }
    state.settings = (await engine('init')).settings;
    $('fCount').value = state.settings.clip_count;
    if (state.src?.kind === 'url') srcMsg(srcHint());
    await refreshKey();
    $('setDlg').close();
    toast('Settings saved');
  } catch (err) { $('setErr').textContent = String(err); }
});

// ---------- background scheduler ----------
async function loadScheduler() {
  try { state.scheduler = await engine('scheduler-status'); } catch { state.scheduler = null; }
  if (state.scheduler) $('postNote').textContent = state.scheduler.on && !state.scheduler.problem
    ? 'YouTube schedules on its own servers. TikTok and Reels posts go out in the background, even with Watermelon Seeds closed, while the Mac is awake.'
    : 'YouTube schedules on its own servers. Scheduled TikTok and Reels posts go out while Watermelon Seeds is open (or turn on background running in Settings).';
}

function ago(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : new Date(ts * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

function schedulerText(st) {
  const awake = 'Runs only while the Mac is awake; a run missed during sleep happens when it wakes.';
  if (!st.on) return `Off. Scheduled TikTok and Reels posts go out only while the app is open, and stats refresh only then. ${awake}`;
  if (st.problem) return st.problem;
  let last = "Hasn't run yet.";
  if (st.last) {
    const s = st.summary || {}, bits = [];
    if (s.sent) bits.push(`${s.sent} posted`);
    if (s.failed) bits.push(`${s.failed} failed`);
    if (s.stats) bits.push(`stats for ${s.stats} post${s.stats === 1 ? '' : 's'}`);
    if (s.tests) bits.push(`${s.tests} test result${s.tests === 1 ? '' : 's'}`);
    if (s.playbooks) bits.push('a playbook suggestion');
    last = `Last run ${ago(st.last)}: ${bits.length ? bits.join(', ') : 'nothing due'}${s.errors?.length ? `. Problem: ${s.errors[0]}` : ''}.`;
  }
  return `On: runs every ${Math.round(st.interval / 60)} minutes, also when the app is closed. ${last} ${awake}`;
}

// ---------- accounts ----------
// One card per platform: brand mark, handle, status, and Connect when it's missing.
const BRAND = {
  instagram: { name: 'Instagram Reels', note: 'Posts go live', svg: '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.3" cy="6.7" r="1" fill="currentColor" stroke="none"/>' },
  tiktok: { name: 'TikTok', note: 'Drafts to your Inbox', svg: '<path d="M14 3v11.5a3.5 3.5 0 1 1-3.5-3.5"/><path d="M14 3c.5 2.6 2.2 4.3 5 4.6"/>' },
  youtube: { name: 'YouTube Shorts', note: 'Private uploads for now', svg: '<rect x="2.5" y="5.5" width="19" height="13" rx="4"/><path d="M10.2 9.3v5.4l4.6-2.7z" fill="currentColor"/>' },
};
const ORDER = ['instagram', 'tiktok', 'youtube'];
function mark(p) {
  const s = h('span', { class: `bmark ${p}`, 'aria-hidden': 'true' });
  s.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${BRAND[p].svg}</svg>`;
  return s;
}
async function connect(p, btn) {
  if (!state.current) return;
  if (p === 'instagram') { $('igToken').value = ''; $('igUser').value = ''; $('igErr').textContent = ''; $('igDlg').showModal(); return; }
  toast(`Finish signing in to ${PLAT[p]} in your browser…`);
  btn.disabled = true;
  try {
    const r = await engine('connect', '--client', state.current.code, '--platform', p);
    toast(`Connected ${r.name}`);
    await loadAccounts();
  } catch (err) { toast(String(err)); } finally { btn.disabled = false; }
}
async function loadAccounts() {
  if (!state.current) return;
  state.accounts = await engine('accounts', '--client', state.current.code);
  $('acctList').replaceChildren(...ORDER.map((p) => {
    const mine = state.accounts.filter((a) => a.platform === p);
    const B = BRAND[p];
    if (!mine.length) {
      return h('div', { class: `acct off ${p}` }, mark(p),
        h('div', { class: 'ai' }, h('b', {}, B.name), h('span', { class: 'st' }, 'Not connected')),
        h('button', { type: 'button', class: 'conn', onclick: (e) => connect(p, e.currentTarget) }, 'Connect'));
    }
    return h('div', { class: `acct ${p}` }, mark(p),
      h('div', { class: 'ai' }, h('b', {}, B.name), h('span', { class: 'hd' }, mine.map((a) => a.name).join(', ')),
        h('span', { class: 'st' }, h('i', {}), B.note)),
      ...mine.map((a) => h('button', { type: 'button', class: 'x', title: `Disconnect ${a.name}`, 'aria-label': `Disconnect ${a.name}`, onclick: async () => {
        if (!confirm(`Disconnect ${a.name} from ${B.name}?`)) return;
        await engine('disconnect', '--id', a.id); toast(`Disconnected ${a.name}`); await loadAccounts();
      } }, '×')));
  }));
  renderLoop();
}

$('igCancel').addEventListener('click', () => $('igDlg').close());
$('igForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const r = await engineIn({ token: $('igToken').value.trim(), username: $('igUser').value.trim() }, 'connect', '--client', state.current.code, '--platform', 'instagram');
    $('igDlg').close(); toast(`Connected ${r.name}`); await loadAccounts();
  } catch (err) { $('igErr').textContent = String(err); }
});

// ---------- posts ----------
async function loadPosts() {
  if (!state.current) return;
  state.posts = await engine('posts', '--client', state.current.code);
}

const STATUS = { queued: 'queued', posting: 'posting…', posted: 'posted', scheduled: 'scheduled', draft: 'in drafts', processing: 'processing', failed: 'failed', cancelled: 'cancelled' };
function postChips(c) {
  const ps = state.posts.filter((p) => p.clip_id === c.id && p.status !== 'cancelled');
  if (!ps.length) return null;
  return h('div', { class: 'chips' }, ...ps.map((p) => {
    let when = '';
    if (p.status === 'queued' && p.scheduled_at * 1000 > Date.now() + 60000) when = ' ' + new Date(p.scheduled_at * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
    const label = `${PLAT[p.platform]}: ${STATUS[p.status] || p.status}${when}${p.views != null ? ` · ${fmtN(p.views)} views` : ''}`;
    const title = p.error || p.note || p.account_name || '';
    if (p.url) return h('button', { type: 'button', class: `chip ${p.status}`, title, onclick: () => invoke('open_url', { url: p.url }) }, label + ' ↗');
    if (p.status === 'failed') return h('button', { type: 'button', class: 'chip failed', title: `${title} (click to retry)`, onclick: async () => {
      await engine('post-retry', '--id', p.id); runDue();
    } }, label + ' · retry');
    if (p.status === 'queued') return h('button', { type: 'button', class: 'chip queued', title: 'Click to cancel', onclick: async () => {
      await engine('post-cancel', '--id', p.id); await loadPosts(); renderClips();
    } }, label + ' · cancel');
    if (p.status === 'draft' && p.platform === 'tiktok') return h('button', { type: 'button', class: 'chip draft', title: 'Posted it from the TikTok app? Click to link the video so its views are tracked', onclick: () => {
      linkCtx = p; $('linkUrl').value = ''; $('linkErr').textContent = ''; $('linkDlg').showModal();
    } }, label + ' · link video');
    return h('span', { class: `chip ${p.status}`, title }, label);
  }));
}

async function runDue() {
  if (state.posting) return;
  state.posting = true;
  try { await invoke('start_job', { args: ['run-due'] }); } catch (e) { state.posting = false; toast(String(e)); }
  setTimeout(() => { state.posting = false; }, 15 * 60 * 1000); // safety net
}
setInterval(runDue, 60 * 1000);

// ---------- post dialog ----------
let postCtx = null;
function openPostDlg(c, captions) {
  postCtx = c;
  $('postErr').textContent = '';
  $('postClipTitle').textContent = c.title || c.id;
  document.querySelector('input[name=when][value=now]').checked = true;
  const d = new Date(Date.now() + 3600e3); d.setMinutes(0, 0, 0);
  $('postAt').value = new Date(d - d.getTimezoneOffset() * 60e3).toISOString().slice(0, 16);
  const done = new Set(state.posts.filter((p) => p.clip_id === c.id && !['failed', 'cancelled'].includes(p.status)).map((p) => p.account_id));
  const accts = state.accounts.filter((a) => !done.has(a.id));
  if (!accts.length) {
    $('postTargets').replaceChildren(h('p', { class: 'muted' }, state.accounts.length ? 'Already posted to every connected account.' : 'Connect an account for this workspace first (top of the page).'));
  } else {
    $('postTargets').replaceChildren(...accts.map((a) => targetBox(a, c, captions)));
  }
  showBestTimes();
  $('postDlg').showModal();
}

function targetBox(a, c, cap) {
  const box = h('div', { class: 'tgt off', 'data-account': a.id, 'data-platform': a.platform });
  const on = h('input', { type: 'checkbox', onchange: () => { box.classList.toggle('off', !on.checked); if (on.checked && a.platform === 'tiktok') loadCreator(box, a); } });
  box.append(h('label', { class: 'head check' }, on, `${PLAT[a.platform]}`, h('small', {}, a.name)));
  const ta = (name, val, rows = 3) => h('textarea', { name, rows: String(rows) }, val || '');
  if (a.platform === 'youtube') {
    box.append(
      h('label', {}, 'Title', h('input', { name: 'title', value: (cap.youtube_shorts || c.title || '').slice(0, 100), maxlength: '100' })),
      h('label', {}, 'Description', ta('description', `${c.title || ''}\n\n${cap.tiktok || ''}`.trim())),
      h('label', {}, 'Visibility', h('select', { name: 'privacy' }, ...['public', 'unlisted', 'private'].map((v) => h('option', { value: v }, v[0].toUpperCase() + v.slice(1))))));
  } else if (a.platform === 'instagram') {
    box.append(h('label', {}, 'Caption', ta('caption', cap.instagram || c.title)),
      h('div', { class: 'opts' }, h('label', {}, h('input', { type: 'checkbox', name: 'share_to_feed', checked: true }), 'Also show on profile grid')));
  } else {
    box.append(
      h('div', { class: 'opts' },
        h('label', {}, h('input', { type: 'radio', name: `mode${a.id}`, value: 'inbox', checked: true }), 'Send to TikTok drafts (finish in the app)'),
        h('label', {}, h('input', { type: 'radio', name: `mode${a.id}`, value: 'direct' }), 'Post directly')),
      h('label', {}, 'Caption', ta('caption', cap.tiktok || c.title)),
      h('div', { class: 'direct', hidden: true },
        h('label', {}, 'Who can view', h('select', { name: 'privacy', required: false }, h('option', { value: '' }, 'Loading options…'))),
        h('div', { class: 'opts' },
          h('label', {}, h('input', { type: 'checkbox', name: 'allow_comment', checked: true }), 'Comments'),
          h('label', {}, h('input', { type: 'checkbox', name: 'allow_duet', checked: true }), 'Duet'),
          h('label', {}, h('input', { type: 'checkbox', name: 'allow_stitch', checked: true }), 'Stitch')),
        h('div', { class: 'opts' },
          h('label', {}, h('input', { type: 'checkbox', name: 'own_brand' }), 'Promotes my own brand'),
          h('label', {}, h('input', { type: 'checkbox', name: 'branded' }), 'Branded content (paid partnership)')),
        h('p', { class: 'consent' }, "By posting, you agree to TikTok's Music Usage Confirmation (and Branded Content Policy for branded content).")));
    box.addEventListener('change', (e) => {
      if (e.target.name === `mode${a.id}`) box.querySelector('.direct').hidden = e.target.value !== 'direct';
    });
  }
  return box;
}

async function loadCreator(box, a) {
  if (box.dataset.loaded) return;
  box.dataset.loaded = '1';
  const sel = box.querySelector('select[name=privacy]');
  try {
    const info = await engine('tiktok-creator', '--account', a.id);
    const names = { PUBLIC_TO_EVERYONE: 'Everyone', MUTUAL_FOLLOW_FRIENDS: 'Friends', FOLLOWER_OF_CREATOR: 'Followers', SELF_ONLY: 'Only me' };
    sel.replaceChildren(h('option', { value: '' }, 'Choose…'), ...(info.privacy_level_options || []).map((v) => h('option', { value: v }, names[v] || v)));
    if (info.creator_nickname) box.querySelector('.head small').textContent = info.creator_nickname;
  } catch (e) { sel.replaceChildren(h('option', { value: '' }, 'Could not load options')); box.dataset.loaded = ''; }
}

$('postCancel').addEventListener('click', () => $('postDlg').close());
$('postForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const later = document.querySelector('input[name=when]:checked').value === 'later';
  const at = later ? new Date($('postAt').value).getTime() / 1000 : 0;
  if (later && !(at > Date.now() / 1000 + 120)) { $('postErr').textContent = 'Pick a time at least a few minutes from now.'; return; }
  const targets = [];
  for (const box of document.querySelectorAll('#postTargets .tgt:not(.off)')) {
    const g = (n) => box.querySelector(`[name=${n}]`);
    const t = { account: +box.dataset.account, scheduled_at: at || null };
    const p = box.dataset.platform;
    if (p === 'youtube') Object.assign(t, { title: g('title').value.trim(), description: g('description').value, privacy: g('privacy').value });
    if (p === 'instagram') Object.assign(t, { caption: g('caption').value, share_to_feed: g('share_to_feed').checked });
    if (p === 'tiktok') {
      const mode = box.querySelector(`input[name=mode${t.account}]:checked`).value;
      Object.assign(t, { mode, caption: g('caption').value });
      if (mode === 'direct') {
        if (!g('privacy').value) { $('postErr').textContent = 'Choose who can view the TikTok post.'; return; }
        Object.assign(t, { privacy: g('privacy').value, disable_comment: !g('allow_comment').checked, disable_duet: !g('allow_duet').checked,
          disable_stitch: !g('allow_stitch').checked, own_brand: g('own_brand').checked, branded: g('branded').checked });
      }
    }
    if (p === 'youtube' && !t.title) { $('postErr').textContent = 'YouTube needs a title.'; return; }
    targets.push(t);
  }
  if (!targets.length) { $('postErr').textContent = 'Tick at least one account.'; return; }
  try {
    await engineIn({ targets }, 'post-create', '--clip', postCtx.id);
    $('postDlg').close();
    toast(later ? 'Scheduled' : 'Posting…');
    await loadPosts(); renderClips();
    state.posting = false;
    runDue();
  } catch (err) { $('postErr').textContent = String(err); }
});

// ---------- performance ----------
const nf = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });
function fmtN(n) { return n == null ? '–' : nf.format(n); }
const pct = (x) => (x == null ? '–' : `${(x * 100).toFixed(1)}%`);
const PLAT_LONG = { youtube: 'YouTube Shorts', tiktok: 'TikTok', instagram: 'Instagram Reels' };
state.view = 'clips';

$('viewTabs').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-v]');
  if (!b) return;
  state.view = b.dataset.v;
  for (const x of $('viewTabs').children) { x.classList.toggle('on', x === b); x.setAttribute('aria-selected', String(x === b)); }
  $('clipsView').hidden = state.view !== 'clips';
  $('perfView').hidden = state.view !== 'perf';
  if (state.view === 'perf') { loadPerf(); renderStrategy(); renderTests(); }
});

async function collect(force) {
  if (state.collecting) return;
  state.collecting = true;
  const args = ['collect-metrics'];
  if (force && state.current) args.push('--client', state.current.code, '--force');
  try { await invoke('start_job', { args }); } catch (e) { state.collecting = false; toast(String(e)); }
  setTimeout(() => { state.collecting = false; }, 10 * 60 * 1000);
}
$('perfRefresh').addEventListener('click', () => { $('perfUpdated').textContent = 'Fetching stats…'; collect(true); });
setTimeout(() => collect(false), 5000);
setInterval(() => collect(false), 30 * 60 * 1000);

async function loadPerf() {
  if (!state.current) return;
  let d;
  try { d = await engine('perf', '--client', state.current.code); } catch (e) { toast(String(e)); return; }
  const t = d.totals;
  $('perfUpdated').textContent = t.updated ? `Stats updated ${new Date(t.updated * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}. Refreshed hourly for a post's first day, then less often.` : 'No stats yet.';
  const tile = (k, v, dtext, cls = '') => h('div', { class: 'tile' }, h('div', { class: 'k' }, k), h('div', { class: 'v' }, v), dtext ? h('div', { class: `d ${cls}` }, dtext) : null);
  $('perfTiles').replaceChildren(
    tile('Total views', fmtN(t.views), `${t.tracked} of ${t.posts} posts tracked`),
    tile('Median views at 24 hours', fmtN(t.median_v24h), t.rated ? `across ${t.rated} posts` : 'needs posts a day old'),
    tile('Engagement rate', pct(t.engagement), 'likes, comments, shares, saves ÷ views'),
    ...d.followers.map((f) => tile(`${PLAT[f.platform]} followers · ${f.name}`, fmtN(f.followers),
      f.change_7d ? `${f.change_7d > 0 ? '+' : ''}${fmtN(f.change_7d)} in 7 days` : 'no change yet', f.change_7d > 0 ? 'up' : '')));

  $('perfInsights').replaceChildren(h('h3', {}, "What's working"), d.insights.length
    ? h('ul', {}, ...d.insights.map((i) => h('li', {}, i.text)))
    : h('p', { class: 'muted small' }, t.rated < 6
      ? 'Patterns appear once enough posts are 24 hours old (at least 3 in a group). Keep posting and check back.'
      : 'No group stands out yet: nothing beats the median by more than 20% with at least 3 posts.'));

  $('perfBreakdowns').replaceChildren(...(t.rated ? d.breakdowns.filter((b) => b.groups.length).map((b) => {
    const max = Math.max(...b.groups.map((g) => g.median_v24h), 1);
    return h('div', { class: 'bdc' }, h('h3', {}, b.name), h('p', { class: 'sub' }, 'Median views at 24 hours'),
      ...b.groups.map((g) => h('div', { class: 'brow', title: `${g.label}: median ${g.median_v24h.toLocaleString()} views at 24 hours · engagement ${pct(g.engagement)} · ${g.n} post${g.n === 1 ? '' : 's'}` },
        h('span', { class: 'lab' }, g.label),
        h('span', { class: 'trk' }, h('i', { style: `width:${(g.median_v24h / max) * 100}%` })),
        h('span', { class: 'val' }, fmtN(g.median_v24h), h('small', {}, ` · ${g.n} post${g.n === 1 ? '' : 's'}`)))));
  }) : [h('p', { class: 'empty2' }, 'Comparisons by platform, niche, moment type, length and posting time appear once posts are 24 hours old.')]));

  const cols = ['Clip', 'Platform', 'Posted', '1 hour', '24 hours', '7 days', 'Views', 'Likes', 'Comments', 'Shares', 'Engagement'];
  $('perfTable').replaceChildren(h('thead', {}, h('tr', {}, ...cols.map((c) => h('th', { scope: 'col' }, c)))),
    h('tbody', {}, ...(d.posts.length ? d.posts.map((r) => h('tr', {},
      h('td', { title: r.title }, r.url ? h('a', { onclick: () => invoke('open_url', { url: r.url }) }, r.title) : r.title),
      h('td', {}, PLAT_LONG[r.platform]),
      h('td', {}, new Date(r.posted_at * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })),
      h('td', {}, fmtN(r.v1h)), h('td', {}, fmtN(r.v24h)), h('td', {}, fmtN(r.v7d)), h('td', {}, fmtN(r.views)),
      h('td', {}, fmtN(r.likes)), h('td', {}, fmtN(r.comments)), h('td', {}, fmtN(r.shares)), h('td', {}, pct(r.engagement))))
      : [h('tr', {}, h('td', { colspan: String(cols.length), class: 'empty2' }, 'No posted clips yet.'))])));
}

let linkCtx = null;
$('linkCancel').addEventListener('click', () => $('linkDlg').close());
$('linkForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    await engine('post-link', '--id', linkCtx.id, '--url', $('linkUrl').value.trim());
    $('linkDlg').close(); toast('Linked. Stats will appear after the next refresh.');
    await loadPosts(); renderClips(); collect(true);
  } catch (err) { $('linkErr').textContent = String(err); }
});

// ---------- strategy (the learning loop) ----------
async function loadStrategy() {
  if (!state.current) return;
  try { state.strategy = await engine('strategy', '--client', state.current.code); } catch { state.strategy = null; return; }
  const st = state.strategy;
  $('perfDot').hidden = !st.proposal;
  const act = st.active;
  $('pbLine').hidden = !act;
  if (act) $('pbLine').replaceChildren(h('b', {}, 'Playbook on: '), act.data.recs.map((r) => r.title).join(' · '), '. New clips follow it, with one per video kept for exploration.');
  renderLoop();
  if (state.view === 'perf') renderStrategy();
}

function recList(recs, checkable) {
  return h('ul', { class: 'recs' }, ...recs.map((r) => h('li', {},
    checkable ? h('input', { type: 'checkbox', checked: true, 'data-rec': r.id, 'aria-label': r.title }) : h('span', {}),
    h('div', {}, h('b', {}, r.title), h('span', {}, r.detail)))));
}

function renderStrategy() {
  const st = state.strategy;
  const box = $('perfStrategy');
  if (!st) { box.hidden = true; return; }
  box.hidden = false;
  const day = (t) => new Date(t * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' });
  const check = h('button', { type: 'button', class: 'ghost sm', onclick: async () => {
    const r = await engine('strategy-propose', '--client', state.current.code, '--force');
    toast(r.created ? 'New playbook suggestion below' : r.reason);
    await loadStrategy();
  } }, 'Check for new suggestions');
  const parts = [];
  if (st.proposal) {
    const p = st.proposal;
    const list = recList(p.data.recs, true);
    parts.push(h('h3', {}, 'Suggested playbook'),
      h('p', { class: 'basis' }, `Based on ${p.basis.rated} posts with 24-hour numbers, ${day(p.basis.from)} to ${day(p.basis.to)}. Untick anything you don't want.`),
      list,
      h('div', { class: 'row' },
        h('button', { type: 'button', class: 'primary', onclick: async () => {
          const keep = [...list.querySelectorAll('input[data-rec]:checked')].map((i) => i.dataset.rec);
          try { await engineIn({ keep }, 'strategy-decide', '--id', p.id, '--action', 'approve'); toast('Playbook on. New clips will follow it.'); await loadStrategy(); }
          catch (e) { toast(String(e)); }
        } }, 'Use this playbook'),
        h('button', { type: 'button', class: 'ghost', onclick: async () => { await engine('strategy-decide', '--id', p.id, '--action', 'dismiss'); await loadStrategy(); } }, 'Dismiss')));
  }
  if (st.active) {
    const a = st.active, im = st.impact;
    let impact = 'Results from clips made with this playbook appear once they are 24 hours old.';
    if (im && im.with >= 3 && im.before >= 3) {
      const ratio = im.median_with / Math.max(1, im.median_before);
      impact = `Clips made with it: median ${fmtN(im.median_with)} views at 24 hours (${im.with} posts) vs ${fmtN(im.median_before)} before (${im.before} posts), ${ratio >= 1 ? `${ratio.toFixed(1)}× better` : `${(1 / ratio).toFixed(1)}× worse`}.`;
    } else if (im && im.with) impact = `${im.with} post${im.with === 1 ? '' : 's'} made with it so far; a comparison needs at least 3.`;
    parts.push(h('h3', {}, st.proposal ? 'Current playbook' : 'Playbook on'),
      h('p', { class: 'basis' }, `Since ${day(a.decided)}, learned from ${a.basis.rated} posts.`),
      recList(a.data.recs, false),
      h('p', { class: 'impact' }, impact),
      h('div', { class: 'row' }, st.proposal ? null : check,
        h('button', { type: 'button', class: 'ghost sm', onclick: async () => { await engine('strategy-off', '--client', state.current.code); toast('Playbook off'); await loadStrategy(); } }, 'Turn off')));
  }
  if (!st.proposal && !st.active) {
    parts.push(h('h3', {}, 'Playbook'),
      h('p', { class: 'basis' }, st.rated < st.min_rated
        ? `Watermelon Seeds learns what works for this workspace and suggests a playbook for picking clips, lengths and posting times. It needs ${st.min_rated} posts with 24-hour numbers; you have ${st.rated}.`
        : 'No suggestion yet: nothing stands out clearly enough in the results so far.'),
      h('div', { class: 'row' }, check));
  }
  box.className = `panel strat${st.proposal ? ' proposed' : ''}`;
  box.replaceChildren(...parts);
}

async function autoPropose() {
  if (!state.current) return;
  try {
    const r = await engine('strategy-propose', '--client', state.current.code);
    if (r.created) toast('New playbook suggestion in Performance');
  } catch {}
  await loadStrategy();
}

async function showBestTimes() {
  const hint = $('bestHint');
  hint.hidden = true;
  if (!state.current) return;
  let bt;
  try { bt = await engine('best-times', '--client', state.current.code); } catch { return; }
  const known = Object.entries(bt).filter(([, v]) => v.at);
  if (!known.length) return;
  const label = (b) => b.split(' (')[0].toLowerCase();
  const soonest = Math.min(...known.map(([, v]) => v.at));
  hint.replaceChildren('Best times from your results: ', known.map(([p, v]) => `${PLAT[p]} ${label(v.bucket)}`).join(', '), '.',
    h('button', { type: 'button', class: 'ghost sm', onclick: () => {
      const d = new Date(soonest * 1000);
      $('postAt').value = new Date(d - d.getTimezoneOffset() * 60e3).toISOString().slice(0, 16);
      document.querySelector('input[name=when][value=later]').checked = true;
    } }, `Use ${new Date(soonest * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })}`));
  hint.hidden = false;
}

// ---------- A/B tests (hook and caption styles) ----------
const KIND = { hook: 'Hook style', caption: 'Caption style' };
function styleLabel(kind, id) { return id === 'klap' ? 'Klap' : (state.styles?.[kind] || []).find((s) => s.id === id)?.label || id; }

async function loadTests() {
  if (!state.current) return;
  try { state.tests = await engine('experiments', '--client', state.current.code); } catch { state.tests = null; }
  if (state.view === 'perf') renderTests();
}

async function checkTests() {
  if (!state.current) return;
  try {
    const r = await engine('experiments-check', '--client', state.current.code);
    if (r.concluded.some((c) => c.client === state.current.code)) { toast('A test has a result in Performance'); $('perfDot').hidden = false; }
  } catch {}
  await loadTests();
}

function testTable(kind, live, leaderOk) {
  const best = Math.max(...live.arms.map((a) => a.lift || 0));
  return h('table', { class: 'ttable' },
    h('tr', {}, h('th', {}, 'Style'), h('th', {}, 'Clips made'), h('th', {}, 'With 24-hour numbers'), h('th', { title: "Each clip's 24-hour views compared with its platform's usual, averaged across the style's clips" }, 'Views vs usual')),
    ...live.arms.map((a) => h('tr', {},
      h('td', {}, a.label), h('td', {}, String(a.made)), h('td', {}, String(a.rated)),
      h('td', { class: leaderOk && a.lift === best ? 'lead' : '' }, a.lift == null ? '–' : `${a.lift.toFixed(2)}×`))));
}

function testBlock(kind, run, fin) {
  const cur = state.current;
  const day = (t) => new Date(t * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' });
  if (fin) {
    const r = fin.result, v = r.verdict;
    return h('div', { class: 'test done' },
      h('h4', {}, `${KIND[kind]} test finished: ${fin.variants.map((x) => styleLabel(kind, x)).join(' vs ')}`),
      h('p', { class: 'status' }, r.text),
      testTable(kind, r, true),
      h('div', { class: 'row' },
        v.winner ? h('button', { type: 'button', class: 'primary', onclick: () => adoptTest(fin, v.winner) }, `Use ${styleLabel(kind, v.winner)} for new clips`) : null,
        h('button', { type: 'button', class: 'ghost', onclick: () => adoptTest(fin, '') }, v.winner ? 'Close without changing' : 'Close')));
  }
  if (run) {
    const note = kind === 'hook' && !state.hasKey ? h('p', { class: 'muted small' }, "No Grok key is set, so new clips can't join this test: Grok writes each clip's hook in its assigned style.") : null;
    return h('div', { class: 'test' },
      h('h4', {}, `${KIND[kind]} test: ${run.variants.map((x) => styleLabel(kind, x)).join(' vs ')}`),
      h('p', { class: 'basis' }, `Running since ${day(run.created)}. New clips take turns between these styles.`),
      testTable(kind, run.live, false),
      h('p', { class: 'status' }, run.live.text),
      note,
      h('div', { class: 'row' }, h('button', { type: 'button', class: 'ghost sm', onclick: async (e) => {
        const b = e.currentTarget;
        if (!b.dataset.sure) { b.dataset.sure = '1'; b.textContent = "Click again to stop: it won't pick a winner"; setTimeout(() => { delete b.dataset.sure; b.textContent = 'Stop test'; }, 4000); return; }
        await engine('experiment-stop', '--id', run.id); toast('Test stopped'); await loadTests();
      } }, 'Stop test')));
  }
  const now = kind === 'hook' ? (cur.hook_style ? `${styleLabel('hook', cur.hook_style)} hooks` : "Grok's choice of hook")
    : `${styleLabel('caption', cur.caption_style || 'bold')} captions`;
  return h('div', { class: 'test' },
    h('h4', {}, `${KIND[kind]}`),
    h('p', { class: 'basis' }, 'New clips use: ', h('b', {}, now), kind === 'hook' && cur.hook_overlay === 0 ? ' (hidden on screen)' : '', '. No test running.'),
    h('div', { class: 'row' }, h('button', { type: 'button', class: 'ghost sm', onclick: () => openTestDlg(kind) }, `Start a ${kind} test`)));
}

function renderTests() {
  const box = $('perfTests'), t = state.tests;
  if (!t) { box.hidden = true; return; }
  box.hidden = false;
  box.replaceChildren(
    h('h3', {}, 'A/B tests'),
    h('p', { class: 'basis' }, "Each new clip gets one of the styles being tested, keeping the groups even, so styles are compared across clips rather than by reposting one clip. Results are checked at 8, 16, 24, 32 and 40 clips per style, and a style only wins when the gap is too big to be luck."),
    ...['hook', 'caption'].map((k) => testBlock(k, t.running.find((e) => e.kind === k), t.finished.find((e) => e.kind === k))));
}

async function adoptTest(e, style) {
  try {
    await engine('experiment-adopt', '--id', e.id, '--style', style);
    if (style) toast(`New clips will use ${styleLabel(e.kind, style)}`);
    await loadClients(state.current.code);
  } catch (err) { toast(String(err)); }
}

function openTestDlg(kind) {
  const cur = state.current;
  state.testKind = kind;
  $('testTitle').textContent = `New ${KIND[kind].toLowerCase()} test`;
  $('testAbout').textContent = kind === 'hook'
    ? "Grok writes each clip's on-screen hook in the style it's assigned. Moment picking stays the same, so only the hook differs."
    : 'Each clip is rendered with the caption style it is assigned. Everything else stays the same.';
  const current = kind === 'hook' ? cur.hook_style : (cur.caption_style || 'bold');
  const picks = [current, ...state.styles[kind].map((s) => s.id)].filter((x, i, a) => x && a.indexOf(x) === i).slice(0, 2);
  $('testOpts').replaceChildren(h('legend', {}, 'Styles to compare (two or three)'), ...state.styles[kind].map((s) =>
    h('label', {}, h('input', { type: 'checkbox', value: s.id, checked: picks.includes(s.id) }), s.label, h('span', {}, s.about))));
  const notes = [];
  if (kind === 'hook' && !state.hasKey) notes.push('Hook tests need a Grok key (Settings). Without one, clips are made but stay out of the test.');
  if (kind === 'hook' && cur.hook_overlay === 0) notes.push("Hooks are hidden for this workspace. Turn on 'Show the hook on screen' under Edit workspace first.");
  notes.push('Expect at least 8 posted clips per style, each 24 hours old, before the first check.');
  $('testNote').textContent = notes.join(' ');
  $('testErr').textContent = '';
  $('testDlg').showModal();
}
$('testCancel').addEventListener('click', () => $('testDlg').close());
$('testForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const variants = [...$('testOpts').querySelectorAll('input:checked')].map((i) => i.value);
  if (variants.length < 2 || variants.length > 3) { $('testErr').textContent = 'Pick two or three styles.'; return; }
  try {
    await engineIn({ variants }, 'experiment-start', '--client', state.current.code, '--kind', state.testKind);
    $('testDlg').close();
    toast('Test started. New clips will take turns between the styles.');
    await loadTests();
  } catch (err) { $('testErr').textContent = String(err); }
});

boot();
}
