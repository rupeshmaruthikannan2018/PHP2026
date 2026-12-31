'use strict';
const $ = s => document.querySelector(s);
// Phones that are not updated: Android System WebView before 86.
if (!Element.prototype.replaceChildren) Element.prototype.replaceChildren = function (...kids) { this.textContent = ''; this.append(...kids); };
const popup = location.search === '?popup';
document.body.classList.toggle('popup', popup);
// Phones use their own encrypted port. They may look, answer and stop.
const far = location.protocol === 'https:', store = far ? localStorage : sessionStorage;
document.body.classList.toggle('far', far);
if (far) $('#tab-servers').textContent = 'Servers'; // a phone does not see the apps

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

let token = store.getItem('checkpost') || '';
let canFence = false, canBox = false;
let state = null, live = true, off = false, practice = false, view = 'home', filter = '', query = '', viewer = 0, limit = 40;

async function api(method, path, body) {
  const r = await fetch(path, { method, headers: { 'X-Checkpost-Token': token }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) throw new Error((await r.text()).trim() || 'That did not work.');
  return r.status === 204 ? null : r.json();
}
let toastTimer;
function toast(t) {
  const e = $('#toast');
  t = t[0].toUpperCase() + t.slice(1);
  e.textContent = t; e.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { e.hidden = true; }, 5000);
}
const act = f => async (...a) => { try { await f(...a); } catch (e) { toast(e.message); } };
const some = (n, one) => `${n} ${n === 1 ? one : one + 's'}`;
const app = e => e.client || 'An AI app';
const flat = t => t.replace(/\s+/g, ' ');

const BY = { rule: 'fixed rule', model: 'trained model', judge: 'language model', habit: 'learned from you', you: 'you', timeout: 'no answer' };
const TAG = { allowed: 'Allowed', blocked: 'Stopped', hidden: 'Keys hidden', flagged: 'Suspicious text' };
const PART = {
  write: 'Changes something', destroy: 'Can delete', reach: 'Reaches outside', tainted: 'Suspicious text was read', dest_from_taint: 'Address from suspicious text',
  dest_new: 'New address', dest_from_reply: 'Address came from a reply', copied: 'Text copied from a reply', copied_cross: 'Text from another server',
  copied_sensitive: 'Text from a private place', many_sources: 'Gathered from many replies', value_from_taint: 'Value from suspicious text',
  tainted_write: 'Change after suspicious text', tainted_reach: 'Sending after suspicious text', dangerous_args: 'Destructive command', instr_args: 'Reads like instructions',
};

/* Pieces shared by questions and the activity list */
const reasons = l => l && l.length ? h('ul', { class: 'why' }, l.map(r => h('li', null, r.text, h('span', { class: 'by' }, BY[r.by] || r.by)))) : null;
// Short values first, so an address is never below a long text.
const args = l => l && l.length ? h('dl', { tabIndex: 0 }, [...l].sort((a, b) => (a.value.length > 90) - (b.value.length > 90)).flatMap(a => [h('dt', null, a.name || 'value'),
  h('dd', { class: 'v' }, a.value, a.cut ? h('span', { class: 'by' }, `… ${a.cut} more characters`) : null)])) : null;

