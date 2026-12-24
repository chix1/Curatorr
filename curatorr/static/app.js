const $ = (s, el = document) => el.querySelector(s);
const main = $('#main');
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const nf = new Intl.NumberFormat('en');
const LANG = {sv: 'Swedish', en: 'English', no: 'Norwegian', da: 'Danish', fi: 'Finnish', de: 'German', fr: 'French', es: 'Spanish', it: 'Italian', nl: 'Dutch', pl: 'Polish', pt: 'Portuguese'};
let names; try { names = new Intl.DisplayNames(['en'], {type: 'language'}); } catch { names = null; }
const cap = t => { t = String(t ?? ''); return t.charAt(0).toUpperCase() + t.slice(1); };
const lang = c => c ? LANG[c] || (names ? names.of(c) : c) : 'No language';
const STATES = {done: 'Done', needs: 'Needs you', planned: 'Planned', waiting: 'Waiting', seeding: 'Seeding', queued: 'Not looked at'};
const ACTS = {translate: 'Translate', wait: 'Keep waiting', replace: 'Get another copy', fine: 'It’s fine', retry: 'Try again'};

async function api(path, body) {
  const r = await fetch('/api/' + path, body === undefined ? {} : {method: 'POST', headers: {'x-curatorr': '1', 'content-type': 'application/json'}, body: JSON.stringify(body)});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.detail || `Error ${r.status}`);
  return d;
}
let toastTimer;
function toast(text, err) {
  const t = $('#toast'); t.textContent = text; t.className = 'on' + (err ? ' err' : '');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = '', err ? 6000 : 2600);
}
const code = r => r.kind === 'show' ? `S${String(r.season ?? 0).padStart(2, '0')}${(r.episodes || []).map(e => 'E' + String(e).padStart(2, '0')).join('')}` : r.year || '';
const poster = r => r.poster ? `<img class="poster" src="${esc(r.poster)}" alt="" loading="lazy" onerror="this.removeAttribute('src')">` : '<div class="poster"></div>';
const size = b => !b ? '' : b > 1e12 ? (b / 1e12).toFixed(2) + ' TB' : b > 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.round(b / 1e6) + ' MB';
const res = h => !h ? '' : h > 1400 ? '4K' : h > 800 ? '1080p' : h > 600 ? '720p' : 'SD';
const resOf = r => res(Math.max(r.height || 0, Math.round((r.width || 0) * 9 / 16)));
const len = s => `${Math.floor(s / 3600) ? Math.floor(s / 3600) + ' h ' : ''}${Math.round(s % 3600 / 60)} min`;
function when(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000), n = new Date(), days = (n - d) / 864e5;
  const hm = d.toLocaleTimeString('sv-SE', {hour: '2-digit', minute: '2-digit'});
  if (d.toDateString() === n.toDateString()) return hm;
  return (days < 6 ? d.toLocaleDateString('en', {weekday: 'short'}) : d.toLocaleDateString('en', {day: 'numeric', month: 'short'})) + ' ' + hm;
}
const state = s => `<span class="state"><i class="dot s-${esc(s)}"></i>${STATES[s] || esc(s)}</span>`;
function chips(g, langs) {
  if (!g || g.mkv === undefined) return '';
  const known = k => g[k] !== undefined;
  const c = (ok, t) => `<span class="chip ${ok ? 'ok' : 'no'}">${t}</span>`;
  return `<div class="chips${g.guess ? ' guess' : ''}"${g.guess ? ' title="By what Radarr, Sonarr and Bazarr say"' : ''}>${c(g.mkv, 'MKV')}${known('audio') ? c(g.audio, 'Audio') : ''}${langs.filter(l => g.subs && l in g.subs).map(l => c(g.subs[l], l.toUpperCase())).join('')}${known('clean') ? c(g.clean, 'Clean') : ''}${known('metadata') ? c(g.metadata, 'Metadata') : ''}</div>`;
}

let over = null;
async function side() {
  over = await api('overview');
  $('#count').textContent = over.needs ? nf.format(over.needs) : '';
  $('#worth').textContent = over.worth ? nf.format(over.worth) : '';
  $('#side').innerHTML = `<div>${over.paused ? 'Paused' : over.mode === 'preview' ? 'Preview: nothing is changed' : over.in_window ? 'Automatic' : `Works ${esc(over.window[0])}–${esc(over.window[1])}`}</div>${over.nights && !over.paused ? `<div>${over.nights === 1 ? 'One more night' : `About ${nf.format(over.nights)} more nights`}</div>` : ''}`;
}

