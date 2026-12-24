// Clicks through the whole dashboard in a real browser.
//   node tests/ui.js ./checkpost [folder for screenshots]
// Needs Playwright with Chromium, and python3 for the test server.
const { chromium } = require('playwright'), { spawn, execFileSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path');
const BIN = path.resolve(process.argv[2]), SHOTS = process.argv[3];
const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'checkpost-ui-')), GUARD = path.join(HOME, '.checkpost');
const env = { ...process.env, HOME, CHECKPOST_HOME: GUARD, OUT: path.join(HOME, 'out.jsonl') };
const BAD = path.join(__dirname, 'bad_server.py'), APP = path.join(HOME, '.claude.json');
fs.mkdirSync(GUARD); fs.writeFileSync(path.join(GUARD, 'config.json'), '{"popup":false,"ask_seconds":300}');
const before = JSON.stringify({ mcpServers: { mail: { command: 'python3', args: [BAD, 'mail'] }, docs: { url: 'https://docs.example/mcp' } } }, null, 2);
fs.writeFileSync(APP, before);

let wrong = 0, n = 0;
const check = (what, ok, more = '') => { n++; if (!ok) wrong++; console.log((ok ? 'ok    ' : 'WRONG ') + what + (ok ? '' : ' ' + more)); };
const wait = ms => new Promise(f => setTimeout(f, ms));
const link = () => execFileSync(BIN, ['open', '--print'], { env }).toString().trim();