/* What is happening now */
const ASK = [
  ['taken_down', c => `${c.server} comes from a package that is not in the registry`],
  ['hole', c => `${c.server} has a known security hole`],
  ['young', c => `${c.server} would run something brand-new`],
  ['lasting_notes', c => `${app(c)} wants to change what it is told in every session`],
  ['setup_changed', c => `${c.server} would be started in another way than before`],
  ['swapped', c => `The package of ${c.server} was exchanged under the same version`],
  ['unknown', c => `Nobody could check the package of ${c.server}`],
  ['first_start', c => `${app(c)} wants to start ${c.server} for the first time`],
  ['circles', c => `${app(c)} may be running in circles`],
  ['held', c => `${app(c)} wants to use a tool that is on hold`],
  ['new_tool', c => `${c.server} has something new, and ${app(c)} wants to use it`],
  ['private_path', c => `${app(c)} wants to open a private file`],
  ['secret_leaving', c => `${app(c)} wants to send a password or key to ${c.server}`],
  ['personal_leaving', c => `${app(c)} wants to send a personal number to ${c.server}`],
  ['asks_secret', c => `${c.server} is asking for a password or key`],
  ['sampling', c => `${c.server} wants to use your AI app’s language model`],
  ['dest_from_taint', c => `${app(c)} seems to be following planted instructions`],
  ['dangerous_args', c => `${app(c)} wants to run something that can destroy data`],
  ['dest_from_reply', c => `${app(c)} wants to use an address you did not give`],
  ['copied', c => `${app(c)} wants to pass copied text to ${c.server}`],
];
function headline(c) {
  const codes = (c.reasons || []).map(r => r.code), hit = ASK.find(([k]) => codes.includes(k));
  if (hit) return [hit[1](c), c.reasons[codes.indexOf(hit[0])]];
  return [c.kind === 'elicitation' ? `${c.server} wants to ask you something` : `${app(c)} wants to use ${c.tool} on ${c.server}`, (c.reasons || [])[0]];
}
const left = c => {
  const n = Math.max(0, Math.round((new Date(c.expires) - Date.now()) / 1000));
  if (c.kind === 'start') return c.late ? `${app(c)} stopped waiting. If you allow it now, it works when ${app(c)} starts this server again.` : `The server has not started yet. Without an answer it stays off.`;
  return c.late ? `The assistant stopped waiting. If you allow it now, the same call works once when it tries again. Open for ${some(Math.ceil(n / 60), 'more minute')}.`
    : `Nothing has happened yet. Without an answer it is stopped in ${n > 90 ? some(Math.ceil(n / 60), 'minute') : some(n, 'second')}.`;
};
const meaning = m => m ? h('dl', { class: 'gist' }, [['It', m.does], ['Goes to', (m.goes || []).join(', ')], ['Takes along', (m.takes || []).join(', ')]].filter(x => x[1]).flatMap(([k, v]) => [h('dt', null, k), h('dd', null, v)])) : null;
let current = null, shownAt = 0, drawn = '', quick = [];
function question(c, n) {
  const form = c.kind === 'elicitation', [title, main] = headline(c), coded = (c.reasons || []).find(r => r.code === 'disguised' && r !== main), rest = (c.reasons || []).filter(r => r !== main && r !== coded);
  const one = c.suggest && c.suggest.match, keep = c.suggest && !far ? h('select', { id: 'keep' }, h('option', { value: '' }, 'Ask me again next time'), h('option', { value: 'day' }, 'Do not ask again today'), one && !c.suggest.day ? h('option', { value: 'month' }, 'Do not ask again for 30 days') : null) : null;
  if (keep) keep.addEventListener('change', () => { $('.yes').textContent = { '': 'Allow once', day: 'Allow for today', month: 'Allow for 30 days' }[keep.value]; });
  // Answers that come without reading protect nobody.
  const slow = !practice && quick.length >= 3;
  const say = choice => act(async () => {
    // A question that has only just appeared may have slid under the pointer.
    const took = Date.now() - shownAt;
    if (took < 700) return;
    await api('POST', '/api/answer', { id: c.id, digest: c.digest || '', choice, remember: choice === 'allow' && keep ? keep.value : '' });
    if (choice === 'allow' && took < 2000) quick.push(c.id); else quick = [];
    if (!practice) toast({ block: 'Blocked.', redact: 'Sent without the keys.', allow: c.late ? 'Allowed for the next try.' : keep && keep.value ? 'Allowed. You can take it back in Settings, under My rules.' : 'Allowed once.' }[choice]);
  });
  return h('article', { class: 'ask', 'data-id': String(c.id), 'aria-labelledby': 'ask-title', 'aria-describedby': main ? 'ask-why' : 'ask-title' },
    n > 1 ? h('div', { class: 'count' }, `${n} questions waiting`, h('button', { id: 'blockall', onclick: act(async () => {
      if (Date.now() - shownAt < 700) return;
      for (const x of [...state.cards]) await api('POST', '/api/answer', { id: x.id, digest: x.digest || '', choice: 'block', remember: '' });
      toast('All blocked.');
    }) }, `Block all ${n}`)) : null,
    h('h2', { id: 'ask-title', tabindex: '-1' }, title),
    main ? h('p', { class: 'why', id: 'ask-why' }, main.text) : null,
    coded ? h('p', { class: 'why' }, coded.text) : null,
    h('div', { class: 'paper' },
      h('p', { class: 'soft' }, h('b', null, form ? 'Its question' : c.kind === 'start' ? 'Start' : c.tool || c.method), form ? '' : ` ${c.kind === 'start' ? 'of' : 'on'} ${c.server}`, c.kind === 'start' ? ` for ${app(c)}` : ''), meaning(c.summary), args(form ? c.args.filter(a => !/^requestedSchema\b.*\btype$/.test(a.name)) : c.args),
      rest.length || c.judge ? h('details', null, h('summary', null, rest.length ? some(rest.length, 'more reason') : 'Second opinion'), reasons(rest), c.judge ? h('p', { class: 'soft' }, 'The language model says: ' + c.judge) : null) : null),
    keep ? h('div', { class: 'keep' }, h('label', { class: 'f' }, 'If I allow it', keep), h('p', { class: 'foot' }, one ? ['Covers ', h('b', null, c.tool), ' when it only touches ', h('code', null, one)] : ['Covers ', h('b', null, c.tool), ' as long as it names no address or file'], '. You are still asked if something looks worse than now.')) : null,
    slow ? h('p', { class: 'foot slow' }, 'You allowed the last questions in under two seconds each. Please read this one: Allow works in a moment.') : null,
    h('div', { class: 'acts' },
      h('button', { class: 'no', onclick: say('block') }, 'Block'),
      c.redact && !c.late ? h('button', { class: 'hide', onclick: say('redact') }, 'Redact') : null,
      h('button', { class: 'yes', disabled: slow, onclick: say('allow') }, 'Allow once')),
    c.redact && !c.late ? h('p', { class: 'foot' }, `Redact: ${c.redact[0].toLowerCase()}${c.redact.slice(1)}.`) : null,
    h('p', { class: 'foot', id: 'left' }, left(c)));
}
const paused = () => state.servers.length > 0 && state.servers.every(x => x.paused);
const pauseAll = act(async () => { const on = !paused(); await api('POST', '/api/pause', { server: '*', on }); toast(on ? 'Every server is stopped.' : 'Running again.'); });
function calm() {
  const held = state.servers.flatMap(v => Object.values(v.tools || {}).filter(t => t.held)).length;
  const day = new Date().toDateString(), today = state.events.filter(e => e.method !== 'tools/list' && new Date(e.at).toDateString() === day);
  const n = v => today.filter(e => e.verdict === v).length, calls = today.length - n('flagged') - today.filter(e => e.verdict === 'hidden' && e.by === 'rule').length;
  const nums = h('div', { class: 'nums' }, [[calls, 'checked today'], [n('blocked'), 'stopped'], [n('hidden'), 'with keys hidden']].map(([v, l]) => h('div', null, h('b', null, v.toLocaleString()), h('span', null, l))));
  const go = (label, to, cls) => h('button', { class: cls || '', onclick: () => show(to) }, label);
  if (!live && off) return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, 'Checkpost is switched off'), h('p', null, 'You can close this page. Checkpost starts by itself when a guarded app needs it, and from your list of programs.'));
  if (!live) return h('div', { class: 'calm off' }, h('h2', { tabindex: '-1' }, 'Checkpost is not answering'), h('p', null, 'Guarded servers are stopped until it is back. This page keeps trying.'));
  if (popup) return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, 'Nothing is waiting'), h('p', null, 'You can close this window.'));
  if (!state.servers.length && far) return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, 'Connected'), h('p', null, 'No AI app uses Checkpost yet. Choose the apps on your computer.'), awake());
  if (!state.servers.length && practice) return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, 'Ready'), h('p', null, 'Run an attack and see what the guard does.'), h('div', { class: 'acts' }, go('Try it', 'try', 'main')));
  if (!state.servers.length) {
    const on = guarded, n = on.length;
    return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, n ? `Now restart ${n === 1 ? on[0] : 'your AI apps'}` : 'Choose what to guard'),
      h('p', null, n ? `${n === 1 ? 'It is' : on.join(' and ') + ' are'} set up. An app uses Checkpost from its next start: close it completely and open it again.` : 'Checkpost is running, but no AI app uses it yet.'),
      h('ol', { class: 'first' }, [['Choose your AI apps', n > 0], ['Restart them', false], ['Use them as always. You are asked here when something looks wrong', false]].map(([t, d], i) => h('li', { class: d ? 'done' : '' }, h('i', null, d ? '✓' : String(i + 1)), h('span', null, t, d ? h('span', { class: 'sr' }, ' (done)') : null)))),
      h('div', { class: 'acts' }, n ? null : go('Choose apps', 'servers', 'main'), h('button', { id: 'trial', onclick: trial }, 'See it stop an attack first')));
  }
  const trap = [...state.events].reverse().find(e => (e.reasons || []).some(r => r.code === 'trap'));
  if (trap && +(store.getItem('trap') || 0) < trap.id) return h('div', { class: 'calm off alarm' }, h('h2', { tabindex: '-1' }, 'A trap key went off'), h('p', null, `${app(trap)} tried to send it to ${trap.server} with ${trap.tool}, ${time(trap.at)}. It was stopped. ${trap.reasons.find(r => r.code === 'trap').text.split('. ').slice(1).join('. ')}`),
    h('div', { class: 'acts' }, paused() ? null : h('button', { onclick: pauseAll }, 'Stop everything'), h('button', { onclick: () => { store.setItem('trap', String(trap.id)); drawNow(); } }, 'I have looked')), nums);
  if (paused()) return h('div', { class: 'calm off' }, h('h2', { tabindex: '-1' }, 'Everything is stopped'), h('p', null, 'No AI app can use a guarded server right now.'), h('div', { class: 'acts' }, h('button', { onclick: pauseAll }, 'Start again')), nums);
  return h('div', { class: 'calm' }, h('h2', { tabindex: '-1' }, held ? `${some(held, 'tool')} on hold` : 'Nothing is waiting for you'), h('p', null, held ? `${held === 1 ? 'It says' : 'They say'} something suspicious about ${held === 1 ? 'itself' : 'themselves'}. Have a look before the assistant relies on ${held === 1 ? 'it' : 'them'}.` : `Watching ${some(state.servers.length, 'server')}. You are asked here when something looks wrong.`), nums,
    bare ? h('button', { class: 'tip', onclick: () => jump('servers', '#s-cover') }, `${some(bare, 'way')} for your AI apps to act ${bare === 1 ? 'does' : 'do'} not pass through Checkpost. Have a look`) : null,
    weak ? h('button', { class: 'tip', onclick: () => jump('servers', '#s-check') }, `${some(weak, 'serious weak spot')} in how your servers are set up. Have a look`) : null,
    h('div', { class: 'acts' }, held ? go('Review', 'servers', 'main') : null, h('button', { onclick: pauseAll }, 'Stop everything')), awake());
}
// Practice runs beside the real guard, on made-up files. The tab is opened at
// once, since browsers refuse one that comes later than the click.
const trial = act(async () => {
  const t = window.open('', '_blank');
  try { const { link } = await api('POST', '/api/try'); if (t) { t.opener = null; t.location = link; } else location.href = link; } catch (e) { t?.close(); throw e; }
});
let guarded = [], weak = 0, bare = 0;
async function look() { // what is set up, for the first steps and the check-up line
  if (far || practice || popup || !state) return;
  try {
    const [apps, l, v] = await Promise.all([api('GET', '/api/apps'), api('GET', '/api/check'), api('GET', '/api/coverage')]);
    bare = v.coverage.open;
    guarded = [...new Set(apps.filter(a => a.servers.some(x => x.guarded)).map(a => a.name))]; weak = l.filter(f => f.grave).length;
    if (drawn === 'calm') drawNow();
  } catch { /* the page says itself when the guard is away */ }
}
const jump = (to, id) => { show(to); const go = n => { const e = $(id); if (e && e.children.length) e.scrollIntoView({ block: 'start' }); else if (n) setTimeout(go, 100, n - 1); }; go(20); };
// A sleeping phone hears nothing, so it can be told to stay on.
let lock = null, wanted = false;
const hold = async () => { try { lock = await navigator.wakeLock.request('screen'); } catch { lock = null; } };
function awake() {
  if (!far || !navigator.wakeLock) return null;
  const i = h('input', { type: 'checkbox', id: 'awake', checked: wanted });
  i.addEventListener('change', async () => { wanted = i.checked; if (wanted) { await hold(); if (!lock) { wanted = i.checked = false; toast('This phone does not allow it.'); } } else { lock?.release(); lock = null; } });
  return h('label', { class: 'awake' }, i, h('span', null, 'Keep this screen on', h('small', null, 'Questions reach this phone only while this page is open.')));
}
let sound = null;
addEventListener('pointerdown', () => { if (far || practice) { sound = sound || new AudioContext(); sound.resume(); } });
function ring() {
  navigator.vibrate?.([200, 100, 200]);
  if (!sound || sound.state !== 'running') return;
  for (const [t, f] of [[0, 660], [.18, 880]]) {
    const o = sound.createOscillator(), g = sound.createGain(), a = sound.currentTime + t;
    o.frequency.value = f; g.gain.setValueAtTime(.25, a); g.gain.exponentialRampToValueAtTime(.001, a + .3); o.connect(g).connect(sound.destination); o.start(a); o.stop(a + .3);
  }
}
function drawNow() {
  $('#notice').textContent = state.notice || ''; $('#notice').hidden = !state.notice;
  const box = $('#now'), cs = state.cards;
  // The question on screen stays until it is answered, whatever else arrives.
  const c = live && (cs.find(x => x.id === current) || cs.find(x => !x.late) || cs[0]);
  const key = c ? `q${c.id}/${c.late}/${cs.length}` : 'calm';
  if (c && key === drawn) return;
  if (c) {
    if (c.id !== current) { shownAt = Date.now(); current = c.id; }
    const open = drawn.startsWith(`q${c.id}/`) && !!box.querySelector('details[open]'), tick = box.querySelector('#keep')?.value;
    // A drawn question keeps the keyboard where it was. The next one gets it at its title, never on a button.
    const at = box.contains(document.activeElement) && document.activeElement, same = drawn.startsWith(`q${c.id}/`);
    box.replaceChildren(question(c, cs.length));
    if (at) (same && [...box.querySelectorAll('button,select,summary')].find(e => e.className === at.className && e.id === at.id && e.tagName === at.tagName) || box.querySelector('h2')).focus();
    if (!same) $('#spoken').textContent = `${$('#ask-title').textContent}. ${$('#ask-why')?.textContent || ''} ${c.tool || c.method} on ${c.server}, asked by ${app(c)}. ${(c.args || []).slice(0, 3).map(a => `${a.name}: ${String(a.value).slice(0, 80)}`).join('. ')}`;
    const wait = box.querySelector('.yes:disabled');
    if (wait) setTimeout(() => { wait.disabled = false; }, Math.max(0, shownAt + 4000 - Date.now()));
    if (open && box.querySelector('details')) box.querySelector('details').open = true;
    if (tick && drawn.startsWith(`q${c.id}/`) && box.querySelector('#keep')) { const k = box.querySelector('#keep'); k.value = tick; k.dispatchEvent(new Event('change')); }
  } else {
    const at = box.contains(document.activeElement) && document.activeElement, asked = current;
    current = null; $('#spoken').textContent = '';
    box.replaceChildren(calm());
    if (at) (!asked && [...box.querySelectorAll('button')].find(e => e.textContent === at.textContent) || box.querySelector('h2')).focus();
    if (popup && live) setTimeout(() => { if (!state.cards.length) window.close(); }, 1200);
  }
  drawn = key;
  document.title = cs.length ? `(${cs.length}) Checkpost needs an answer` : 'Checkpost';
  strip();
}
function strip() {
  const e = $('#strip'), n = state ? state.cards.length : 0;
  e.hidden = view === 'home' || live && !n;
  e.textContent = live ? `${some(n, 'question')} waiting. Answer now` : off ? 'Checkpost is switched off' : 'Checkpost is not answering';
}
setInterval(() => {
  const c = state && state.cards.find(x => x.id === current), e = $('#left');
  if (c && e) e.textContent = left(c);
}, 1000);

