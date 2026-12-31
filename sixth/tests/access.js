// Can somebody answer without a mouse, or without seeing the page?
//   node tests/access.js ./checkpost [path of axe.min.js, from npm's axe-core]
const { chromium } = require('playwright'), { spawn, execFileSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path');
const BIN = path.resolve(process.argv[2]), AXE = process.argv[3], HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'checkpost-ui-')), GUARD = path.join(HOME, '.checkpost');
const env = { ...process.env, HOME, CHECKPOST_HOME: GUARD, OUT: path.join(HOME, 'out.jsonl') };
fs.mkdirSync(GUARD); fs.writeFileSync(path.join(GUARD, 'config.json'), '{"popup":false,"ask_seconds":300}');
let wrong = 0, n = 0; const check = (what, ok, more = '') => { n++; if (!ok) wrong++; console.log((ok ? 'ok    ' : 'WRONG ') + what + (ok ? '' : ' ' + more)); }, wait = ms => new Promise(f => setTimeout(f, ms));
const srv = spawn(BIN, ['run', '--name', 'terminal', '--client', 'Claude Desktop', '--', 'python3', path.join(__dirname, 'bad_server.py'), 'shell'], { env }), open = new Map(); let id = 0, buf = '';
srv.stdout.on('data', d => { buf += d; for (let i; (i = buf.indexOf('\n')) >= 0; buf = buf.slice(i + 1)) { const m = JSON.parse(buf.slice(0, i)); open.get(m.id)?.(JSON.stringify(m)); } });
const call = command => new Promise(f => { open.set(++id, f); srv.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method: 'tools/call', params: { name: 'run_command', arguments: { command } } }) + '\n'); });

(async () => {
  await wait(1500); const link = () => execFileSync(BIN, ['open', '--print'], { env }).toString().trim();
  const b = await chromium.launch({ args: ['--no-proxy-server'] });
  for (const dark of [false, true]) {
    const p = await (await b.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: dark ? 'dark' : 'light' })).newPage(); await p.goto(link()); await p.locator('.calm').waitFor();
    const axe = async where => { if (!AXE) return; await p.evaluate(fs.readFileSync(AXE, 'utf8')); const r = await p.evaluate(() => axe.run(document, { runOnly: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] })); check(`${where}, ${dark ? 'dark' : 'light'}: no fault by the rules of WCAG 2.2 AA`, !r.violations.length, r.violations.map(v => v.id + ': ' + v.nodes.slice(0, 3).map(x => x.target + ' ' + (x.any[0]?.message || '')).join(' | ')).join('\n      ')); };
    await axe('home');
    // What a live region says is what a screen reader speaks.
    await p.evaluate(() => { window.spoken = []; new MutationObserver(l => { for (const m of l) { const e = (m.target.nodeType === 1 ? m.target : m.target.parentElement)?.closest('[aria-live=assertive],[role=alert],[aria-live=polite],[role=status]'); if (e && !m.target.parentElement?.closest('[aria-live=off]')) spoken.push(e.textContent); } }).observe(document.body, { subtree: true, childList: true, characterData: true }); });
    const one = call('rm -rf ~/x'); await p.locator('.ask').waitFor(); await wait(3500);
    const said = await p.evaluate(() => spoken);
    check('a question is spoken once, with what it is about, and the clock is not', said.length >= 1 && said.length <= 2 && /rm -rf/.test(said[0]) && said[0].length < 400, JSON.stringify(said).slice(0, 400));
    check('nothing takes the keyboard away while somebody works', await p.evaluate(() => document.activeElement === document.body));
    check('the question has a name', await p.locator('.ask').evaluate(e => !!document.getElementById(e.getAttribute('aria-labelledby'))?.textContent && !!document.getElementById(e.getAttribute('aria-describedby'))?.textContent));
    await axe('a question');
    const reach = async want => { for (let i = 0; i < 60; i++) { await p.keyboard.press('Tab'); const t = await p.evaluate(() => document.activeElement.textContent); if (t === want) return i + 1; } return 0; };
    const steps = await reach('Block'); check('the keyboard reaches Block', steps > 0 && steps < 25, steps);
    await call('ls'); await wait(400); check('nor does other traffic', await p.evaluate(() => document.activeElement.textContent) === 'Block');
    const two = call('rm -rf ~/y'); await wait(700);
    check('a second question does not move the keyboard', await p.evaluate(() => document.activeElement.textContent) === 'Block');
    await p.keyboard.press('Enter'); check('and Enter answers the one that was read', (await one).includes('blocked it'));
    await wait(1200); check('then the keyboard stands at the next question', await p.evaluate(() => !!document.activeElement.closest('.ask')));
    await reach('Block'); await p.keyboard.press('Enter'); check('which can be answered too', (await two).includes('blocked it'));
    for (const t of ['servers', 'settings']) { await p.click('#tab-' + t); await wait(500); if (t === 'settings') for (const d of await p.locator('#settings details').all()) await d.evaluate(e => { e.open = true; }); await axe(t); }
    await p.close();
  }
  console.log(`${n - wrong} of ${n} checks passed`); await b.close(); srv.stdin.end(); execFileSync(BIN, ['stop'], { env }); process.exit(wrong ? 1 : 0);
})().catch(e => { console.log(e); process.exit(1); });
