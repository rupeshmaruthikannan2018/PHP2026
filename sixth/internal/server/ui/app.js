'use strict';
const $ = s => document.querySelector(s);
const popup = location.search === '?popup';
document.body.classList.toggle('popup', popup);

// Everything shown comes from tools and may be hostile, so text only ever goes
// in as text nodes.
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (k in e && typeof v !== 'string') e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return e;
}
function s(tag, props, ...kids) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(props || {})) e.setAttribute(k, v);
  e.append(...kids);
  return e;
}

let token = sessionStorage.getItem('checkpost') || '';
let state = null, filter = '', query = '', viewer = 0;
const open = new Set();
const shownAt = new Map();

async function api(method, path, body) {
  const r = await fetch(path, { method, headers: { 'X-Checkpost-Token': token }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) throw new Error((await r.text()).trim() || 'The request failed.');
  return r.status === 204 ? null : r.json();
}
let toastTimer;
function toast(t) {
  const e = $('#toast');
  e.textContent = t; e.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { e.hidden = true; }, 6000);
}
const act = f => async (...a) => { try { await f(...a); } catch (e) { toast(e.message); } };

const BY = { rule: 'fixed rule', model: 'trained model', judge: 'language model', habit: 'learned from you', you: 'your choice', timeout: 'no answer' };
const TAG = { allowed: 'Allowed', blocked: 'Stopped', hidden: 'Secrets hidden', flagged: 'Suspicious text' };
const PART = {
  write: 'changes something', destroy: 'can delete', reach: 'reaches outside', tainted: 'suspicious text was read', dest_from_taint: 'address from suspicious text',
  dest_new: 'new address', dest_from_reply: 'address came from a reply', copied: 'text copied from a reply', copied_cross: 'text from another server',
  copied_sensitive: 'text from a private place', many_sources: 'text gathered from many replies', value_from_taint: 'value from suspicious text',
  tainted_write: 'change after suspicious text', tainted_reach: 'sending after suspicious text', dangerous_args: 'destructive command', instr_args: 'reads like instructions',
};
const time = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const app = e => e.client || 'An AI app';
const some = (n, one) => `${n} ${n === 1 ? one : one + 's'}`;
const pct = x => Math.round(x * 100) + '%';

function why(reasons) {
  if (!reasons || !reasons.length) return null;
  return h('ul', { class: 'why' }, reasons.map(r => h('li', null, r.text, h('span', { class: 'by' }, '(' + (BY[r.by] || r.by) + ')'))));
}
function args(list) {
  if (!list || !list.length) return null;
  return h('dl', { tabIndex: 0 }, list.flatMap(a => [h('dt', null, a.name || 'value'),
    h('dd', { class: 'v' }, a.value, a.cut ? h('span', { class: 'by' }, ` … ${a.cut} more characters`) : null)]));
}