// ---- overview
const GOALS = o => [['mkv', 'MKV file'], ['audio', 'Only original audio'], ...o.languages.map(l => ['sub_' + l, lang(l) + ' subtitle']), ['clean', 'No subtitles inside'], ['metadata', 'Metadata right'], ['whole', 'Plays all the way']];
async function overview() {
  await side();
  const o = over, order = ['done', 'planned', 'seeding', 'waiting', 'needs', 'queued'];
  if (!o.connected.length) return connections(true);
  const latest = await api('events?level=success');
  const notes = [];
  if (o.paused) notes.push(`<div class="note bad"><p>${esc(o.paused)}</p><button class="main" data-do="resume">Continue</button></div>`);
  if (o.mode === 'preview') notes.push(`<div class="note plan"><p>Preview. Curatorr reads files, shows what it would do, and copies the subtitle files it finds to its archive. Nothing in the library changes.</p><button class="main" data-mode="auto">Turn on automatic</button></div>`);
  main.innerHTML = `
  <div class="top"><h1>${nf.format(o.states.done || 0)} of ${nf.format(o.total)} files are finished</h1><span class="sp"></span>
    ${o.paused ? '' : '<button data-do="pause">Pause</button>'}<button data-do="sync">Look for changes</button></div>
  ${notes.join('')}
  <div class="line">${order.filter(s => o.states[s]).map(s => `<a class="s-${s}" style="flex:${o.states[s]}" href="/library?state=${s}" title="${STATES[s]}: ${nf.format(o.states[s])}"></a>`).join('')}</div>
  <div class="keys">${order.filter(s => o.states[s]).map(s => `<a href="${s === 'needs' ? '/needs' : '/library?state=' + s}"><i class="dot s-${s}"></i><b class="num">${nf.format(o.states[s])}</b>${STATES[s]}</a>`).join('')}</div>
  <section class="panel"><div class="now" id="now"></div></section>
  ${o.would.length ? `<section class="panel" style="margin-top:1.1rem"><h2>What automatic would do with the ${nf.format((o.states.planned || 0) + (o.states.needs || 0))} files read so far</h2><div class="sums">${o.would.map(w => `<div><b class="num">${nf.format(w.n)}</b><span>${esc(w.what)}${w.size > 1e9 ? ` <span class="dim">${size(w.size)}</span>` : ''}</span></div>`).join('')}</div></section>` : ''}
  ${o.night && o.mode === 'auto' ? `<section class="panel" style="margin-top:1.1rem"><h2>${new Date(o.night.day * 1000).toLocaleDateString('en', {weekday: 'long'})} night</h2><div class="sums">${[[o.night.finished, 'files finished'], [o.night.rewritten, 'rewritten'], [o.night.subtitles, 'subtitles made or synced'], [o.night.saved > 1e8 ? size(o.night.saved) : 0, 'less on the disks'], [o.night.errors, o.night.errors === 1 ? 'error' : 'errors', '/activity?level=problems']].filter(x => x[0] || x[2]).map(([n, t, u]) => `${u && n ? `<a href="${u}">` : '<div>'}<b class="num">${typeof n === 'number' ? nf.format(n) : n}</b><span>${t}</span>${u && n ? '</a>' : '</div>'}`).join('')}</div></section>` : ''}
  <div class="grid home">
    <section class="panel"><h2>The goal, file by file</h2>${Object.values(o.goals).some(g => g[1]) ? GOALS(o).map(([k, t]) => {
      const [n, of] = o.goals[k]; if (!of) return `<div class="goal faint"><span>${t}</span><span class="bar"></span><span></span><span class="small">not read</span></div>`;
      const p = n / of * 100;
      return `<a class="goal" href="/library?missing=${k}"><span>${t}</span><span class="bar"><i style="width:${p}%"></i></span><span class="dim num">${of - n ? nf.format(of - n) + ' left' : ''}</span><span class="num">${p === 100 ? 100 : Math.floor(p)}%</span></a>`;
    }).join('') : '<p class="dim">Nothing is known yet.</p>'}${o.guessed ? `<p class="faint small" style="margin-top:.8rem">${nf.format(o.guessed)} files are counted by what Radarr, Sonarr and Bazarr say, until they have been read.</p>` : ''}</section>
    <div class="side"><section class="panel"><h2>Waiting for</h2>${o.waiting.length ? `<dl>${o.waiting.map(w => `<dt class="num">${nf.format(w.n)}</dt><dd>${esc(cap(w.reason))}</dd>`).join('')}</dl>` : '<p class="dim">Nothing.</p>'}${o.translating ? `<p class="dim small" style="margin-top:.7rem">Lingarr: <a href="/file/${o.translating.file_id}">${esc(o.translating.title)}</a>, part ${o.translating.part} of ${o.translating.parts}</p>` : ''}</section>
    <section class="panel"><h2>Kept and saved</h2><dl><dt class="num">${nf.format(o.archive)}</dt><dd>subtitles in the archive</dd><dt class="num">${size(o.saved) || '0 GB'}</dt><dd>less on the disks</dd>
      ${o.match.ok ? `<dt class="num">${nf.format(o.match.ok)}</dt><dd>titles match in Plex</dd>` : ''}${o.only_plex ? `<dt class="num">${nf.format(o.only_plex)}</dt><dd>only in Plex, left alone</dd>` : ''}</dl></section></div>
  </div>
  <section class="panel" style="margin-top:1.1rem"><h2>Latest changes</h2>${latest.rows.slice(0, 12).map(e => evRow(e)).join('') || '<p class="dim">Nothing has been changed yet.</p>'}</section>`;
  now(o.now);
}
function now(n) {
  const el = $('#now'); if (!el) return;
  const o = over;
  if (!n) {
    const why = o.paused ? 'Paused' : !o.connected.some(c => c === 'radarr' || c === 'sonarr') ? 'Radarr or Sonarr isn’t connected' : !o.in_window && o.window ? `The disks rest until ${o.window[0]}` : 'Nothing to do right now';
    el.innerHTML = `<div class="what"><h2>${esc(why)}</h2><p class="dim">${o.synced ? 'Last looked for changes ' + when(o.synced) : ''}</p></div>`;
    return;
  }
  el.innerHTML = `${n.file_id ? `<a href="/file/${n.file_id}">${poster(n)}</a>` : ''}<div class="what"><h2>${esc(n.title)} <span class="faint">${esc(n.label || '')}</span></h2><p class="dim">${esc(n.step || '')}${n.pct != null ? ` <span class="num">${n.pct}%</span>` : ''}</p>
    <div class="bar ${n.pct == null ? 'run' : ''}"><i style="width:${n.pct ?? 30}%"></i></div></div>${n.file_id ? '<button data-do="stop">Stop this one</button>' : ''}`;
}

