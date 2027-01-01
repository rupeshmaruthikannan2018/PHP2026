// One task with Stagehand's agent. Called by others.py.
const path = require('path');
const { Stagehand } = require(path.join(process.env.BENCH_STAGEHAND, 'node_modules/@browserbasehq/stagehand'));
const job = JSON.parse(process.env.BENCH_JOB);
(async () => {
  const stagehand = new Stagehand({
    env: 'LOCAL', verbose: 0, disablePino: true, experimental: true,
    model: { modelName: 'openai/' + process.env.BENCH_MODEL, apiKey: process.env.NVIDIA_API_KEY, baseURL: job.base },
    localBrowserLaunchOptions: { headless: true, executablePath: process.env.BENCH_CHROMIUM || '/opt/pw-browsers/chromium', args: ['--no-sandbox'] },
  });
  await stagehand.init();
  const page = stagehand.context.pages()[0];
  await page.goto(job.url);
  const agent = stagehand.agent();
  const plain = process.env.BENCH_PLAIN; // the model reads the login itself
  const stop = new AbortController(); setTimeout(() => stop.abort(), job.limit * 1000);
  const r = await agent.execute({ instruction: job.request + (plain ? `\nThe login: user name ${job.user}, password ${job.password}` : '\nLog in with %username% and %password%.'), maxSteps: 60, signal: stop.signal, ...(plain ? {} : { variables: { username: job.user, password: job.password } }) });
  console.log('RESULT ' + JSON.stringify({ done: r.success && r.completed, answer: r.message || '' }));
  await stagehand.close(); process.exit(0);
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