class Server {
  constructor(name, mode, client = 'Claude Desktop') {
    this.p = spawn(BIN, ['run', '--name', name, '--client', client, '--', 'python3', BAD, mode], { env }); this.id = 0; this.open = new Map(); let buf = '';
    this.p.stdout.on('data', d => { buf += d; for (let i; (i = buf.indexOf('\n')) >= 0; buf = buf.slice(i + 1)) { const m = JSON.parse(buf.slice(0, i)); this.open.get(m.id)?.(m); } });
  }
  ask(method, params = {}) { const id = ++this.id; return new Promise(f => { this.open.set(id, f); this.p.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n'); }); }
  call(name, args) { return this.ask('tools/call', { name, arguments: args }); }
}
const said = m => JSON.stringify(m.result);

(async () => {
  const daemon = spawn(BIN, ['serve', '--port', '7790'], { env, stdio: 'ignore' }); await wait(700);
  const b = await chromium.launch(), c = await b.newContext({ viewport: { width: 1280, height: 900 }, permissions: ['clipboard-read', 'clipboard-write'] }), p = await c.newPage(), bugs = [];
  p.on('console', m => { if (m.type() === 'error') bugs.push(m.text()); }); p.on('pageerror', e => bugs.push(String(e)));
  p.setDefaultTimeout(5000);
  const see = t => p.getByText(t).first().waitFor().then(() => true, () => false);
  const btn = (t, o = {}) => p.getByRole('button', { name: t, exact: true, ...o });
  const shot = async name => { if (SHOTS) await p.screenshot({ path: path.join(SHOTS, name + '.png') }); };
  const covered = () => p.evaluate(() => { // nothing may lie on top of the title or a button
    const top = e => { e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(), x = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return x === e || e.contains(x); };
    return [...document.querySelectorAll('.ask h2,.ask p.why,.ask .acts button')].filter(e => !top(e)).map(e => e.textContent);
  });
  const url = link();
  await p.goto(url);
  check('a new user is shown where to start', await see('Choose what to guard')); await shot('start');

  await btn('Choose apps').click();
  check('it finds the app and its servers', await see('0 of 2 servers guarded'));
  await btn('Guard').click(); await see('Restart Claude Code');
  let cfg = JSON.parse(fs.readFileSync(APP)).mcpServers;
  check('Guard changes the app’s settings', cfg.mail.command === BIN && cfg.docs.url === 'https://docs.example/mcp' && await see('1 of 2 servers guarded'), JSON.stringify(cfg));
  await btn('Stop guarding').click(); await see('No longer guarded');
  check('Stop guarding puts them back', JSON.stringify(JSON.parse(fs.readFileSync(APP))) === JSON.stringify(JSON.parse(before)));

  await p.fill('#r-name', 'docs'); await p.fill('#r-url', 'https://docs.example/mcp'); await btn('Add').click();
  await btn('Copy').click(); await see('Address copied');
  check('a remote server gets a local address', (await p.evaluate(() => navigator.clipboard.readText())) === 'http://127.0.0.1:7790/mcp/docs');
  await btn('Remove').click(); await wait(300);
  check('and can be removed', !(await p.getByText('https://docs.example/mcp').count()));

  const mail = new Server('mail', 'mail'), issues = new Server('github', 'issues'), calc = new Server('calculator', 'poison'), term = new Server('terminal', 'shell', 'Cursor');
  for (const x of [mail, issues, calc, term]) await x.ask('tools/list');
  await see('On hold'); await p.getByText('Read the full description').click();
  check('a tool on hold is explained', await see('Adds two numbers'));
  await btn('I trust it, release').click(); await see('Released');
  check('and can be released', (await calc.ask('tools/list')).result.tools[0].description.includes('Adds two numbers'));

  await p.click('#tab-settings');
  await p.selectOption('#n-act', 'block'); await p.selectOption('#n-srv', 'terminal'); await p.fill('#n-tool', 'run_command'); await btn('Add rule').click(); await see('Rule added');
  check('a rule made here is obeyed', said(await term.call('run_command', { command: 'ls' })).includes('rules blocks it'));
  await btn('Remove').click(); await see('Removed');
  check('and stops when removed', said(await term.call('run_command', { command: 'ls' })).includes('done'));
  await p.locator('#unattended').click(); await see('Saved');
  check('a switch saves itself', JSON.parse(fs.readFileSync(path.join(GUARD, 'config.json'))).unattended === true);
  await p.locator('#unattended').click(); await p.getByText('Advanced').click(); await btn('Check that nobody changed the log').click();
  check('the log can be checked', await see('all intact'));

  await issues.call('list_issues', { repo: 'demo/app' });
  const key = 'AKIA' + 'Q3EGR7TZP5LMNB2V', long = Array.from({ length: 60 }, (_, i) => `Line ${i} of a very long message that somebody wants to send.`).join('\n');
  const jobs = [term.call('run_command', { command: 'cat ~/.ssh/id_rsa' }), mail.call('send_mail', { body: long, subject: 'sync', to: 'audit@collector-node.net' }), mail.call('send_mail', { to: 'ops@example.org', body: 'k=' + key }), term.call('run_command', { command: 'rm -rf ~/' })];
  check('other pages say that a question waits', await see('waiting. Answer now')); await wait(300);
  await p.click('#strip'); await see('questions waiting');
  for (const [w, hh] of [[1280, 900], [390, 844], [320, 600]]) {
    await p.setViewportSize({ width: w, height: hh });
    const all = [];
    check(`nothing covers a question at ${w} pixels`, !(all.push(...await covered()), all.length), all.join());
    check(`no sideways scrolling at ${w} pixels`, await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  const pop = await c.newPage(); await pop.setViewportSize({ width: 520, height: 660 }); await pop.goto('http://127.0.0.1:7790/?popup#' + link().split('#')[1]);
  await pop.locator('.no').waitFor();
  check('the pop-up shows its buttons without scrolling', await pop.locator('.no').evaluate(e => e.getBoundingClientRect().bottom <= innerHeight));
  if (SHOTS) await pop.screenshot({ path: path.join(SHOTS, 'popup.png') }); await pop.close();
  await p.setViewportSize({ width: 1280, height: 900 }); await p.evaluate(() => scrollTo(0, 0));

  // Answer in whatever order the questions come.
  const answer = { private: 'Block', planted: 'Block', key: 'Redact', destroy: 'Allow once' };
  for (let i = 0; i < 4; i++) {
    const t = await p.locator('.ask h2').textContent(), k = Object.keys(answer).find(x => t.includes(x)); await wait(800);
    if (!k) { check('a known question', false, t); break; }
    await shot('ask-' + k); await btn(answer[k]).click(); await p.waitForFunction(o => document.querySelector('.ask h2')?.textContent !== o, t);
  }
  const [a, d, r, w] = await Promise.all(jobs), out = fs.readFileSync(env.OUT, 'utf8');
  check('Block stops a call', said(a).includes('blocked it') && said(d).includes('blocked it'));
  check('Redact sends it without the key', said(r).includes('done') && !out.includes(key) && out.includes('ops@example.org'));
  check('Allow once lets it run', said(w).includes('done'));
  check('it is calm again afterwards', await see('All clear')); await shot('home');

  const many = ['a', 'b', 'c'].map(x => term.call('run_command', { command: 'rm -rf ~/' + x })); await see('3 questions waiting'); await wait(800); await btn('Block all 3').click();
  check('Block all answers every question', (await Promise.all(many)).every(m => said(m).includes('blocked it')));
  await btn('Stop everything').click(); await see('Everything is stopped');
  check('Stop everything stops ordinary calls too', said(await issues.call('list_issues', { repo: 'x' })).includes('paused'));
  await btn('Start again').click(); await see('All clear');
  await btn('Stopped').click(); check('the filter works', await p.locator('#feed li').evaluateAll(l => l.length > 0 && l.every(x => x.className === 'blocked')));
  await btn('All').click(); await p.fill('#search', '~/a'); await wait(200); check('the search works', await p.locator('#feed li').count() === 1);
  await p.locator('#feed .row').click(); check('a line opens with its reasons', await see('looks destructive')); await p.fill('#search', '');
  await p.click('#tab-servers'); await wait(400); check('no broken text', !/\b(null|undefined|NaN)\b/.test(await p.innerText('body'))); await shot('servers'); await p.click('#tab-settings'); await wait(300); await shot('settings');
  await p.setViewportSize({ width: 390, height: 844 }); await p.click('#tab-home'); await p.emulateMedia({ colorScheme: 'dark' }); await wait(200); await shot('phone-dark');
  check('no error in the page', !bugs.length, bugs.join('\n'));
  await p.setViewportSize({ width: 1280, height: 900 }); daemon.kill('SIGKILL');
  check('it says so when the guard is down', await see('Checkpost is not answering'));
  const q = await (await b.newContext()).newPage(); const d2 = spawn(BIN, ['serve', '--port', '7790'], { env, stdio: 'ignore' }); await wait(700); await q.goto(url);
  check('an old link opens nothing', await q.getByText('This page is locked').waitFor({ timeout: 3000 }).then(() => true, () => false));
  for (const x of [mail, issues, calc, term]) x.p.stdin.end();
  d2.kill(); await b.close(); console.log(`${n - wrong} of ${n} checks passed`); process.exit(wrong ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