/* Questions */
const TITLE = {
  sampling: c => `${c.server} wants to use your AI app's language model`,
  elicitation: c => `${c.server} wants to ask you something`,
  call: c => `${app(c)} wants to use ${c.tool} on ${c.server}`,
};
function card(c) {
  if (!shownAt.has(c.id)) shownAt.set(c.id, Date.now());
  const keep = c.suggest ? h('input', { type: 'checkbox', id: 'keep' + c.id }) : null;
  const say = choice => act(async () => {
    // A card that has only just appeared may have slid under the pointer.
    if (Date.now() - shownAt.get(c.id) < 700) return;
    await api('POST', '/api/answer', { id: c.id, digest: c.digest || '', choice, remember: !!(keep && keep.checked) });
  });
  return h('article', { class: 'card', 'data-id': String(c.id) },
    h('div', { class: 'boom' }),
    h('div', { class: 'in' },
      h('h2', null, (TITLE[c.kind] || TITLE.call)(c)),
      h('p', { class: 'who' }, c.late ? 'The assistant stopped waiting. If you allow it now, the same call works once when it tries again.' : 'Nothing has been sent yet.'),
      why(c.reasons), c.judge ? h('p', { class: 'who' }, 'Second opinion from the language model: ' + c.judge) : null,
      args(c.args),
      h('div', { class: 'acts' },
        h('button', { class: 'no', onclick: say('block') }, 'Block'),
        c.redact && !c.late ? h('button', { class: 'hide', title: c.redact, onclick: say('redact') }, 'Redact') : null,
        h('button', { onclick: say('allow') }, 'Allow once')),
      c.redact && !c.late ? h('p', { class: 'left' }, 'Redact: ' + c.redact[0].toLowerCase() + c.redact.slice(1) + '.') : null,
      keep ? h('label', { class: 'keep' }, keep, h('span', null, 'If allowed, stop asking for 30 days when ' + c.tool + ' on ' + c.server + ' only touches ', h('code', null, c.suggest.match))) : null,
      h('p', { class: 'left', 'data-until': c.expires, 'data-late': c.late ? '1' : '' })));
}
function drawCards() {
  const box = $('#cards');
  const want = new Map(state.cards.map(c => [c.id + (c.late ? 'L' : ''), c]));
  // Cards already on screen are left in place, so buttons never move or lose
  // focus because another question came in.
  for (const e of [...box.children]) if (!want.delete(e.dataset.key)) e.remove();
  for (const [k, c] of want) { const e = card(c); e.dataset.key = k; box.append(e); }
  if (popup && !state.cards.length) {
    box.append(Object.assign(h('p', { class: 'who' }, 'Nothing is waiting. You can close this window.'), { }));
    box.lastChild.dataset.key = 'none';
    setTimeout(() => { if (!state.cards.length) window.close(); }, 1200);
  }
  document.title = state.cards.length ? `(${state.cards.length}) Checkpost needs an answer` : 'Checkpost';
  tick();
}
function tick() {
  for (const e of document.querySelectorAll('[data-until]')) {
    const n = Math.max(0, Math.round((new Date(e.dataset.until) - Date.now()) / 1000));
    e.textContent = e.dataset.late ? `This question stays open for ${Math.ceil(n / 60)} more minutes.` : `Without an answer it is stopped in ${n} seconds.`;
  }
}
setInterval(tick, 1000);