// Episodes of one series with the same question are one card, answered once.
function bundle(files, why) {
  const out = new Map();
  for (const f of files) { const k = f.kind === 'show' ? f.title_id + '|' + why(f) : 'f' + f.id; out.has(k) ? out.get(k).push(f) : out.set(k, [f]); }
  return [...out.values()];
}
function cardOf(fs, why, buttons) {
  const f = fs[0], href = fs.length > 1 ? '/library?q=' + encodeURIComponent(f.name) : '/file/' + f.id;
  const label = fs.length > 1 ? `${fs.length} episodes` : code(f);
  return `<article class="card" data-ids="${fs.map(x => x.id).join(',')}"><a href="${href}">${poster(f)}</a><div class="body"><a href="${href}"><b>${esc(f.name)}</b> <span class="dim">${esc(label)}</span></a><p class="why small">${esc(cap(why(f)))}</p><div class="acts">${buttons.map(([a, t], i) => `<button class="${i ? '' : 'main'}" data-act="${a}" data-card>${t}</button>`).join('')}</div></div></article>`;
}

// ---- needs you
async function needs() {
  const d = await api('needs'); await side();
  const groups = {};
  for (const f of d.files) (groups[f.reason.replace(/^(broken).*/, 'Broken files').replace(/\d+/g, '#')] ??= []).push(f);
  const card = (r, why, acts, href) => `<article class="card"><a href="${href}">${poster(r)}</a><div class="body"><a href="${href}"><b>${esc(r.name)}</b> <span class="dim">${esc(code(r))}</span></a><p class="why small">${esc(cap(why))}</p><div class="acts">${acts}</div></div></article>`;
  const cards = fs => { const all = bundle(fs, f => f.reason); return all.slice(0, 80).map(b => cardOf(b, f => f.reason, (b[0].actions || []).map(a => [a, ACTS[a]]))).join('') + (all.length > 80 ? `<p class="dim">and ${nf.format(all.length - 80)} more titles</p>` : ''); };
  const title = fs => fs[0].reason.startsWith('broken') ? 'Broken files' : cap(fs[0].reason);
  const list = Object.entries(groups).filter(g => g[1].length > 1).sort((a, b) => b[1].length - a[1].length).map(([k, fs]) => [k, fs, title(fs)]);
  const single = Object.values(groups).filter(fs => fs.length === 1).flat();
  if (single.length) list.push(['', single, list.length || d.matches.length ? 'Others' : 'Files']);
  main.innerHTML = `<div class="top"><h1>${d.files.length + d.matches.length ? 'Needs you' : 'Nothing needs you'}</h1></div>
  ${d.matches.length ? `<div class="group"><h2>Plex and Radarr/Sonarr disagree</h2><span class="dim num">${d.matches.length}</span></div><div class="cards">${d.matches.map(t => card(t, t.match.why || `Plex: ${t.match.plex} (${t.match.plex_year || '?'})`,
    `<button class="main" data-title="${t.title_id}" data-act="match">Use ${t.kind === 'movie' ? 'Radarr' : 'Sonarr'}’s</button><button data-title="${t.title_id}" data-act="leave">Plex is right</button>`, '/library?q=' + encodeURIComponent(t.name))).join('')}</div>` : ''}
  ${list.map(([k, fs, t]) => `<div class="group"><h2>${esc(t)}</h2><span class="dim num">${fs.length}</span>${k ? (fs[0].actions || []).filter(a => a !== 'replace').map(a => `<button data-all="${esc(k)}" data-act="${a}">${ACTS[a]}, all ${fs.length}</button>`).join('') : ''}</div><div class="cards">${cards(fs)}</div>`).join('')}
  ${!d.files.length && !d.matches.length ? '<p class="empty">Curatorr puts things here only when it can’t decide by itself.</p>' : ''}
  ${d.only_plex.n ? `<div class="group"><h2>Only in Plex, left alone</h2><span class="dim num">${d.only_plex.n}</span></div><div class="panel"><p class="dim">${d.only_plex.some.slice(0, 80).map(x => esc(x.title) + (x.year ? ` (${x.year})` : '') + (x.edition ? `, ${esc(x.edition)}` : '')).join(' · ')}</p></div>` : ''}`;
  main._groups = groups;
}

// ---- could be better
async function worth() {
  if (!over) await side();
  const d = await api('worth'), groups = {};
  const kind = f => f.flags[0].text.replace(/ ?\(.*\)|\d+/g, '').trim();
  for (const f of d.files) (groups[kind(f)] ??= []).push(f);
  main.innerHTML = `<div class="top"><h1>Could be better</h1><span class="dim num">${nf.format(d.files.length)} ${d.files.length === 1 ? 'file' : 'files'}</span></div><p class="dim">They work, and nothing waits for you here. Another copy is fetched by Radarr’s and Sonarr’s rules, and the old one stays until it has arrived.</p>
  ${Object.entries(groups).sort((a, b) => b[1].length - a[1].length).map(([k, fs]) => `<div class="group"><h2>${esc(cap(k))}</h2><span class="dim num">${fs.length}</span><button data-all="${esc(k)}" data-act="good">All of these are fine</button></div><div class="cards">${bundle(fs, f => f.flags[0].text).slice(0, 60).map(b => cardOf(b, f => f.flags.map(x => x.text).join(', '), b.length > 1 ? [['good', 'It’s fine']] : [['replace', 'Get another copy'], ['good', 'It’s fine']])).join('')}</div>`).join('')}${d.files.length ? '' : '<p class="empty">Nothing here.</p>'}`;
  main._groups = groups;
}