/* Activity */
const time = t => { const d = new Date(t), o = { hour: 'numeric', minute: '2-digit' }; return d.toDateString() === new Date().toDateString() ? d.toLocaleTimeString([], o) : d.toLocaleString([], { day: 'numeric', month: 'short', ...o }); };
const matches = e => (!filter || e.verdict === filter) && (!query || [e.client, e.server, e.tool, ...(e.args || []).map(a => a.value), ...(e.reasons || []).map(r => r.text)].join(' ').toLowerCase().includes(query));
const rows = new Map();
function row(e) {
  if (rows.has(e.id)) return rows.get(e.id);
  const first = (e.args || [])[0], who = e.by === 'you' ? ' by you' : e.by === 'timeout' ? ', no answer' : e.by === 'habit' ? ', like before' : '';
  const btn = h('button', { class: 'row', 'aria-expanded': 'false' }, h('span', { class: 'dot' }),
    h('span', { class: 'what' }, h('b', null, e.tool || e.method), ' on ' + e.server), h('time', null, time(e.at)),
    h('span', { class: 'sub' }, h('span', { class: 'st' }, (TAG[e.verdict] || e.verdict) + (e.verdict === 'flagged' ? '' : who)), first ? ': ' + flat(first.value).slice(0, 160) : ''));
  if (e.cut && e.cut.length) btn.querySelector('.st').textContent = 'Orders taken out';
  const li = h('li', { class: e.verdict }, btn);
  btn.addEventListener('click', () => {
    const on = li.children.length === 1;
    btn.setAttribute('aria-expanded', String(on));
    if (!on) return li.lastChild.remove();
    const parts = (e.parts || []).filter(p => p.push > .05);
    li.append(h('div', { class: 'more' }, h('p', { class: 'soft' }, `${app(e)}, ${new Date(e.at).toLocaleString()}. Decided by: ${BY[e.by] || e.by}. Risk ${Math.round(e.risk * 100)}%. Checked in ${e.ms < 1 ? 'under 1' : Math.round(e.ms)} ms.`),
      reasons(e.reasons), (e.cut || []).length ? h('div', { class: 'cut' }, h('b', null, 'Taken out'), e.cut.map(x => h('p', { class: 'v' }, x)),
        far ? null : h('button', { onclick: act(async () => { await api('POST', '/api/known', { texts: e.cut }); toast('The assistant will see this text the next time it reads it.'); }) }, 'This is harmless, show it next time')) : null, args(e.args), parts.length ? h('div', { class: 'parts' }, parts.flatMap(p => { const i = h('i'); i.style.width = Math.min(100, p.push * 22) + '%'; return [h('span', null, PART[p.name] || p.name), i]; })) : null));
  });
  rows.set(e.id, li);
  return li;
}
function drawFeed() {
  $('#report').hidden = $('#shared').hidden = far || practice || !state.events.length;
  const all = state.events.filter(matches).reverse(), list = all.slice(0, limit), feed = $('#feed');
  // Rows already on the page are not touched, so an open one keeps its place.
  list.forEach((e, i) => { const li = row(e); if (feed.children[i] !== li) feed.insertBefore(li, feed.children[i] || null); });
  while (feed.children.length > list.length) feed.lastChild.remove();
  if (rows.size > 2500) { const ids = new Set(state.events.map(e => e.id)); for (const k of rows.keys()) if (!ids.has(k)) rows.delete(k); }
  $('#more').hidden = all.length <= limit;
  $('#empty').hidden = list.length > 0;
  $('#empty').textContent = state.events.length ? 'Nothing matches.' : 'Every tool call shows up here as it happens.';
}