/* Traffic */
function matches(e) {
  if (filter && e.verdict !== filter) return false;
  if (!query) return true;
  return [e.client, e.server, e.tool, ...(e.args || []).map(a => a.value), ...(e.reasons || []).map(r => r.text)].join(' ').toLowerCase().includes(query);
}
function row(e) {
  const first = (e.args || [])[0];
  const li = h('li', { class: e.verdict, 'data-id': String(e.id) });
  const btn = h('button', { class: 'row', 'aria-expanded': String(open.has(e.id)) },
    h('span', { class: 't' }, time(e.at)), h('span', { class: 'tag' }, TAG[e.verdict] || e.verdict),
    h('span', { class: 'what' }, h('b', null, e.tool || e.method), ' on ' + e.server + (first ? '  ' + first.value.replace(/\s+/g, ' ').slice(0, 160) : '')),
    h('span', { class: 't' }, BY[e.by] || e.by));
  const more = () => h('div', { class: 'more' },
    h('p', { class: 'who' }, `${app(e)}, ${new Date(e.at).toLocaleString()}. Risk ${pct(e.risk)}. Checked in ${e.ms} ms.`),
    why(e.reasons), args(e.args),
    e.parts && e.parts.length ? h('div', { class: 'parts' }, e.parts.flatMap(p => { const i = h('i'); i.style.width = Math.min(100, p.push * 22) + '%'; return [h('span', null, PART[p.name] || p.name), i]; })) : null);
  btn.addEventListener('click', () => {
    if (open.delete(e.id)) li.lastChild.remove(); else { open.add(e.id); li.append(more()); }
    btn.setAttribute('aria-expanded', String(open.has(e.id)));
  });
  li.append(btn);
  if (open.has(e.id)) li.append(more());
  return li;
}
function drawFeed() {
  const list = state.events.filter(matches).slice(-300).reverse();
  $('#feed').replaceChildren(...list.map(row));
  const em = $('#empty');
  em.hidden = list.length > 0;
  em.textContent = state.events.length ? 'No call matches.' : 'No traffic yet. Run “checkpost install”, restart your AI app and use one of its tools. Every call shows up here.';
}
let flowDirty = false;
function drawMap() {
  const svg = $('#map'), W = svg.clientWidth || 700;
  const apps = new Map(), servers = new Map(), links = new Map(), cross = new Map();
  for (const e of state.events) {
    if (e.method === 'tools/list') continue;
    const a = app(e);
    apps.set(a, (apps.get(a) || 0) + 1); servers.set(e.server, (servers.get(e.server) || 0) + 1);
    const k = a + '\u0000' + e.server, l = links.get(k) || { a, b: e.server, n: 0, bad: 0 };
    l.n++; if (e.verdict === 'blocked') l.bad++;
    links.set(k, l);
    if (e.method === 'tools/call') for (const f of e.from || []) if (f.server !== e.server && f.chars >= 40) {
      const q = f.server + '\u0000' + e.server, c = cross.get(q) || { a: f.server, b: e.server, n: 0, bad: 0 };
      c.n++; if (e.verdict === 'blocked') c.bad++;
      cross.set(q, c);
    }
  }
  const top = m => [...m].sort((x, y) => y[1] - x[1]).slice(0, 7);
  const A = top(apps), B = top(servers), rows = Math.max(A.length, B.length, 2), step = 52, H = rows * step + 24;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.style.height = H + 'px';
  const small = W < 560, bw = small ? 104 : 190, xa = 6, xb = W - bw - (small ? 6 : 90), gx = (xa + bw + xb) / 2, gy = H / 2;
  const ya = new Map(A.map(([k], i) => [k, H / 2 + (i - (A.length - 1) / 2) * step])), yb = new Map(B.map(([k], i) => [k, H / 2 + (i - (B.length - 1) / 2) * step]));
  const cut = t => { const n = small ? 12 : 22; return t.length > n ? t.slice(0, n - 1) + '…' : t; };
  const kids = [];
  const w = n => Math.min(11, 1.5 + Math.log2(1 + n));
  for (const l of links.values()) {
    if (!ya.has(l.a) || !yb.has(l.b)) continue;
    const y1 = ya.get(l.a), y2 = yb.get(l.b), xm = xa + bw;
    kids.push(s('path', { d: `M${xm} ${y1}C${(xm + gx) / 2} ${y1} ${(xm + gx) / 2} ${gy} ${gx} ${gy}`, fill: 'none', stroke: 'var(--soft)', 'stroke-opacity': .35, 'stroke-width': w(l.n) }));
    if (l.n > l.bad) kids.push(s('path', { d: `M${gx} ${gy}C${(gx + xb) / 2} ${gy} ${(gx + xb) / 2} ${y2} ${xb} ${y2}`, fill: 'none', stroke: 'var(--blue)', 'stroke-opacity': .6, 'stroke-width': w(l.n - l.bad), id: 'p-' + kids.length }));
  }
  if (!small) for (const c of cross.values()) {
    if (!yb.has(c.a) || !yb.has(c.b)) continue;
    const x = xb + bw, y1 = yb.get(c.a), y2 = yb.get(c.b);
    const p = s('path', { d: `M${x} ${y1}C${x + 62} ${y1} ${x + 62} ${y2} ${x + 9} ${y2}`, fill: 'none', stroke: c.bad ? 'var(--red)' : 'var(--amber)', 'stroke-width': 2.5, 'stroke-dasharray': c.bad ? '6 4' : 'none' });
    p.append(s('title', {}, document.createTextNode(`Text from ${c.a} was used in ${some(c.n, 'call')} to ${c.b}, ${c.bad} stopped`)));
    kids.push(p, s('path', { d: `M${x + 2} ${y2}l9 -5v10z`, fill: c.bad ? 'var(--red)' : 'var(--amber)' }));
  }
  const box = (x, y, name, n, note) => [s('rect', { x, y: y - 20, width: bw, height: 40, rx: 7, fill: 'var(--bg)', stroke: 'var(--line)' }), s('text', { x: x + 12, y: y - 2 }, cut(name)), s('text', { x: x + 12, y: y + 14, class: 'n' }, note)];
  for (const [k, n] of A) kids.push(...box(xa, ya.get(k), k, n, some(n, 'event')));
  for (const [k, n] of B) { const st = [...links.values()].filter(l => l.b === k).reduce((t, l) => t + l.bad, 0); kids.push(...box(xb, yb.get(k), k, n, st ? `${st} stopped` : some(n, 'event'))); }
  // The gate itself.
  const wait = state.cards.some(c => !c.late), any = [...links.values()].some(l => l.bad);
  const boom = s('g', { transform: `translate(${gx - 5} ${gy - 24}) rotate(${wait ? 0 : -58} 5 12)` }, s('rect', { x: 0, y: 8, width: small ? 44 : 66, height: 9, rx: 2, fill: '#fff', stroke: '#9aa3ae', 'stroke-width': .6 }));
  for (let i = 0; i < (small ? 2 : 4); i++) boom.append(s('path', { d: `M${12 + i * 15} 8h8l-4 9h-8z`, fill: '#d4122f' }));
  kids.push(s('rect', { x: gx - 9, y: gy - 22, width: 17, height: 46, rx: 3, fill: '#0a4ea2' }), boom);
  if (any || wait) kids.push(s('text', { x: gx, y: Math.min(H - 6, gy + 42), 'text-anchor': 'middle', class: 'n' }, wait ? 'waiting for you' : ''));
  if (!A.length) kids.length = 0, kids.push(s('text', { x: W / 2, y: H / 2, 'text-anchor': 'middle', class: 'n' }, 'Apps appear on the left and their servers on the right.'));
  svg.replaceChildren(...kids);
}
const resize = new ResizeObserver(() => { if (state) drawMap(); });
resize.observe($('#map').parentElement);