// ---- library
async function library() {
  if (!over) await side();
  const p = new URLSearchParams(location.search), page = +(p.get('page') || 0);
  const d = await api('files?' + new URLSearchParams({q: p.get('q') || '', state: p.get('state') || '', kind: p.get('kind') || '', missing: p.get('missing') || '', page}));
  const opt = (v, t, cur) => `<option value="${v}" ${v === (cur || '') ? 'selected' : ''}>${t}</option>`;
  const focus = document.activeElement?.id === 'q';
  main.innerHTML = `<div class="top"><h1>Library</h1><span class="dim num">${nf.format(d.total)} files</span><span class="sp"></span>
    <input type="search" id="q" placeholder="Title or file name" value="${esc(p.get('q') || '')}">
    <select data-f="kind">${opt('', 'Films and series', p.get('kind'))}${opt('movie', 'Films', p.get('kind'))}${opt('show', 'Series', p.get('kind'))}</select>
    <select data-f="state">${opt('', 'Any state', p.get('state'))}${Object.entries(STATES).map(([k, v]) => opt(k, v, p.get('state'))).join('')}</select>
    <select data-f="missing">${opt('', 'Anything missing or not', p.get('missing'))}${GOALS(over).map(([k, t]) => opt(k, 'Not yet: ' + t, p.get('missing'))).join('')}</select></div>
  <div class="scroll"><table><thead><tr><th></th><th>Title</th><th>State</th><th>Goal</th><th class="hide">Picture</th><th class="hide">Sound</th><th class="hide">Size</th><th>Looked at</th></tr></thead><tbody>
  ${d.rows.map(r => `<tr class="click" data-go="/file/${r.id}"><td>${poster(r)}</td><td><a href="/file/${r.id}"><b>${esc(r.name)}</b></a> <span class="dim">${esc(code(r))}${r.ep_title ? ' · ' + esc(r.ep_title) : ''}</span></td>
    <td>${state(r.state)}<div class="small dim">${esc(r.state === 'done' ? '' : cap(r.reason))}</div></td><td>${chips(r.goal, over.languages)}</td>
    <td class="hide dim">${[resOf(r), r.hdr, (r.codec || '').toUpperCase()].filter(Boolean).map(esc).join(' · ')}</td><td class="hide dim">${esc(r.audio || '')}</td><td class="hide dim num">${size(r.size)}</td><td class="dim num">${when(r.visited)}</td></tr>`).join('')}
  </tbody></table></div>${d.total ? '' : '<p class="empty">Nothing here.</p>'}
  <div class="top" style="margin-top:1rem">${page ? `<button data-page="${page - 1}">Previous</button>` : ''}${(page + 1) * 100 < d.total ? `<button data-page="${page + 1}">Next</button>` : ''}</div>`;
  const q = $('#q'); let t;
  if (focus) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
  q.oninput = () => { clearTimeout(t); t = setTimeout(() => filter({q: q.value}), 300); };
  main.querySelectorAll('[data-f]').forEach(s => s.onchange = () => filter({[s.dataset.f]: s.value}));
}
function filter(ch) {
  const p = new URLSearchParams(location.search);
  if (!('page' in ch)) p.delete('page');
  for (const [k, v] of Object.entries(ch)) v || v === 0 ? p.set(k, v) : p.delete(k);
  history.replaceState(0, '', '/library' + (p.size ? '?' + p : '')); library();
}

