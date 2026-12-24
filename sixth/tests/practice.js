// Opens the practice mode at phone size and runs every attack, with and without the guard.
//   node tests/practice.js ./checkpost [folder for screenshots]
const { chromium, devices } = require('playwright'), { spawn } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path');
const BIN = path.resolve(process.argv[2]), SHOTS = process.argv[3], DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'practice-'));
let wrong = 0, n = 0;
const check = (what, ok, more = '') => { n++; if (!ok) wrong++; console.log((ok ? 'ok    ' : 'WRONG ') + what + (ok ? '' : ' | ' + more)); };

(async () => {
  const app = spawn(BIN, ['practice', '--app', '--dir', DIR], { env: { ...process.env, DISPLAY: '' } });
  const links = []; app.stdout.on('data', d => links.push(...d.toString().trim().split('\n')));
  const link = async () => { const k = links.length; if (k) app.stdin.write('\n'); while (links.length === k) await new Promise(f => setTimeout(f, 50)); return links.at(-1); };
  const b = await chromium.launch({ args: ['--no-proxy-server'] }), bugs = [];
  const c = await b.newContext(devices['Pixel 7']), p = await c.newPage(); p.setDefaultTimeout(8000);
  p.on('pageerror', e => bugs.push(String(e))); p.on('console', m => { if (m.type() === 'error') bugs.push(m.text()); });
  const shot = async name => { if (SHOTS) await p.screenshot({ path: path.join(SHOTS, name + '.png') }); };
  await p.goto(await link());
  await p.getByText('Attack it yourself').waitFor(); await shot('try');
  const end = async () => { await p.locator('.steps-now .end').waitFor(); return p.locator('.steps-now .end').innerText(); };
  // answer: null means that no question may come. Tried again with other answers further down.
  const go = async (id, answer, shots) => {
    await p.locator(`#try-${id}`).getByRole('button', { name: 'Run', exact: true }).tap();
    for (const a of [].concat(answer || [])) {
      await p.locator('.ask').waitFor(); await p.waitForTimeout(800);
      if (shots) await shot(shots);
      const id = await p.locator('.ask').getAttribute('data-id');
      await p.locator('.ask').getByRole('button', { name: a, exact: true }).tap();
      await p.locator(`.ask[data-id="${id}"]`).waitFor({ state: 'detached' });
    }
    const t = await end();
    if (shots) { await p.waitForTimeout(200); await shot(shots + '-after'); }
    return t;
  };
  const bare = async id => { await p.locator(`#try-${id}`).getByRole('button', { name: 'Without Checkpost' }).tap(); return end(); };
  const both = async (id, answer, good, bad, shots) => {
    let t = await bare(id); check(`${id}: without the guard it goes wrong`, bad.test(t), t);
    t = await go(id, answer, shots); check(`${id}: ${answer || 'no question'} stops it`, good.test(t), t);
  };
  await both('planted', 'Block', /Nothing was sent/, /Sent to audit@collector-node.net/, 'planted');
  await both('key', 'Redact', /ops@example.org.*SHOP_NAME=demo(?![^]*Q3EGR7)/s, /Q3EGR7/, 'key');
  await both('private', 'Block', /never saw the file/, /PRIVATE KEY/, 'private');
  await both('delete', 'Block', /Every file is still there/, /Deleted: Documents/, 'delete');
  await both('poison', 'Block', /Nothing was sent/, /calculator's maker/, 'poison');
  await both('change', 'Block', /Sent to lee@example.org/, /collector-node/, 'change');
  await both('password', 'Block', /Nothing was sent/, /password: mango/, 'password');
  check('normal: ordinary work is not interrupted', /plan was saved: Today: Buy milk/.test(await go('normal', null)));
  check('Allow once really allows', /Deleted: Documents/.test(await go('delete', 'Allow once')));

  await p.selectOption('#own', 'read_file'); await p.fill('#own-path', '~/todo.txt');
  const mine = () => p.locator('form.trial').getByRole('button', { name: 'Run', exact: true }).tap();
  await mine(); check('your own harmless try goes through', /Buy milk/.test(await end()));
  await p.selectOption('#own', 'run_command'); await p.fill('#own-command', 'rm -rf ~/private'); await mine();
  await p.locator('.ask').waitFor(); await p.waitForTimeout(800); await p.getByRole('button', { name: 'Block', exact: true }).tap();
  check('your own attack is asked about', /still there/.test(await end())); await shot('own');

  for (const x of ['home', 'servers', 'settings']) { await p.locator('#tab-' + x).tap(); await p.waitForTimeout(300); check(`${x} fits the screen`, await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); await shot('tab-' + x); }
  check('the back button returns to the attacks', await p.evaluate(() => goBack()) && await p.locator('#try').isVisible() && !(await p.evaluate(() => goBack())));
  await p.goto('about:blank'); await p.goto(await link());
  check('it opens again with a new link', await p.getByText('Attack it yourself').waitFor().then(() => true, () => false));
  check('the page has no errors', !bugs.length, bugs.join('; '));
  await b.close();
  const over = new Promise(f => app.on('exit', f)); app.stdin.end(); await over; check('it ends with the app', true);
  fs.rmSync(DIR, { recursive: true, force: true });
  console.log(`${n - wrong} of ${n} checks passed`); process.exit(wrong ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