/* Servers */
function effect(t) {
  const out = [];
  if (t.effect.write > .5) out.push(t.effect.destroy > .6 ? 'changes and deletes' : 'changes things'); else out.push('only reads');
  if (t.effect.reach > .5) out.push('reaches outside');
  let x = out.join(', ');
  if (t.claims === 'read only' && t.effect.write > .7) x += '. The server claims it only reads';
  return x[0].toUpperCase() + x.slice(1);
}
const openServers = new Set();
function drawServers() {
  $('#servers').replaceChildren(h('h2', null, 'Servers behind the guard'), h('p', { class: 'who' }, 'What each tool does is worked out by a trained model from its description, not taken from what the server says about itself.'),
    ...state.servers.map(v => {
      const tools = Object.values(v.tools || {}).sort((a, b) => b.held - a.held || b.calls - a.calls || a.name.localeCompare(b.name)), held = tools.filter(t => t.held).length;
      const d = h('details', { open: openServers.has(v.name) || held > 0 }, h('summary', null, some(tools.length, 'tool') + (held ? `, ${held} on hold` : '')), tools.map(t => h('div', { class: 'tool' },
        h('b', null, t.name), h('span', { class: 'e' }, effect(t)), h('span', { class: 't' }, some(t.calls, 'call')),
        t.held ? h('div', { class: 'held' }, h('p', null, t.why), t.old_desc ? [h('small', null, 'Before'), h('p', { class: 'v' }, t.old_desc)] : null, h('small', null, 'Full description'), h('p', { class: 'v' }, t.desc),
          h('button', { onclick: act(() => api('POST', '/api/review', { server: v.name, tool: t.name, ok: true })) }, 'I have read it, release this tool')) : null)));
      d.addEventListener('toggle', () => { if (d.open) openServers.add(v.name); else openServers.delete(v.name); });
      return h('div', { class: 'server' }, h('div', { class: 'top' }, h('h3', null, v.name), h('p', null, `${some(v.calls, 'call')}, ${v.stopped} stopped` + (v.paused ? '. Paused' : '')),
        h('button', { class: v.paused ? '' : 'stop', onclick: act(() => api('POST', '/api/pause', { server: v.name, on: !v.paused })) }, v.paused ? 'Resume' : 'Pause')), d);
    }), state.servers.length ? null : h('p', { class: 'who' }, 'No server yet. Run “checkpost install” in a terminal.'));
}