// ---- one file
const evRow = (e, short) => {
  const det = e.detail && JSON.parse(typeof e.detail === 'string' ? e.detail : JSON.stringify(e.detail));
  const lines = det ? [...(det.changes || []).map(c => `${c.field}: ${c.now ?? 'missing'} → ${c.want}`), ...(det.removed || []).map(r => 'removed: ' + r)] : [];
  return `<div class="ev ${short ? 'short' : ''} ${esc(e.level)}"><span class="dim num">${when(e.ts)}</span><span class="dim">${esc(e.program)}</span>${short ? '' : `<span>${e.name ? `<a href="${e.file_id ? '/file/' + e.file_id : '#'}">${esc(e.name)} <span class="dim">${esc(code(e))}</span></a>` : ''}</span>`}<span class="t">${esc(e.text)}${lines.map(l => `<span class="ch">${esc(l)}</span>`).join('')}</span></div>`;
};
async function file(id) {
  if (!over) await side();
  const {file: f, title: t, archive, events} = await api('file/' + id), x = f.facts, r = {...t, ...f, kind: t.kind};
  const v = x?.video;
  const inside = x ? [...x.audio.map(a => `<tr><td>Audio</td><td>${lang(a.language)}</td><td>${esc([a.format, a.layout].filter(Boolean).join(' '))}</td><td class="dim">${[a.name, a.original && 'original', a.default && 'default', a.commentary && 'commentary', a.described && 'description'].filter(Boolean).map(esc).join(', ')}</td></tr>`),
    ...x.subtitles.map(s => `<tr><td>Subtitle</td><td>${lang(s.language)}</td><td>${s.text ? 'Text' : 'Picture'}</td><td class="dim">${[s.name, s.hi && 'SDH', s.forced && 'forced', s.count && s.count + ' lines'].filter(Boolean).map(esc).join(', ')}</td></tr>`)].join('') : '';
  const m = v?.mastering, fact = (k, val) => val ? `<dt>${k}</dt><dd>${val}</dd>` : '';
  main.innerHTML = `<div class="head">${poster(t)}<div><h1>${esc(t.name)} <span class="faint">${esc(code(r))}</span></h1><p class="dim">${esc(f.ep_title || '')}</p>
    <div class="top" style="margin:.8rem 0">${state(f.state)}<span class="dim">${esc(cap(f.reason))}</span></div>${chips(f.goal, over.languages)}${f.flags?.length ? `<p class="why small" style="margin-top:.5rem">${esc(cap(f.flags.map(x => x.text).join(', ')))}</p>` : ''}
    <div class="top" style="margin:1rem 0 0">${(f.actions || []).map((a, i) => `<button class="${i ? '' : 'main'}" data-file="${f.id}" data-act="${a}">${ACTS[a]}</button>`).join('')}${over.mode === 'preview' ? `<button class="main" data-file="${f.id}" data-act="real">Do this one for real</button><button data-file="${f.id}" data-act="now">Look again</button>` : `<button data-file="${f.id}" data-act="now">Do it now</button>`}
    ${(f.actions || []).includes('replace') ? '' : `<button data-file="${f.id}" data-act="replace">Get another copy</button>`}<button data-file="${f.id}" data-act="leave">Leave this file alone</button></div></div></div>
  <div class="grid two">
    ${f.plan?.length ? `<section class="panel"><h2>${over.mode === 'preview' ? 'What Curatorr would do' : 'Still to do'}</h2><ul class="plan">${f.plan.map(p => `<li><span>${esc(p.what)} <span class="dim small">${esc(p.why)}</span></span></li>`).join('')}</ul></section>` : ''}
    ${x ? `<section class="panel"><h2>Picture</h2><dl>${fact('Range', esc(v?.hdr))}${fact('Size', v ? `${v.width} × ${v.height}, ${+(v.fps || 0).toFixed(3)} fps` : '')}${fact('Codec', v ? esc(`${v.codec.toUpperCase()} ${v.profile || ''}, ${v.bits}-bit`) : '')}
      ${fact('Colour', [v?.primaries, v?.transfer, v?.matrix].filter(Boolean).map(esc).join(' / ') || '<span class="why">unknown</span>')}${fact('Mastering', m && `${m.min_luminance}–${m.max_luminance} nits`)}${fact('Light level', v?.light && `${v.light.max_cll} / ${v.light.max_fall}`)}
      ${fact('Dolby Vision', v?.dv && `profile ${v.dv.profile}, compatibility ${v.dv.compat}`)}${fact('Length', len(x.duration))}${fact('File', `${size(x.size)}, ${esc(x.container.toUpperCase())}`)}${fact('Title inside', esc(x.title || 'none'))}
      ${fact('Tags', Object.entries(x.tags).map(([k, y]) => `${esc(k)}: ${esc(String(y).slice(0, 90))}`).join('<br>'))}${(f.memo.unknown || []).map(u => fact('Can’t be known', esc(u.why))).join('')}</dl></section>
    <section class="panel"><h2>In the file</h2><div class="scroll"><table>${inside || '<tr><td class="dim">Nothing but picture</td></tr>'}</table></div></section>` : '<section class="panel"><p class="dim">Not read yet.</p></section>'}
    <section class="panel"><h2>Archive</h2>${archive.length ? `<div class="scroll"><table>${archive.map(a => `<tr><td>${lang(a.lang)}</td><td>${({regular: 'Normal', sdh: 'SDH', forced: 'Forced', timing: 'Timing'})[a.role]}</td><td class="dim">${esc(a.origin)}</td><td class="dim num">${a.cues ?? ''}</td><td class="dim num">${when(a.created)}</td><td><button data-read="${a.id}">Read</button> ${a.role === 'timing' ? '' : `<button data-restore="${a.id}" data-for="${f.id}">Put back</button>`}</td></tr>`).join('')}</table></div>` : '<p class="dim">Every subtitle is copied here before anything changes it.</p>'}</section>
  </div><section class="panel"><h2>What happened</h2>${events.map(e => evRow(e, true)).join('') || '<p class="dim">Nothing yet.</p>'}<p class="faint small" style="margin-top:1rem;overflow-wrap:anywhere">${esc(f.path)}</p></section>`;
}