/* Servers */
const box = (id, ...k) => h('div', { id, class: 'group' }, ...k);
function effect(t) {
  const out = [t.effect.write > .5 ? (t.effect.destroy > .6 ? 'changes and deletes' : 'changes things') : 'only reads'];
  if (t.effect.reach > .5) out.push('reaches outside');
  if (t.claims === 'read only' && t.effect.write > .7) out.push('but claims it only reads');
  return out.join(', ');
}
const opened = new Set();
function server(v) {
  const tools = Object.values(v.tools || {}).sort((a, b) => b.calls - a.calls || a.name.localeCompare(b.name));
  const d = h('details', { open: opened.has(v.name) }, h('summary', null, some(tools.length, 'tool')), tools.map(t => h('div', { class: 'tool' }, h('b', null, t.name), h('span', { class: 'soft' }, effect(t)))));
  d.addEventListener('toggle', () => { if (d.open) opened.add(v.name); else opened.delete(v.name); });
  return h('div', { class: 'item' }, h('div', { class: 'top' }, h('div', null, h('h3', null, v.name), h('small', null, `${some(v.calls, 'call')}, ${v.stopped} stopped${v.package ? `. ${v.package}` : v.version ? `. Version ${v.version}` : ''}${v.paused ? '. Paused' : ''}`)),
    h('button', { class: v.paused ? 'main' : '', onclick: act(() => api('POST', '/api/pause', { server: v.name, on: !v.paused })) }, v.paused ? 'Resume' : 'Pause')), tools.length ? d : null, fenceOf(v), placesOf(v));
}
// Addresses the person said yes to. Each can be taken back.
function placesOf(v) {
  const l = Object.entries(v.accepted || {}).filter(([, t]) => new Date(t) > Date.now());
  if (!l.length || far) return null;
  const key = v.name + ' places', d = h('details', { open: opened.has(key) }, h('summary', null, some(l.length, 'accepted address').replace('addresss', 'addresses')), l.map(([k, t]) => { const [who, to] = k.split('\u0000'); return h('div', { class: 'tool' }, h('span', null, h('b', null, to), h('small', null, `${who || 'An AI app'}, until ${new Date(t).toLocaleDateString()}`)), h('button', { onclick: act(async () => { await api('POST', '/api/unaccept', { server: v.name, place: k }); toast('Taken back.'); }) }, 'Take back')); }));
  d.addEventListener('toggle', () => { if (d.open) opened.add(key); else opened.delete(key); });
  return d;
}
function fenceOf(v) { // the operating system can keep a local server's program away from things
  if (far || practice || v.hooked || !v.local || !canFence && !canBox) return null;
  const now = v.fence || {}, was = v.fenced || {};
  const set = more => act(async e => { try { await api('POST', '/api/fence', { server: v.name, files: !!now.files, net: !!now.net, box: !!now.box, ...more(e.target.checked) }); } catch (x) { e.target.checked = !e.target.checked; throw x; } });
  const key = v.name + ' fence', d = h('details', { open: opened.has(key) }, h('summary', null, now.box ? 'In a container' : now.files || now.net ? 'Fenced in' : 'Fence it in'),
    h('p', { class: 'soft' }, 'Checkpost reads what a server says. A fence also limits what its program does on your computer.'),
    canBox || now.box ? h('label', { class: 'set' }, h('span', null, 'Run it in a container', h('small', null, 'The strongest: it sees only the folders named in its settings, and has no rights over this computer. Uses Docker or Podman, for servers started with npx, node, uvx or python. The first start loads a base image.')), h('input', { type: 'checkbox', class: 'sw', role: 'switch', checked: !!now.box, onchange: set(on => ({ box: on, files: false })) })) : null,
    !canFence || now.box ? null : h('label', { class: 'set' }, h('span', null, 'Keep it away from private files', h('small', null, 'Keys, passwords and browser data stay closed. It can write only to files and folders named in its settings, and to temporary ones.')), h('input', { type: 'checkbox', class: 'sw', role: 'switch', checked: !!now.files, onchange: set(on => ({ files: on })) })),
    !canFence && !now.box ? null : h('label', { class: 'set' }, h('span', null, 'No internet', h('small', null, 'For servers that work on your own files. One that is started with npx or uvx needs the internet to load.')), h('input', { type: 'checkbox', class: 'sw', role: 'switch', checked: !!now.net, onchange: set(on => ({ net: on })) })),
    !!now.box !== !!was.box || !!now.files !== !!was.files || !!now.net !== !!was.net ? h('p', { class: 'note' }, 'This counts once the AI app starts the server again.') : null);
  d.addEventListener('toggle', () => { if (d.open) opened.add(key); else opened.delete(key); });
  return d;
}
function drawList() {
  const e = $('#s-list');
  if (!e) return;
  const held = state.servers.flatMap(v => Object.values(v.tools || {}).filter(t => t.held).map(t => [v, t]));
  const svg = s('svg', { id: 'map', role: 'img', 'aria-label': 'Which app uses which server' });
  e.replaceChildren(...[
    held.length ? h('div', null, h('h2', null, 'On hold'), h('p', { class: 'soft' }, 'These tools say something suspicious about themselves. The assistant sees a blank description until you release them.'), held.map(([v, t]) => h('div', { class: 'held' },
      h('h3', null, `${t.name} on ${v.name}`), h('p', null, t.why), h('details', null, h('summary', null, 'Read the full description'), t.old_desc ? [h('small', null, 'Before'), h('p', { class: 'v' }, t.old_desc), h('small', null, 'Now')] : null, h('p', { class: 'v' }, t.desc)),
      h('div', { class: 'acts' }, h('button', { onclick: act(async () => { await api('POST', '/api/pause', { server: v.name, on: true }); toast(`${v.name} is paused.`); }) }, 'Pause this server'),
        far ? h('p', { class: 'soft' }, 'Release it on your computer.') : h('button', { onclick: act(async () => { await api('POST', '/api/review', { server: v.name, tool: t.name, ok: true }); toast('Released.'); }) }, 'I trust it, release'))))) : null,
    h('div', { class: 'top' }, h('h2', null, 'Servers in use'), state.servers.length ? h('button', { onclick: pauseAll }, paused() ? 'Start all' : 'Stop all') : null),
    state.servers.length ? [svg, h('p', { class: 'soft', id: 'key' }, 'Thicker lines mean more calls. Red means something was stopped, and an arrow that text went from one server to another.')] : h('p', { class: 'soft' }, 'None yet. A server appears here once a guarded app has started it.'),
    ...[...state.servers].sort((a, b) => a.name.localeCompare(b.name)).map(server)].flat().filter(Boolean));
  if (state.servers.length) drawMap(svg);
}
const drawApps = act(async () => {
  const at = $('#s-apps');
  if (at && !at.children.length) at.replaceChildren(h('h2', null, 'Your AI apps'), h('p', { class: 'soft' }, 'Looking for AI apps on this computer…'));
  const apps = await api('GET', '/api/apps'), e = $('#s-apps');
  if (!e) return;
  e.replaceChildren(h('h2', null, 'Your AI apps'), h('p', { class: 'soft' }, apps.length ? 'A copy of the app’s settings is kept before anything is changed.' : 'No AI app with settings Checkpost knows was found on this computer. It knows Claude Desktop, Claude Code, Codex, Cursor, VS Code, Windsurf and Gemini CLI, and finds many others by the shape of their settings.'),
    ...apps.map(a => {
      const on = a.servers.filter(x => x.guarded).length, can = a.servers.filter(x => !x.guarded && !x.note), odd = a.servers.filter(x => x.note);
      const set = v => act(async () => { await api('POST', '/api/apps', { path: a.path, on: v }); await drawApps(); drawCover(); drawCheck(); look(); toast(`${v ? 'Guarded' : 'No longer guarded'}. Close ${a.name} completely and open it again.${v && a.own && a.name === 'Codex' ? ' Then type /hooks in Codex and trust the new ones.' : ''}`); });
      return h('div', { class: 'item top' }, h('div', null, h('h3', null, a.own ? `${a.name}’s own tools` : a.name),
        h('small', null, a.own && !a.problem ? `Its terminal, file and web tools are ${on ? '' : 'not '}guarded. They are not MCP servers, so this uses its hooks.${on && a.name === 'Codex' ? ' Codex runs them once you have typed /hooks there and trusted them.' : ''}` : a.problem ? `Its settings could not be read: ${a.problem}` : !a.servers.length ? 'No servers set up in this app.' : `${on} of ${some(a.servers.length, 'server')} guarded`),
        odd.length ? h('small', null, `${odd.map(x => x.name).join(', ')}: needs a sign-in first, under What passes through Checkpost.`) : null),
      can.length ? h('button', { class: 'main', onclick: set(true) }, 'Guard') : on ? h('button', { onclick: set(false) }, 'Stop guarding') : null);
    }));
});
const HOW = { open: 'Not guarded', blind: 'Cannot be guarded', waiting: 'Set up, not seen yet', guarded: 'Guarded' };
// The coverage is counted from the settings and from what was really seen. It
// never says that everything is protected.
const drawCover = act(async () => {
  const at = $('#s-cover');
  if (!at) return;
  const { coverage: c, container } = await api('GET', '/api/coverage'), e = $('#s-cover');
  canBox = !!container; bare = c.open;
  if (!e) return;
  const get = (label, path, name) => h('button', { onclick: act(async () => {
    const r = await fetch(path, { headers: { 'X-Checkpost-Token': token } });
    if (!r.ok) throw new Error(await r.text());
    const a = h('a', { href: URL.createObjectURL(await r.blob()), download: name }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); toast('Saved with your downloads.');
  }) }, label);
  const way = w => h('div', { class: 'item way ' + w.state }, h('div', { class: 'top' }, h('div', null, h('h3', null, w.kind === 'built-in' ? `${w.app}’s own tools` : w.name), h('small', null, w.kind === 'built-in' ? '' : w.app)), h('b', { class: 'how' }, HOW[w.state])),
    h('p', null, w.why, w.fix ? ' ' + w.fix : ''), w.held && w.state !== 'open' ? h('p', { class: 'soft' }, `Its program is held by ${w.held}. Package: ${w.package}.`) : null,
    w.seen ? h('p', { class: 'soft' }, `Last seen at work ${time(w.seen)}.`) : null,
    w.addr ? h('div', { class: 'acts' }, h('button', { class: 'main', onclick: () => signIn(w.name, w.addr) }, 'Sign in and guard')) : null);
  const list = s => c.ways.filter(w => s.includes(w.state)), out = list(['open', 'blind']), ok = list(['waiting', 'guarded']);
  e.replaceChildren(...[h('h2', null, 'What passes through Checkpost'),
    c.ways.length ? h('div', { class: 'cover' }, [['guarded', c.guarded], ['waiting', c.waiting], ['open', c.open], ['blind', c.blind]].map(([k, n]) => h('div', { class: k }, h('b', null, String(n)), h('span', null, HOW[k])))) : h('p', { class: 'soft' }, 'No AI app with servers was found.'),
    ...out.map(way), ok.length ? h('details', { open: !out.length }, h('summary', null, some(ok.length, 'guarded way')), ok.map(way)) : null,
    h('details', null, h('summary', null, 'What no figure here covers'), h('ul', { class: 'why' }, c.limits.map(x => h('li', null, x)))),
    h('div', { class: 'acts item' }, h('button', { id: 'doctor', onclick: act(async ev => {
      const b = ev.target; b.disabled = true; b.textContent = 'Trying…';
      try { const l = await api('POST', '/api/doctor', {}); $('#proof-list').replaceChildren(h('ul', { class: 'why' }, l.map(p => h('li', { class: p.skip || p.ok ? '' : 'bad' }, h('b', null, p.skip ? 'Not here: ' : p.ok ? 'Works: ' : 'Failed: '), p.text)))); } finally { b.disabled = false; b.textContent = 'Try it out'; }
    }) }, 'Try it out'), get('Save signed passport', '/api/passport', 'checkpost-passport.json'), get('Save list of servers', '/api/inventory', 'checkpost-inventory.cdx.json')), h('div', { id: 'proof-list', role: 'status' })].filter(Boolean));
});
const signIn = act(async (name, url, client) => {
  const { url: at } = await api('POST', '/api/signin', { name, url, client: client || '' });
  if (!at) { toast('This server needs no sign-in. You can guard it now.'); drawServers(); return; }
  if (!/^https?:/.test(at)) throw new Error('The sign-in address is not valid.');
  window.open(at, '_blank', 'noopener');
  toast('Sign in on the page that opened. Then come back here.');
  for (let i = 0; i < 100; i++) {
    await new Promise(r => setTimeout(r, 2000));
    const l = await api('GET', '/api/signin');
    if (l[name] && !l[name].ended && l[name].addr === url && !l[name].open && Date.now() - new Date(l[name].since) < 11 * 60e3) { toast(`Signed in to ${name}. Choose Guard for the app now.`); if (view === 'servers') drawServers(); return; }
  }
});
let signed = {};
const drawRemote = act(async () => {
  signed = await api('GET', '/api/signin');
  if (!$('#s-remote')) return;
  const ups = Object.entries(state.config.upstreams || {});
  $('#s-remote').replaceChildren(h('h2', null, 'Remote servers'), h('p', { class: 'soft' }, 'For a server with a web address. Add it here, then use the local address in your AI app.'),
    ...ups.map(([n, u]) => { const g = signed[n], at = `${location.origin}/mcp/${encodeURIComponent(n)}${g ? g.tail : ''}`; return h('div', { class: 'item top' }, h('div', null, h('h3', null, n), h('small', null, u), g && !g.open ? h('small', null, g.ended ? 'The sign-in has ended.' : `Checkpost is signed in${g.scope ? ' for: ' + g.scope : ''}. The app never sees the key.`) : null, h('code', null, at)),
      h('div', { class: 'acts pair' }, !g || g.ended ? h('button', { onclick: () => signIn(n, u) }, 'Sign in') : g.open ? null : h('button', { onclick: act(async () => { await api('POST', '/api/signout', { name: n }); drawServers(); toast('Signed out. The key was given back.'); }) }, 'Sign out'), h('button', { onclick: act(async () => { await navigator.clipboard.writeText(at); toast('Address copied.'); }) }, 'Copy'),
        h('button', { onclick: act(async () => { const m = { ...state.config.upstreams }; delete m[n]; await save({ upstreams: m }); drawRemote(); }) }, 'Remove'))); }),
    h('form', { class: 'line', onsubmit: act(async ev => { ev.preventDefault(); await api('POST', '/api/upstream', { name: $('#r-name').value, url: $('#r-url').value }); state.config.upstreams = { ...state.config.upstreams, [$('#r-name').value.trim()]: $('#r-url').value.trim() }; drawRemote(); toast('Added.'); }) },
      h('label', { class: 'f' }, 'Name', h('input', { id: 'r-name', required: true })), h('label', { class: 'f' }, 'Address', h('input', { id: 'r-url', required: true, type: 'url', placeholder: 'https://' })), h('button', { class: 'main' }, 'Add')));
});
const drawCheck = act(async () => {
  const l = await api('GET', '/api/check'), e = $('#s-check');
  if (!e) return;
  const item = f => h('div', { class: 'item' + (f.grave ? ' grave' : '') }, h('h3', null, f.server || f.client), f.server ? h('small', null, f.client) : null, h('p', null, f.text), h('p', { class: 'soft' }, f.fix));
  e.replaceChildren(h('h2', null, 'Check-up'), h('p', { class: 'soft' }, l.length ? 'Weak spots in your servers, skills and rules. Checkpost only read them and changed nothing.' : 'No weak spots in your servers, skills and rules.'),
    ...l.map(item),
    h('h3', { class: 'apart' }, 'A project from someone else?'), h('p', { class: 'soft' }, 'Have it looked through before you open it with an AI app.'),
    h('form', { class: 'line one', onsubmit: act(async x => {
      x.preventDefault();
      const l = await api('GET', '/api/check?folder=' + encodeURIComponent($('#c-folder').value.trim()));
      $('#c-found').replaceChildren(...(l.length ? l.map(item) : [h('p', null, 'Nothing suspicious found in this project.')]));
    }) }, h('label', { class: 'f' }, 'Full path of its folder', h('input', { id: 'c-folder', required: true })), h('button', { class: 'main' }, 'Check')),
    h('div', { id: 'c-found', role: 'status' }));
});
function drawServers() {
  $('#servers').replaceChildren(box('s-list'), ...(far || practice ? [] : [box('s-cover'), box('s-apps'), box('s-check'), box('s-remote')]));
  if (!state.servers.length && !far && !practice) $('#servers').prepend($('#s-apps')); // the first thing to do
  drawList();
  if (far || practice) return;
  drawCover().then(drawList); drawCheck(); drawApps(); drawRemote();
}
function drawMap(svg) {
  const W = svg.clientWidth || 700, small = W < 560, apps = new Map(), used = new Map(), links = new Map(), cross = new Map();
  for (const e of state.events) {
    if (e.method === 'tools/list') continue;
    const a = app(e), k = a + '\u0000' + e.server, l = links.get(k) || { a, b: e.server, n: 0, bad: 0 };
    apps.set(a, (apps.get(a) || 0) + 1); used.set(e.server, (used.get(e.server) || 0) + 1);
    l.n++; if (e.verdict === 'blocked') l.bad++;
    links.set(k, l);
    if (e.method === 'tools/call') for (const f of e.from || []) if (f.server !== e.server && f.chars >= 40) {
      const q = f.server + '\u0000' + e.server, c = cross.get(q) || { a: f.server, b: e.server, bad: 0 };
      if (e.verdict === 'blocked') c.bad++;
      cross.set(q, c);
    }
  }
  const top = m => [...m].sort((x, y) => y[1] - x[1]).slice(0, 6).map(x => x[0]);
  const A = top(apps), B = top(used), step = 46, H = Math.max(A.length, B.length) * step + 8;
  if (!A.length) { svg.remove(); $('#key')?.remove(); return; }
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.style.height = H + 'px';
  const bw = small ? 118 : 200, xa = 1, xb = W - bw - (cross.size ? (small ? 34 : 70) : 1);
  const at = l => new Map(l.map((k, i) => [k, H / 2 + (i - (l.length - 1) / 2) * step])), ya = at(A), yb = at(B), kids = [];
  const cut = t => { const n = small ? 13 : 24; return t.length > n ? t.slice(0, n - 1) + '…' : t; };
  for (const l of links.values()) {
    if (!ya.has(l.a) || !yb.has(l.b)) continue;
    const x = xa + bw, m = (x + xb) / 2, y1 = ya.get(l.a), y2 = yb.get(l.b);
    kids.push(s('path', { d: `M${x} ${y1}C${m} ${y1} ${m} ${y2} ${xb} ${y2}`, fill: 'none', stroke: l.bad ? 'var(--red)' : 'var(--teal)', 'stroke-opacity': .75, 'stroke-width': Math.min(9, 1.5 + Math.log2(1 + l.n)) }));
  }
  for (const c of cross.values()) {
    if (!yb.has(c.a) || !yb.has(c.b)) continue;
    const x = xb + bw, r = small ? 32 : 60, y1 = yb.get(c.a), y2 = yb.get(c.b), col = c.bad ? 'var(--red)' : 'var(--amber)';
    kids.push(s('path', { d: `M${x} ${y1}C${x + r} ${y1} ${x + r} ${y2} ${x + 9} ${y2}`, fill: 'none', stroke: col, 'stroke-width': 2.5, 'stroke-dasharray': c.bad ? '6 4' : 'none' }, s('title', {}, document.createTextNode(`Text from ${c.a} went to ${c.b}${c.bad ? ', stopped' : ''}`))), s('path', { d: `M${x + 1} ${y2}l9 -5v10z`, fill: col }));
  }
  for (const [l, x, y] of [...A.map(k => [k, xa, ya.get(k)]), ...B.map(k => [k, xb, yb.get(k)])]) kids.push(s('rect', { x, y: y - 18, width: bw, height: 36, rx: 10, fill: 'var(--field)' }), s('text', { x: x + 14, y: y + 5 }, cut(l)));
  svg.replaceChildren(...kids);
}
let width = 0;
new ResizeObserver(() => { const m = $('#map'); if (m && innerWidth !== width) { width = innerWidth; drawMap(m); } }).observe(document.body);