/* Settings */
function drawSettings() {
  const c = state.config;
  const check = (id, label, note) => h('label', { class: 'c' }, h('input', { type: 'checkbox', id, checked: !!c[id] }), h('span', null, label, h('small', null, note)));
  const field = (id, label, val, note, type) => h('label', { class: 'f' }, label, h('input', { id, value: String(val ?? ''), type: type || 'text' }), note ? h('small', null, note) : null);
  const save = act(async ev => {
    ev.preventDefault();
    const n = { ...c, judge: { url: $('#j_url').value.trim(), model: $('#j_model').value.trim(), key_env: $('#j_key').value.trim(), seconds: +$('#j_sec').value || 12 }, ask_seconds: +$('#ask').value, log_days: +$('#days').value,
      private_paths: $('#paths').value.split('\n').map(x => x.trim()).filter(Boolean) };
    for (const k of ['hide_secrets', 'learn_from_choices', 'popup', 'warn_assistant', 'log_arguments', 'unattended']) n[k] = $('#' + k).checked;
    await api('PUT', '/api/config', n); state.config = n; toast('Saved.');
  });
  $('#settings').replaceChildren(h('h2', null, 'Settings'), h('form', { onsubmit: save },
    h('fieldset', null, h('legend', null, 'Questions'),
      field('ask', 'Seconds to wait for an answer', c.ask_seconds, 'After that the call is stopped and the question stays open for ten minutes.', 'number'),
      check('popup', 'Open a window when a question comes up', 'Only when no dashboard is in view.'),
      check('learn_from_choices', 'Learn from my choices', `Learned from ${state.learned} so far. Leaving secrets, private files and tools on hold are always asked about.`),
      check('unattended', 'Nobody is at this computer', 'Stop everything that would need an answer.'),
      h('button', { type: 'button', onclick: act(async () => { await api('POST', '/api/forget'); state.learned = 0; drawSettings(); toast('Forgotten.'); }) }, 'Forget what was learned')),
    h('fieldset', null, h('legend', null, 'Secrets'),
      check('hide_secrets', 'Hide passwords and keys from the assistant', 'It sees a stand-in. The real value is put back only when it goes to the server and file it came from.'),
      h('label', { class: 'f' }, 'Always ask before these files are touched', h('textarea', { id: 'paths', rows: 6, class: 'v' }, (c.private_paths || []).join('\n')))),
    h('fieldset', null, h('legend', null, 'Second opinion'), h('p', { class: 'who' }, 'A language model that looks at borderline calls and can clear them, so you are asked less. It can run on this computer, for example with Ollama. Without one, you are asked instead.'),
      field('j_url', 'Address', c.judge.url, 'For example http://localhost:11434/v1'), field('j_model', 'Model', c.judge.model), field('j_key', 'Environment variable that holds the key', c.judge.key_env, 'Leave empty for a local model. The key itself is never stored here.'), field('j_sec', 'Seconds to wait for it', c.judge.seconds, '', 'number')),
    h('fieldset', null, h('legend', null, 'Assistant and log'),
      check('warn_assistant', 'Warn the assistant about suspicious text', 'Adds a note after a reply that reads like instructions.'),
      check('log_arguments', 'Keep call details in the log', 'Passwords and keys are always left out.'), field('days', 'Days to keep the log', c.log_days, 'Takes effect at the next start.', 'number'),
      h('button', { type: 'button', onclick: act(async () => { const v = await api('GET', '/api/verify'); toast(v.ok ? `${v.lines} lines, all intact.` : v.problem); }) }, 'Check that the log is intact')),
    h('button', { class: 'go' }, 'Save')),
    h('h2', null, 'Rules'), (c.rules || []).length ? null : h('p', { class: 'who' }, 'None yet. Tick the box on a question to add one.'),
    ...(c.rules || []).map((r, i) => h('div', { class: 'rule' }, h('span', null, `${{ allow: 'Allow', ask: 'Ask about', block: 'Block' }[r.action]} ${r.tool} on ${r.server}`, r.match ? [' for ', h('code', null, r.match)] : null, r.until ? h('small', null, 'Until ' + new Date(r.until).toLocaleDateString()) : null),
      h('button', { onclick: act(async () => { const n = { ...c, rules: c.rules.filter((_, j) => j !== i) }; await api('PUT', '/api/config', n); state.config = n; drawSettings(); }) }, 'Remove'))));
}