// ---- activity
async function activity() {
  const p = new URLSearchParams(location.search), cur = p.get('level') || '';
  const d = await api('events?' + new URLSearchParams({level: cur, program: p.get('program') || ''}));
  main.innerHTML = `<div class="top"><h1>Activity</h1><span class="sp"></span><div class="mode">${[['', 'All'], ['success', 'Changes'], ['problems', 'Problems']].map(([k, t]) => `<button class="${k === cur ? 'on' : ''}" data-level="${k}">${t}</button>`).join('')}</div>
    <select id="prog"><option value="">Every program</option>${d.programs.map(x => `<option ${x === p.get('program') ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select></div>
  <div id="events">${d.rows.map(e => evRow(e)).join('') || '<p class="empty">Nothing yet.</p>'}</div>${d.rows.length === 200 ? `<button id="more" data-before="${d.rows.at(-1).id}" style="margin-top:1rem">Older</button>` : ''}`;
  const set = (k, v) => { v ? p.set(k, v) : p.delete(k); history.replaceState(0, '', '/activity' + (p.size ? '?' + p : '')); activity(); };
  main.querySelectorAll('[data-level]').forEach(b => b.onclick = () => set('level', b.dataset.level));
  $('#prog').onchange = e => set('program', e.target.value);
  const more = $('#more');
  if (more) more.onclick = async () => {
    const n = await api('events?' + new URLSearchParams({level: cur, program: p.get('program') || '', before: more.dataset.before}));
    $('#events').insertAdjacentHTML('beforeend', n.rows.map(e => evRow(e)).join(''));
    n.rows.length === 200 ? more.dataset.before = n.rows.at(-1).id : more.remove();
  };
}

// ---- rules
const RULES = [
  ['When', [
    ['window_on', 'Only at night', 'Disks are left asleep the rest of the day'], ['window_from', 'From', '', 'time'], ['window_to', 'To', '', 'time'],
    ['fresh_right_away', 'New files right away', 'Their disk is awake anyway'], ['min_age_days', 'Days before a new file is rewritten', '', 'num', 0, 60]]],
  ['Subtitles', [
    ['languages', 'Languages', 'Main language first. A film in the main language needs no other', 'langs'],
    ['remove_embedded', 'Take subtitles out of the file', 'Only when every language is approved and all of them are in the archive'],
    ['remove_surplus', 'Remove extra subtitle files', 'SDH, forced, doubles and other languages'], ['ads', 'Remove ads', 'With subcleaner'],
    ['lower_score', 'Try below Bazarr’s limit', 'Kept only if its timing is proved by the subtitle inside the file'], ['lower_by', 'How many points below', '', 'num', 5, 60],
    ['bazarr_wait_days', 'Days Bazarr gets first', '', 'num', 0, 60], ['searches_per_day', 'Searches per day at most', '', 'num', 0, 1000],
    ['translate', 'Translate when nothing is found', 'By Lingarr, with the AI chosen there', {off: 'Never', ask: 'Ask me', auto: 'Always'}], ['translations_per_day', 'Translations per day at most', 'When set to always', 'num', 1, 500]]],
  ['Sound', [['audio_original_only', 'Only the original language', 'Dubs, commentary and descriptions go, once the original is certain']]],
  ['Metadata', [
    ['to_mkv', 'Everything in MKV'], ['write_title', 'Title', 'Film (year), or Series - S01E02 - Name'], ['write_tags', 'Tags', 'Only year and ids. Everything else is cleared'],
    ['write_colour', 'Colour and HDR', 'Written from what the picture itself says'], ['colour_rewrite', 'Rewrite files that only lack SDR colour', 'Off: it goes along when a file is rewritten anyway. On: many big files are rewritten for one field'], ['rename_after', 'Let Radarr and Sonarr rename', 'When the name says something that isn’t in the file any more'],
    ['muxarr_after', 'Hand finished files to Muxarr', 'It cleans the track names']]],
  ['Plex', [['plex_match', 'Correct wrong matches', 'By Radarr’s and Sonarr’s ids. Editions are left alone'], ['plex_libraries', 'Libraries', 'The others are left alone altogether, files too', 'plex']]],
  ['Bad files', [
    ['replace_broken', 'Replace broken files', 'Blocks the release and searches by Radarr’s and Sonarr’s own rules'], ['replacements_per_day', 'At most per day', '', 'num', 1, 50],
    ['unwanted_hdr', 'HDR to list', '', {dv5: 'Dolby Vision without HDR10', dv7: 'Dolby Vision profile 7', hlg: 'HLG'}, 'many'],
    ['unwanted_audio', 'Sound to list', 'Codec names', 'words'], ['unwanted_video', 'Video to list', 'Codec names', 'words'], ['exclude', 'Folders to leave alone', 'The way Radarr or Sonarr writes them', 'words']]],
];
async function rules() {
  const [{settings: s}, libs] = await Promise.all([api('settings'), api('plex/libraries').catch(() => [])]);
  const input = ([k, , , type, a, b]) => {
    if (type === 'plex') return libs.length ? `<div class="chips" style="max-width:18rem;justify-content:end">${libs.map(l => `<label class="small"><input type="checkbox" data-plex value="${esc(l.key)}" ${!s[k].length || s[k].includes(l.key) ? 'checked' : ''}> ${esc(l.title)}</label>`).join('')}</div>` : '<span class="dim small">Plex isn’t connected</span>';
    if (type === 'time') return `<input type="time" data-set="${k}" value="${esc(s[k])}">`;
    if (type === 'num') return `<input type="number" data-set="${k}" value="${esc(s[k])}" min="${a}" max="${b}">`;
    if (type === 'words' || type === 'langs') return `<input data-set="${k}" data-words value="${esc(s[k].join(', '))}">`;
    if (type && a === 'many') return `<div class="chips" style="max-width:16rem;justify-content:end">${Object.entries(type).map(([v, t]) => `<label class="small"><input type="checkbox" data-many="${k}" value="${v}" ${s[k].includes(v) ? 'checked' : ''}> ${t}</label>`).join('')}</div>`;
    if (type) return `<select data-set="${k}">${Object.entries(type).map(([v, t]) => `<option value="${v}" ${v === s[k] ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
    return `<input class="sw" type="checkbox" role="switch" data-set="${k}" ${s[k] ? 'checked' : ''}>`;
  };
  main.innerHTML = `<div class="top"><h1>Rules</h1><span class="sp"></span><div class="mode"><button class="${s.mode === 'preview' ? 'on' : ''}" data-mode="preview">Preview</button><button class="${s.mode === 'auto' ? 'on' : ''}" data-mode="auto">Automatic</button></div></div>
  <div class="rules">${RULES.map(([h, rs]) => `<section class="panel"><h2>${h}</h2>${rs.map(r => `<div class="rule"><div><label for="r-${r[0]}">${r[1]}</label>${r[2] ? `<div class="small dim">${r[2]}</div>` : ''}</div>${input(r).replace('data-set', `id="r-${r[0]}" data-set`)}</div>`).join('')}</section>`).join('')}</div>`;
  const save = async c => { try { await api('settings', c); toast('Saved'); side(); } catch (e) { toast(e.message, 1); } };
  main.querySelectorAll('[data-set]').forEach(i => i.onchange = () => save({[i.dataset.set]: i.type === 'checkbox' ? i.checked : i.type === 'number' ? +i.value : 'words' in i.dataset ? i.value.split(',').map(x => x.trim()).filter(Boolean) : i.value}));
  main.querySelectorAll('[data-plex]').forEach(i => i.onchange = () => { const all = [...main.querySelectorAll('[data-plex]')], on = all.filter(x => x.checked).map(x => x.value); if (!on.length) { i.checked = true; return toast('At least one library', 1); } save({plex_libraries: on.length === all.length ? [] : on}); });
  main.querySelectorAll('[data-many]').forEach(i => i.onchange = () => save({[i.dataset.many]: [...main.querySelectorAll(`[data-many=${i.dataset.many}]`)].filter(x => x.checked).map(x => x.value)}));
}

// ---- connections
const CONN = {radarr: ['Radarr', 7878, 'API key'], sonarr: ['Sonarr', 8989, 'API key'], bazarr: ['Bazarr', 6767, 'API key'], muxarr: ['Muxarr', 8183, 'API key'], lingarr: ['Lingarr', 9876, 'API key'], plex: ['Plex', 32400, 'Token']};
async function connections(first) {
  const d = await api('settings');
  main.innerHTML = `<div class="top"><h1>${first ? 'Connect your programs' : 'Connections'}</h1></div>
  <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(16.5rem,1fr))">${Object.entries(CONN).map(([k, [n, port, key]]) => `<form class="panel conn" data-conn="${k}"><h2 style="margin:0;display:flex;justify-content:space-between">${n}<span class="small dim" data-st="${k}">${d.connections[k].url ? '…' : 'Not connected'}</span></h2>
    <label>Address<input name="url" placeholder="http://server:${port}" value="${esc(d.connections[k].url)}"></label><label>${key}<input name="key" type="password" autocomplete="off" placeholder="${d.connections[k].has_key ? 'Saved' : ''}"></label><button class="main">Save and test</button></form>`).join('')}
  <section class="panel"><h2>New files</h2><p class="dim small" style="margin-bottom:.9rem">Radarr and Sonarr can tell Curatorr about every import. The address has to be one they can reach.</p><form class="conn" id="hooks"><label>Curatorr’s address<input name="base" value="${esc(location.origin)}"></label><button>Add to Radarr and Sonarr</button></form></section>
  <section class="panel" style="grid-column:1/-1"><h2>Is everything set up right?</h2><div id="check"><p class="dim">Looking…</p></div></section>
  <section class="panel"><h2>Files</h2>${Object.keys(d.mappings).length ? `<dl>${Object.entries(d.mappings).flatMap(([k, ms]) => ms.map(m => `<dt>${k === 'movie' ? 'Films' : 'Series'}</dt><dd>${esc(m.theirs || '/')} is ${esc(m.ours || '/')} here</dd>`)).join('')}</dl>` : '<p class="dim">Found by itself once Radarr or Sonarr is connected.</p>'}</section></div>`;
  main.querySelectorAll('[data-conn]').forEach(f => f.onsubmit = async e => {
    e.preventDefault(); const b = $('button', f), st = $(`[data-st=${f.dataset.conn}]`); b.disabled = true;
    try { const r = await api('connection/' + f.dataset.conn, {url: f.url.value, key: f.key.value}); st.textContent = r.version || 'Not connected'; f.key.value = ''; toast(r.version ? 'Connected' : 'Removed'); side(); } catch (x) { toast(x.message, 1); } b.disabled = false;
  });
  $('#hooks').onsubmit = async e => { e.preventDefault(); try { const r = await api('webhooks/add', {base: e.target.base.value}); toast(r.done.length ? 'Added to ' + r.done.join(' and ') : 'Connect Radarr or Sonarr first'); } catch (x) { toast(x.message, 1); } };
  if (!first) api('check').then(rows => { const el = $('#check'); if (el) el.innerHTML = rows.map(x => `<div class="chk"><i class="dot ${x.ok === false ? 's-needs' : x.ok ? 's-done' : 's-queued'}"></i><span class="dim">${esc(x.where)}</span><span>${esc(x.what)}${x.fix ? `<span class="ch">${esc(x.fix)}</span>` : ''}</span></div>`).join(''); }).catch(() => {});
  else $('#check').closest('section').remove();
  api('connections/test').then(r => { for (const [k, v] of Object.entries(r)) { const s = $(`[data-st=${k}]`); if (s) { s.textContent = v.ok ? v.version : v.why; s.style.color = v.ok ? 'var(--good)' : 'var(--bad)'; } } });
}

// ---- moving around
const PAGES = {'': overview, needs, worth, library, activity, rules, connections: () => connections()};
async function show() {
  const [, p, id] = location.pathname.split('/');
  document.querySelectorAll('nav a[data-p]').forEach(a => a.classList.toggle('on', a.dataset.p === (p === 'file' ? 'library' : p)));
  try { p === 'file' ? await file(+id) : await (PAGES[p] || overview)(); } catch (e) { main.innerHTML = `<p class="empty">${esc(e.message)}</p>`; }
}
const go = u => { if (u !== location.pathname + location.search) history.pushState(0, '', u); scrollTo(0, 0); show(); };
addEventListener('popstate', show);
document.addEventListener('click', async e => {
  const b = e.target.closest('button[data-do],button[data-file],button[data-card],button[data-title],button[data-all],button[data-mode],button[data-read],button[data-restore],button[data-page]');
  if (b) {
    const d = b.dataset;
    try {
      if (d.do) { await api('do/' + d.do, {}); toast({pause: 'Paused', resume: 'Going on', sync: 'Looking for changes', stop: 'Stopped. The file is untouched'}[d.do]); show(); }
      else if (d.mode) {
        if (d.mode === 'auto' && !await sure('Turn on automatic?', 'Curatorr starts changing files by the rules you see under Rules. Every subtitle is archived first, and seeding files are never touched.', 'Turn on')) return;
        await api('settings', {mode: d.mode}); toast(d.mode === 'auto' ? 'Automatic is on' : 'Preview: nothing is changed'); show();
      }
      else if (d.all) { const fs = main._groups[d.all]; b.disabled = true; await api('files/' + d.act, {ids: fs.map(f => f.id)}); toast(d.act === 'translate' ? `${fs.length} will be translated tonight` : `Done for ${fs.length}`); show(); }
      else if ('card' in d) {
        const c = b.closest('.card'), ids = c.dataset.ids.split(',');
        if (d.act === 'replace' && !await sure(...another($('.why', c).textContent))) return;
        b.disabled = true; await (d.act === 'replace' ? api(`file/${ids[0]}/replace`, {}) : api('files/' + d.act, {ids})); c.remove(); toast(ids.length > 1 ? `Done for ${ids.length} episodes` : 'OK'); side();
      }
      else if (d.file) {
        if (d.act === 'replace' && !await sure(...another($('.head .top')?.textContent || ''))) return;
        if (d.act === 'real' && !await sure('Do this one for real?', 'Curatorr does everything listed for this file. The rest of the library stays in preview.', 'Do it')) return;
        b.disabled = true; await api(`file/${d.file}/${d.act}`, {}); toast(['now', 'retry', 'real'].includes(d.act) ? 'Next in line' : 'OK'); setTimeout(show, 400);
      }
      else if (d.title) { b.disabled = true; await api(`title/${d.title}/${d.act}`, {}); b.closest('.card').remove(); }
      else if (d.read) { const r = await api('archive/' + d.read); $('#dlg').innerHTML = `<pre>${esc(r.text)}</pre><button onclick="this.closest('dialog').close()">Close</button>`; $('#dlg').showModal(); }
      else if (d.restore) { await api(`archive/${d.restore}/restore?file_id=${d.for}`, {}); toast('Put back next to the film'); show(); }
      else if (d.page) { filter({page: +d.page}); scrollTo(0, 0); }
    } catch (x) { toast(x.message, 1); b.disabled = false; }
    return;
  }
  const a = e.target.closest('a[href^="/"]');
  if (a && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0) { e.preventDefault(); go(a.getAttribute('href')); return; }
  const tr = e.target.closest('tr[data-go]'); if (tr) go(tr.dataset.go);
});
const another = why => ['Get another copy?', /broken/i.test(why) ? 'The release is blocked, the file is removed and Radarr or Sonarr searches by its own rules. If nothing else is allowed, the file stays.' : 'Radarr or Sonarr fetches another release that your rules allow. This file stays until the new one is downloaded.', 'Get another'];
function sure(title, text, yes) {
  return new Promise(done => {
    const d = $('#dlg'); d.innerHTML = `<h2>${esc(title)}</h2><p class="dim" style="margin-bottom:1.2rem">${esc(text)}</p><button class="main" value="1">${esc(yes)}</button> <button value="">Cancel</button>`;
    d.querySelectorAll('button').forEach(b => b.onclick = () => { d.close(b.value); });
    d.onclose = () => { d.onclose = null; done(d.returnValue === '1'); }; d.returnValue = ''; d.showModal();
  });
}

// ---- live
let soon;
const later = () => { clearTimeout(soon); soon = setTimeout(() => {
  const p = location.pathname.split('/')[1]; if (document.activeElement?.matches('input,select') || $('#dlg').open) return side();
  if (p === '' || p === 'activity' || p === 'needs' || p === 'worth' || p === 'file') { const y = scrollY; show().then(() => scrollTo(0, y)); } else side(); }, 1500); };
const live = new EventSource('/api/live');
live.addEventListener('now', e => { const n = JSON.parse(e.data); if (over) { over.now = n; now(n); } if (!n) later(); });
for (const k of ['file', 'library', 'settings']) live.addEventListener(k, later);
show();