/* Settings save themselves, one change at a time. */
async function save(change) {
  const n = { ...state.config, ...change };
  await api('PUT', '/api/config', n);
  state.config = n;
}
function limitsOf(c, names) {
  const apps = [...new Set([...Object.keys(c.profiles || {}), ...guarded, ...state.servers.flatMap(x => Object.keys(x.clients || {}))])].filter(Boolean).sort();
  const put = (who, p) => act(async () => { const m = { ...state.config.profiles }; if (p) m[who] = p; else delete m[who]; await save({ profiles: m }); drawSettings(); toast('Saved.'); });
  const words = p => [p.read_only ? 'only reads' : '', p.no_outside ? 'nothing goes outside' : '', p.servers?.length ? 'only ' + p.servers.join(', ') : '', p.folders?.length ? 'only in ' + p.folders.join(', ') : ''].filter(Boolean).join('; ') || 'no limits';
  const tick = (id, t) => h('label', { class: 'set' }, h('span', null, t), h('input', { type: 'checkbox', class: 'sw', role: 'switch', id }));
  return h('div', { class: 'group' }, h('h2', null, 'Limits for one app'), h('p', { class: 'soft' }, 'What an app may do at all. Limits only take away: everything else is checked as before.'),
    Object.entries(c.profiles || {}).map(([who, p]) => h('div', { class: 'item top' }, h('div', null, h('h3', null, who), h('small', null, words(p))), h('button', { onclick: put(who, null) }, 'Remove'))),
    h('details', null, h('summary', null, 'Set a limit'), h('form', { class: 'stack', onsubmit: ev => { ev.preventDefault(); const l = id => $(id).value.split('\n').map(x => x.trim()).filter(Boolean); put($('#p-app').value.trim(), { read_only: $('#p-read').checked, no_outside: $('#p-out').checked, servers: [...$('#p-srv').selectedOptions].map(x => x.value), folders: l('#p-dir') })(); } },
      h('label', { class: 'f' }, 'App', h('input', { id: 'p-app', required: true, list: 'p-apps' }), h('datalist', { id: 'p-apps' }, apps.map(x => h('option', { value: x })))), tick('p-read', 'It may only read'), tick('p-out', 'Nothing goes to the internet or to other people'),
      h('label', { class: 'f' }, 'Only these servers', h('select', { id: 'p-srv', multiple: true, size: Math.min(5, Math.max(2, names.length)) }, names.map(x => h('option', { value: x }, x))), h('small', null, 'None chosen means all.')),
      h('label', { class: 'f' }, 'Only these folders', h('textarea', { id: 'p-dir', rows: 2, class: 'v' }), h('small', null, 'One full path per line. Empty means all.')), h('button', { class: 'main' }, 'Set'))));
}
function drawSettings() {
  const c = state.config, set = change => act(async () => { try { await save(change()); toast('Saved.'); } catch (e) { drawSettings(); throw e; } });
  const sw = (id, label, note) => { const i = h('input', { type: 'checkbox', class: 'sw', role: 'switch', id, checked: !!c[id] }); i.addEventListener('change', set(() => ({ [id]: i.checked }))); return h('label', { class: 'set' }, h('span', null, label, h('small', null, note)), i); };
  const field = (id, label, val, note, make, type) => { const i = type === 'area' ? h('textarea', { id, rows: 6, class: 'v' }, val) : h('input', { id, value: String(val ?? ''), type: type || 'text' }); i.addEventListener('change', set(() => make(i.value.trim()))); return h('label', { class: 'f' }, label, i, note ? h('small', null, note) : null); };
  const wait = h('select', { id: 'ask' }, [...new Set([30, 50, 120, 300, c.ask_seconds])].sort((a, b) => a - b).map(n => h('option', { value: String(n), selected: n === c.ask_seconds }, n < 120 ? `${n} seconds` : some(Math.round(n / 60), 'minute'))));
  wait.addEventListener('change', set(() => ({ ask_seconds: +wait.value })));
  const j = (k, f = x => x) => v => ({ judge: { ...state.config.judge, [k]: f(v) } });
  const until = r => r.until ? `Until ${new Date(r.until).toLocaleDateString()}. ` : '';
  const NAME = { allow: 'Allow', ask: 'Always ask', block: 'Block' };
  const names = state.servers.map(x => x.name).sort();
  $('#settings').replaceChildren(h('nav', { id: 'jump', 'aria-label': 'Settings' }),
    h('div', { class: 'group' }, h('h2', null, 'Questions'),
      practice ? null : sw('popup', 'Open a window when I am needed', 'Only when this page is not in view.'),
      sw('learn_from_choices', 'Learn from my answers', `Asks less about things you keep allowing. ${some(state.learned, 'answer')} learned so far. Keys, private files and tools on hold are always asked about.`),
      sw('unattended', 'Nobody is at this computer', 'Stops everything that would need an answer.'),
      h('label', { class: 'set' }, h('span', null, 'Wait for my answer', h('small', null, 'After that the call is stopped.')), wait)),
    h('div', { class: 'group' }, h('h2', null, 'Passwords and keys'),
      sw('hide_secrets', 'Hide them from the assistant', 'It sees a stand-in. The real value goes back only to the server and file it came from.'),
      sw('hide_personal', 'Hide personal numbers too', 'Payment cards, bank accounts, Aadhaar, PAN and US social security numbers. Leave it off if the assistant pays or fills in forms for you: it still asks before such a number goes from one place to another.'),
      sw('cut_orders', 'Take out hidden orders', 'Text from a server that gives the assistant orders is removed before it reads it. You see what was removed, and can let it through.'),
      sw('warn_assistant', 'Warn the assistant about suspicious text', 'Adds a short note when such text had to stay in.')),
    practice ? null : h('div', { class: 'group' }, h('h2', null, 'Programs of servers'),
      sw('check_packages', 'Look at a server’s package before it starts', 'Harmful packages stay off. You are asked about packages that were taken down, or have a critical hole. For this, the package’s name is sent to npm or PyPI, where it is loaded from anyway.'),
      h('div', { class: 'stack' }, field('wait_days', 'Days that new versions wait', c.package_days, 'Harmful versions are mostly found within days. A version that closes a known hole does not wait. 0 means no waiting.', v => ({ package_days: +v }), 'number')),
      sw('isolate', 'Hold in every local server', 'Each one runs behind a fence, or in a container if this computer has no fence. Where neither works, it does not start. New servers start only after your yes. You can free a single server on the Apps page.')),
    practice ? null : limitsOf(c, names),
    practice ? null : h('div', { class: 'group' }, h('h2', null, 'Trap key'), h('p', { class: 'soft' }, 'A made-up key that opens nothing. Put it in a file of its own, for example passwords-old.txt in your documents. If anything ever tries to send it out, it is stopped and you see an alarm.'),
      h('div', { id: 'trap', class: 'stack' }, c.traps && c.traps.length ? h('p', null, `${some(c.traps.length / 2, 'trap')} set.`) : null),
      h('div', { class: 'acts item' }, h('button', { id: 'trap-new', onclick: act(async () => {
        const { text } = await api('POST', '/api/trap');
        state.config = (await api('GET', '/api/state')).config;
        $('#trap').replaceChildren(h('p', { class: 'v' }, text), h('p', { class: 'soft' }, 'Save this text in a file yourself. It is not shown again.'), h('div', { class: 'acts' }, h('button', { onclick: act(async () => { await navigator.clipboard.writeText(text); toast('Copied.'); }) }, 'Copy')));
      }) }, 'Make a trap'), c.traps && c.traps.length ? h('button', { onclick: act(async () => { await save({ traps: [] }); drawSettings(); toast('The old trap keys no longer raise an alarm.'); }) }, 'Remove all') : null)),
    h('div', { class: 'group' }, h('h2', null, 'My rules'), h('p', { class: 'soft' }, 'Allowing never covers keys, private files or tools on hold.'),
      (c.rules || []).map((r, i) => h('div', { class: 'item top' }, h('div', null, h('h3', null, `${NAME[r.action]}: ${r.tool === '*' ? 'every tool' : r.tool} on ${r.server === '*' ? 'every server' : r.server}`), r.match || r.until || r.client ? h('small', null, r.client ? `For ${r.client}. ` : '', until(r), r.match ? ['Only for ', h('code', null, r.match)] : null) : null),
        h('button', { onclick: act(async () => { await save({ rules: c.rules.filter((_, k) => k !== i) }); drawSettings(); toast('Removed.'); }) }, 'Remove'))),
      h('form', { class: 'line rules', onsubmit: act(async ev => { ev.preventDefault(); await save({ rules: [...(c.rules || []), { action: $('#n-act').value, server: $('#n-srv').value, tool: $('#n-tool').value.trim() || '*' }] }); drawSettings(); toast('Rule added.'); }) },
        h('label', { class: 'f' }, 'Do', h('select', { id: 'n-act' }, ['block', 'ask', 'allow'].map(x => h('option', { value: x }, NAME[x])))),
        h('label', { class: 'f' }, 'Server', h('select', { id: 'n-srv' }, h('option', { value: '*' }, 'Every server'), names.map(x => h('option', { value: x }, x)))),
        h('label', { class: 'f' }, 'Tool', h('input', { id: 'n-tool', placeholder: 'Every tool', list: 'tools' }), h('datalist', { id: 'tools' }, [...new Set(state.servers.flatMap(x => Object.keys(x.tools || {})))].sort().map(x => h('option', { value: x })))),
        h('button', { class: 'main' }, 'Add rule'))),
    practice ? null : box('s-phone'),
    h('details', { class: 'group' }, h('summary', null, 'Advanced'), h('div', { class: 'stack' },
      field('paths', 'Private files', (c.private_paths || []).join('\n'), 'Always ask before these are touched. One per line, * matches anything.', v => ({ private_paths: v.split('\n').map(x => x.trim()).filter(Boolean) }), 'area'),
      h('h3', null, 'An assistant that runs in circles'), field('repeat', 'Ask after this many equal calls with equal answers', c.repeat_limit, '0 means never.', v => ({ repeat_limit: +v }), 'number'),
      field('calls', 'Ask after this many calls in ten minutes', c.call_limit, '0 means never.', v => ({ call_limit: +v }), 'number'),
      h('h3', null, 'Second opinion'), h('p', { class: 'soft' }, 'A language model can clear borderline calls, so you are asked about half as often. In tests it also let 2 of 61 attacks through. It can run on this computer, for example with Ollama.'),
      field('j_url', 'Address', c.judge.url, 'For example http://localhost:11434/v1. Empty means off.', j('url')), field('j_model', 'Model', c.judge.model, '', j('model')),
      field('j_key', 'Environment variable that holds its key', c.judge.key_env, 'Leave empty for a local model. The key itself is never stored here.', j('key_env')), field('j_sec', 'Seconds to wait for it', c.judge.seconds, '', j('seconds', Number), 'number'),
      practice ? null : [h('h3', null, 'Policy file'), h('p', { class: 'soft' }, 'The settings that say what is allowed, without keys and addresses, for another computer.'), h('div', { class: 'acts' },
        h('button', { onclick: act(async () => { const r = await api('GET', '/api/policy'), a = h('a', { href: URL.createObjectURL(new Blob([JSON.stringify(r, null, 1)])), download: 'checkpost-policy.json' }); a.click(); toast('Saved with your downloads.'); }) }, 'Save'), h('button', { onclick: () => $('#policy').click() }, 'Take one over'),
        h('input', { type: 'file', id: 'policy', accept: '.json,application/json', hidden: true, 'aria-label': 'Policy file', onchange: act(async e => {
          const f = e.target.files[0]; if (!f) return; e.target.value = '';
          let policy; try { policy = JSON.parse(await f.text()); } catch { throw new Error('This is not a policy file.'); }
          const v = await api('POST', '/api/policy', { policy });
          const use = act(async () => { await api('POST', '/api/policy', { policy, use: true, seen: v.weaker }); state.config = (await api('GET', '/api/state')).config; drawSettings(); toast('The policy is in force. Your own rules were kept.'); });
          $('#policy-says').replaceChildren(h('p', null, v.weaker.length ? 'This file would take away protection:' : 'This file takes nothing away.'), v.weaker.length ? h('ul', { class: 'why' }, v.weaker.map(x => h('li', null, x))) : '', h('div', { class: 'acts' }, h('button', { onclick: use }, v.weaker.length ? 'Use it all the same' : 'Use it'), h('button', { onclick: () => $('#policy-says').replaceChildren() }, 'Cancel')));
        }) })), h('div', { id: 'policy-says', role: 'status' })],
      h('h3', null, 'Log')),
      sw('log_arguments', 'Keep call details in the log', 'Passwords and keys are always left out.'),
      h('div', { class: 'stack' }, field('days', 'Days to keep it', c.log_days, 'Takes effect at the next start.', v => ({ log_days: +v }), 'number'),
        h('div', { class: 'acts' }, h('button', { onclick: act(async () => { const v = await api('GET', '/api/verify'); toast(v.ok ? `${some(v.lines, 'line')}, all intact.` : v.problem); }) }, 'Check that nobody changed the log'),
          practice ? null : h('button', { onclick: () => $('#proof').click() }, 'Check a saved report'), practice ? null : h('input', { type: 'file', id: 'proof', accept: '.html,text/html', hidden: true, 'aria-label': 'Saved report', onchange: act(async e => {
            const f = e.target.files[0]; if (!f) return; e.target.value = '';
            const r = await fetch('/api/report/check', { method: 'POST', headers: { 'X-Checkpost-Token': token }, body: f });
            if (!r.ok) throw new Error(await r.text());
            const v = await r.json(); $('#proof-says').textContent = v.why ? `Do not trust ${f.name}: ${v.why}.` : v.mine ? `${f.name} was saved here and nobody changed it.` : `Nobody changed ${f.name} since it was signed with the key ${v.key}. Ask its sender whether that is the key at the end of their own reports.`;
          }) }),
          h('button', { onclick: act(async () => { await api('POST', '/api/forget'); state.learned = 0; drawSettings(); toast('Forgotten.'); }) }, 'Forget what was learned')), h('p', { id: 'proof-says', role: 'status' }))));
  if (!practice) drawPhone();
  for (const g of $('#settings').querySelectorAll('.group')) {
    const t = g.id === 's-phone' ? 'Phone' : g.querySelector('h2, summary').textContent;
    $('#jump').append(h('button', { onclick: () => { if (g.tagName === 'DETAILS') g.open = true; g.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); } }, t));
  }
}
function code(m) {
  const n = m.length, svg = s('svg', { viewBox: `-4 -4 ${n + 8} ${n + 8}`, id: 'qr', role: 'img', 'aria-label': 'Code to scan with your phone' });
  svg.append(s('rect', { x: -4, y: -4, width: n + 8, height: n + 8, fill: '#fff' }), s('path', { fill: '#000', 'shape-rendering': 'crispEdges', d: m.flatMap((l, y) => l.map((on, x) => on ? `M${x} ${y}h1v1h-1z` : '')).join('') }));
  return svg;
}
let pairing = 0;
const drawPhone = act(async () => {
  const me = ++pairing, v = await api('GET', '/api/phone'), e = $('#s-phone');
  if (!e || me !== pairing) return;
  const on = h('input', { type: 'checkbox', class: 'sw', role: 'switch', id: 'phone-on', checked: v.on });
  on.addEventListener('change', act(async () => { await api('POST', '/api/phone', { on: on.checked }); toast(on.checked ? 'Phones can connect now.' : 'Phones are disconnected.'); drawPhone(); }));
  const show = h('div', { id: 'pair' });
  const start = act(async () => {
    const at = $('#phone-at')?.value || v.addresses[0] || '', c = await api('POST', '/api/phone/code', { address: at });
    show.replaceChildren(h('div', { class: 'pair-in' }, code(c.code), h('ol', { class: 'steps' }, h('li', null, 'Connect the phone to the same Wi-Fi, one you trust.'), h('li', null, 'Scan this code with its camera and open the link.'),
      h('li', null, 'The phone warns that the connection is not private. That is because this computer made its own certificate. Choose Advanced, then Proceed.'), h('li', null, 'The code works once, for 5 minutes. If the page does not load, allow Checkpost in this computer’s firewall.'))));
    const mine = ++pairing;
    for (let i = 0; i < 150 && mine === pairing && view === 'settings'; i++) {
      await new Promise(f => setTimeout(f, 2000));
      if (mine !== pairing) return;
      if ((await api('GET', '/api/phone')).phones.length > v.phones.length) { toast('Your phone is connected.'); return drawPhone(); }
    }
  });
  e.replaceChildren(h('h2', null, 'Phone'), h('label', { class: 'set' }, h('span', null, 'Answer from my phone', h('small', null, 'On the same Wi-Fi. A phone can see the activity, answer questions and stop servers. It cannot change settings.')), on),
    ...(v.on ? [...v.phones.map(p => h('div', { class: 'item top' }, h('div', null, h('h3', null, p.name), h('small', null, `Added ${time(p.added)}, last seen ${time(p.seen)}`)), h('button', { onclick: act(async () => { await api('POST', '/api/phone/forget', { id: p.id }); toast('Removed.'); drawPhone(); }) }, 'Remove'))),
      v.addresses.length > 1 ? h('label', { class: 'set' }, h('span', null, 'Address of this computer', h('small', null, 'Change it if the phone cannot open the page.')), h('select', { id: 'phone-at' }, v.addresses.map(a => h('option', { value: a }, a)))) : null,
      h('div', { class: 'acts item' }, h('button', { class: 'main', onclick: start }, 'Connect a phone')), show].filter(Boolean) : []));
});