/* Frame */
let view = 'traffic';
function show(v) {
  view = v;
  for (const x of ['traffic', 'servers', 'settings']) { $('#' + x).hidden = x !== v; $('#tab-' + x).setAttribute('aria-pressed', String(x === v)); }
  draw();
}
function draw() {
  if (!state) return;
  const all = state.servers.length > 0 && state.servers.every(x => x.paused), p = $('#pause');
  p.textContent = all ? 'Resume everything' : 'Stop everything'; p.classList.toggle('on', all); p.disabled = !state.servers.length;
  if (popup) return;
  if (view === 'traffic') { drawFeed(); drawMap(); }
  if (view === 'servers') drawServers();
}
let queued = false;
const later = () => { if (!queued) { queued = true; setTimeout(() => { queued = false; draw(); }, 120); } };
for (const x of ['traffic', 'servers', 'settings']) $('#tab-' + x).addEventListener('click', () => { show(x); if (x === 'settings') drawSettings(); });
$('#pause').addEventListener('click', act(() => api('POST', '/api/pause', { server: '*', on: !state.servers.every(x => x.paused) })));
$('#search').addEventListener('input', e => { query = e.target.value.toLowerCase(); drawFeed(); });
$('#filters').addEventListener('click', e => { const f = e.target.dataset.f; if (f === undefined) return; filter = f; for (const b of $('#filters').children) b.setAttribute('aria-pressed', String(b.dataset.f === f)); drawFeed(); });
const seen = () => { if (viewer) api('POST', '/api/visible', { id: viewer, on: document.visibilityState === 'visible' }).catch(() => {}); };
document.addEventListener('visibilitychange', seen);

function take(n) {
  const put = (list, x, key) => { const i = list.findIndex(y => y[key] === x[key]); if (i < 0) list.push(x); else list[i] = x; };
  switch (n.kind) {
    case 'state': state = n.data; viewer = n.viewer; seen(); drawCards(); draw(); if (view === 'settings') drawSettings(); return;
    case 'event': state.events.push(n.data); if (state.events.length > 2000) state.events.splice(0, 500); break;
    case 'card': put(state.cards, n.data, 'id'); drawCards(); break;
    case 'closed': state.cards = state.cards.filter(c => c.id !== n.data); drawCards(); break;
    case 'server': put(state.servers, n.data, 'name'); break;
    case 'config': state.config = n.data; break;
  }
  later();
}
async function listen() {
  const live = $('#live');
  for (let wait = 500; ; wait = Math.min(8000, wait * 2)) {
    try {
      const r = await fetch('/api/stream', { headers: { 'X-Checkpost-Token': token } });
      if (r.status === 401) { live.textContent = 'This page is locked. Run “checkpost open” in a terminal.'; live.className = 'off'; return; }
      live.textContent = 'Watching'; live.className = ''; wait = 500;
      const rd = r.body.pipeThrough(new TextDecoderStream()).getReader();
      for (let buf = ''; ;) {
        const { value, done } = await rd.read();
        if (done) break;
        buf += value;
        for (let i; (i = buf.indexOf('\n\n')) >= 0; buf = buf.slice(i + 2)) if (buf.startsWith('data: ')) take(JSON.parse(buf.slice(6, i)));
      }
    } catch { /* try again below */ }
    live.textContent = 'Checkpost is not answering. Guarded servers are stopped until it is back.'; live.className = 'off';
    await new Promise(f => setTimeout(f, wait));
  }
}
(async () => {
  const code = location.hash.slice(1);
  if (code) {
    history.replaceState(null, '', location.pathname + location.search);
    try { token = (await api('POST', '/api/login', { code })).token; sessionStorage.setItem('checkpost', token); } catch (e) { if (!token) { $('#live').textContent = e.message; return; } }
  }
  listen();
})();