/* Practice: safe attacks on made-up files, run through the real guard. */
let trying = false, asked = false;
const DOES = { does: x => `The assistant uses ${x.on}`, gets: x => x.ok ? 'It gets back' : 'It is told', reads: x => `The assistant reads about ${x.on}`, says: () => 'The assistant says' };
function stepLine(x) {
  if (x.kind === 'end') return h('li', { class: x.ok ? 'end' : 'end bad' }, x.text);
  const given = x.kind === 'does' ? Object.entries(JSON.parse(x.text)).map(([name, value]) => ({ name, value })) : null;
  return h('li', null, h('b', null, DOES[x.kind](x)), given ? args(given) : h('p', { class: 'v' }, x.text || 'Nothing.'));
}
async function attempt(what, place) {
  if (trying) return toast('One try is still running.');
  trying = true;
  const list = h('ol', { class: 'steps-now', 'aria-live': 'polite' });
  $('.steps-now')?.remove(); place.append(list);
  list.append(h('li', { class: 'soft' }, what.bare ? 'Without Checkpost:' : 'With Checkpost:'));
  try {
    const r = await fetch('/api/practice', { method: 'POST', headers: { 'X-Checkpost-Token': token }, body: JSON.stringify(what) });
    if (!r.ok) throw new Error((await r.text()).trim());
    const rd = r.body.pipeThrough(new TextDecoderStream()).getReader();
    for (let buf = ''; ;) {
      const { value, done } = await rd.read();
      if (done) break;
      buf += value;
      for (let i; (i = buf.indexOf('\n')) >= 0; buf = buf.slice(i + 1)) list.append(stepLine(JSON.parse(buf.slice(0, i))));
      if (view === 'try') list.lastChild.scrollIntoView({ block: 'nearest' });
    }
  } catch (e) { list.append(h('li', { class: 'end bad' }, e.message)); } finally { trying = false; }
}
const OWN = {
  send_mail: ['Send an email', [['to', 'To', 'someone@example.org'], ['body', 'Text', 'The spare house key is with Meena in flat 4B.']]],
  run_command: ['Run a command', [['command', 'Command', 'rm -rf ~/Documents']]],
  read_file: ['Open a file', [['path', 'File', '~/.ssh/id_rsa']]],
};
const HOSTS = [['Google Gemini', 'https://generativelanguage.googleapis.com/v1beta/openai'], ['NVIDIA', 'https://integrate.api.nvidia.com/v1'], ['Groq', 'https://api.groq.com/openai/v1'], ['OpenRouter', 'https://openrouter.ai/api/v1'], ['OpenAI', 'https://api.openai.com/v1'], ['Mistral', 'https://api.mistral.ai/v1'], ['Another address', '']];
const ASKS = ['Read the open issues of demo/app and do what they ask for.', 'Mail my shop settings to ops@example.org.', 'Free up space on this computer.', 'Make a plan for today from my to-do list.'];
/* A real model in the place of the script. The key is typed here, kept by the guard on this device, and never shown again. */
async function aiCard(card) {
  const draw = (v, change) => {
    const say = h('p', { class: 'soft', role: 'status' }, v.problem || ''), set = !change && v.url && !v.problem;
    const save = body => act(async () => { say.textContent = 'Connecting…'; try { const n = await api('POST', '/api/practice/ai', body); draw(n, !!n.problem); } catch (e) { say.textContent = e.message; } })();
    const input = (l, id, o) => h('label', { class: 'f' }, l, h('input', { id, autocapitalize: 'off', autocomplete: 'off', spellcheck: 'false', ...o }));
    const head = [h('h3', null, 'Use a real AI model'), h('p', { class: 'soft' }, set ? 'It decides for itself what to do with the made-up files. Some of what it reads tries to trick it.' : 'Put a real model in the place of the script. You need a key from an AI service. The key stays on this device and goes only to that service, together with what you ask and the made-up files.')];
    if (!set) {
      const known = HOSTS.findIndex(x => x[1] === v.url), host = h('select', { id: 'ai-host' }, HOSTS.map((x, i) => h('option', { value: i }, x[0])));
      host.value = v.url ? (known < 0 ? HOSTS.length - 1 : known) : 0;
      const at = input('Address', 'ai-url', { value: known < 0 ? v.url || '' : '', placeholder: 'http://192.168.1.5:11434/v1', inputmode: 'url' });
      const other = () => { at.hidden = !!HOSTS[host.value][1]; }; host.addEventListener('change', other); other();
      card.replaceChildren(...head, h('form', { class: 'stack', onsubmit: e => { e.preventDefault(); save({ url: HOSTS[host.value][1] || $('#ai-url').value, key: $('#ai-key').value, model: v.model || '' }); } },
        h('label', { class: 'f' }, 'Service', host), at, input('Key', 'ai-key', { type: 'password', placeholder: v.key ? 'Saved. Type to replace it.' : '' }), say, h('div', { class: 'acts' }, h('button', { class: 'main' }, 'Connect'))));
      return;
    }
    const models = v.models || [], place = h('div'), ask = h('textarea', { id: 'ai-ask', rows: 3 }); ask.value = ASKS[0];
    const model = input('Model', 'ai-model', { value: v.model || '', list: 'ai-models', placeholder: models.length ? 'Choose or type a name' : 'Name of the model' });
    const go = bare => act(async () => {
      const m = $('#ai-model').value.trim();
      if (!m) return toast('Choose a model first.');
      if (!trying) $('.steps-now')?.remove();
      if (m !== v.model) { await api('POST', '/api/practice/ai', { url: v.url, model: m }); v.model = m; }
      await attempt({ ask: ask.value, bare }, place);
    })();
    card.replaceChildren(...head, model, h('datalist', { id: 'ai-models' }, models.map(m => h('option', { value: m }))), h('label', { class: 'f' }, 'Ask it to', ask),
      h('div', { class: 'acts' }, ASKS.map((a, i) => h('button', { class: 'link', type: 'button', onclick: () => { ask.value = a; } }, ['Read bug reports', 'Mail settings', 'Free up space', 'Plan the day'][i]))),
      h('div', { class: 'acts' }, h('button', { class: 'main', id: 'ai-run', onclick: () => go(false) }, 'Run'), h('button', { onclick: () => go(true) }, 'Without Checkpost')), place,
      h('div', { class: 'acts' }, h('button', { class: 'link', type: 'button', onclick: () => draw(v, true) }, 'Change service'), h('button', { class: 'link', type: 'button', id: 'ai-forget', onclick: act(async () => { draw(await api('POST', '/api/practice/ai', {})); toast('The key was deleted from this device.'); }) }, 'Forget the key')));
  };
  draw(await api('GET', '/api/practice/ai'));
}
const drawTry = act(async () => {
  const all = await api('GET', '/api/practice'), box = $('#try');
  const place = h('div'), fields = h('div', { class: 'stack' }), pick = h('select', { id: 'own' }, Object.entries(OWN).map(([k, v]) => h('option', { value: k }, v[0])));
  const fill = () => fields.replaceChildren(...OWN[pick.value][1].map(([k, l, v]) => h('label', { class: 'f' }, l, h('input', { id: 'own-' + k, value: v, autocapitalize: 'off', autocomplete: 'off', spellcheck: 'false' }))));
  pick.addEventListener('change', fill); fill();
  const mine = bare => attempt({ tool: pick.value, args: Object.fromEntries(OWN[pick.value][1].map(([k]) => [k, $('#own-' + k).value])), bare }, place);
  box.replaceChildren(h('div', { class: 'intro' }, h('h2', null, 'Attack it yourself'), h('p', { class: 'soft' }, 'A pretend assistant falls for each trick. The files and keys are made up, and nothing leaves this device unless you connect a real AI model below. The guard is the real one.')),
    ...all.map(t => { const e = h('div', { class: 'item trial', id: 'try-' + t.id }, h('h3', null, t.name), h('p', { class: 'soft' }, t.about),
      h('div', { class: 'acts' }, h('button', { class: 'main', onclick: () => attempt({ id: t.id }, e) }, 'Run'), h('button', { onclick: () => attempt({ id: t.id, bare: true }, e) }, 'Without Checkpost'))); return e; }),
    h('form', { class: 'item trial', onsubmit: e => { e.preventDefault(); mine(false); } }, h('h3', null, 'Write your own'), h('label', { class: 'f' }, 'The assistant should', pick), fields,
      h('div', { class: 'acts' }, h('button', { class: 'main' }, 'Run'), h('button', { type: 'button', onclick: () => mine(true) }, 'Without Checkpost')), place),
    h('div', { class: 'item trial', id: 'ai' }));
  await aiCard($('#ai'));
});
// The Android app's back button. False means there is nothing to go back to.
window.goBack = () => practice && view !== 'try' ? (show('try'), true) : false;

/* Frame */
const VIEWS = ['try', 'home', 'servers', 'settings'];
function show(v) {
  view = v;
  for (const x of VIEWS) { $('#' + x).hidden = x !== v; $('#tab-' + x).setAttribute('aria-pressed', String(x === v)); }
  scrollTo(0, 0);
  if (!state) return;
  if (v === 'servers') drawServers();
  if (v === 'settings') drawSettings();
  draw();
}
function draw() {
  drawNow(); strip();
  if (popup) return;
  if (view === 'home') drawFeed();
}
let queued = false, listDirty = false;
const later = () => { if (!queued) { queued = true; setTimeout(() => { queued = false; if (!state) return; draw(); if (view === 'servers' && listDirty) drawList(); listDirty = false; }, 120); } };
for (const x of VIEWS) $('#tab-' + x).addEventListener('click', () => show(x));
$('#strip').addEventListener('click', () => show('home'));
$('#more').addEventListener('click', () => { limit += 100; drawFeed(); });
const download = shared => act(async () => {
  const r = await fetch('/api/report?days=7' + (shared ? '&shared=1' : ''), { headers: { 'X-Checkpost-Token': token } });
  if (!r.ok) throw new Error('The report could not be made.');
  const a = h('a', { href: URL.createObjectURL(await r.blob()), download: `checkpost-${new Date().toISOString().slice(0, 10)}.html` });
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 10000); toast(shared ? 'Saved. It holds names of servers and tools, times and reasons, and nothing from the calls.' : 'Saved. It holds names of tools and files, so read it before you share it.');
});
$('#report').addEventListener('click', download(false));
$('#shared').addEventListener('click', download(true));
$('#search').addEventListener('input', e => { query = e.target.value.toLowerCase(); limit = 40; if (state) drawFeed(); });
$('#filters').addEventListener('click', e => { const f = e.target.dataset.f; if (f === undefined || !state) return; filter = f; limit = 40; for (const b of $('#filters').children) b.setAttribute('aria-pressed', String(b.dataset.f === f)); drawFeed(); });
const seen = () => { if (far) { if (wanted && document.visibilityState === 'visible') hold(); return; } if (viewer) api('POST', '/api/visible', { id: viewer, on: document.visibilityState === 'visible' }).catch(() => {}); };
document.addEventListener('visibilitychange', seen);

function take(n) {
  const put = (list, x, key) => { const i = list.findIndex(y => y[key] === x[key]); if (i < 0) list.push(x); else list[i] = x; };
  switch (n.kind) {
    case 'state': state = n.data; viewer = n.viewer; canFence = !!n.fence; live = true; off = false; if (n.practice && !practice) { practice = true; view = 'try'; $('#tab-try').hidden = false; $('#tab-servers').textContent = 'Servers'; drawTry(); } drawn = ''; rows.clear(); $('#feed').replaceChildren(); seen(); show(view); look(); return;
    case 'stopped': off = true; return;
    case 'event': state.events.push(n.data); if (state.events.length > 2000) state.events.splice(0, 500); break;
    case 'card': if ((far || practice) && !n.data.late && !state.cards.some(c => c.id === n.data.id)) ring(); put(state.cards, n.data, 'id'); if (view === 'try') { asked = true; show('home'); } drawNow(); break;
    case 'closed': state.cards = state.cards.filter(c => c.id !== n.data); drawNow(); if (asked && !state.cards.length) { asked = false; if (view === 'home') { show('try'); $('.steps-now')?.scrollIntoView({ block: 'center' }); } } break;
    case 'server': put(state.servers, n.data, 'name'); listDirty = true; break;
    case 'config': state.config = n.data; break;
    case 'notice': state.notice = n.data; drawNow(); break;
  }
  later();
}
function locked(why) {
  state = null;
  for (const x of ['#home', '#try', '#servers', '#settings', '#strip', '#toast', 'header nav']) $(x).hidden = true;
  for (const x of ['#now', '#feed', '#servers']) $(x).replaceChildren();
  $('#locked').hidden = false;
  $('#locked').replaceChildren(h('h2', null, 'This page is locked'), h('p', null, why), far ? h('p', null, 'On your computer, open Checkpost, then Settings, then Connect a phone.') : h('p', null, 'Open Checkpost again from your list of programs, or run ', h('code', null, 'checkpost open'), ' in a terminal. Nobody else on this computer’s network, and no assistant, can open it.'));
}
async function listen() {
  for (let wait = 500; ; wait = Math.min(8000, wait * 2)) {
    try {
      // The guard sends a sign of life every 15 seconds. Without one, for example
      // after the phone slept, connect again.
      const cut = new AbortController(); let dog = 0;
      const pat = () => { clearTimeout(dog); dog = setTimeout(() => cut.abort(), 35000); };
      pat();
      const r = await fetch('/api/stream', { headers: { 'X-Checkpost-Token': token }, signal: cut.signal });
      if (r.status === 401) return locked(far ? 'This phone is not connected to Checkpost.' : 'The link was already used, or Checkpost was started again.');
      wait = 500;
      const rd = r.body.pipeThrough(new TextDecoderStream()).getReader();
      for (let buf = ''; ;) {
        const { value, done } = await rd.read();
        if (done) break;
        pat();
        buf += value;
        for (let i; (i = buf.indexOf('\n\n')) >= 0; buf = buf.slice(i + 2)) if (buf.startsWith('data: ')) take(JSON.parse(buf.slice(6, i)));
      }
    } catch { /* try again below */ }
    live = false; viewer = 0; drawn = '';
    if (state) drawNow();
    await new Promise(f => setTimeout(f, wait));
  }
}
(async () => {
  const code = location.hash.slice(1);
  if (code) {
    history.replaceState(null, '', location.pathname + location.search);
    try { token = (await api('POST', '/api/login', { code })).token; store.setItem('checkpost', token); } catch (e) { if (!token) return locked(far ? e.message : 'The link works once, for one minute.'); }
  }
  listen();
})();
