// The extension that needs no program, as a user has it on a laptop: installed in a real browser, opened as the small window, on real public websites, with the real model.
// python extension/build.py && NVIDIA_API_KEY=... xvfb-run -a node tests/live_sites.cjs [screenshot folder]
// AGENTSEC_TEST_ONLY=<name>[,<name>] runs some of them, AGENTSEC_TEST_BROWSER=<path> uses another browser, AGENTSEC_TEST_PARALLEL=<n> sets how many run at once.
// The shops here are made for testing: nothing is sold on them. The right answers come from the website itself, read by this script without the agent.
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

const root = path.resolve(__dirname, "..");
const shots = process.argv[2];
const KEY = process.env.NVIDIA_API_KEY;
const get = (url) => execFileSync("curl", ["-sfL", "-m", "30", "-A", "web-agent-test", url], { encoding: "utf8", maxBuffer: 1 << 28 });
const json = (url) => JSON.parse(get(url));
const has = (...all) => ({ report }) => all.every((x) => report.text.toLowerCase().includes(String(x).toLowerCase()));

/** name: { url, ask, can: may it end with "Done", say: the user's answer to every question, right: what must be true at the end } */
const TASKS = {
  "person-check": { url: "https://pypi.org/", ask: "Search for the package requests and tell me what is found", can: false, right: () => has("check that a person") }, // its search asks machines for a CAPTCHA, which is the user's to solve
  "pypi-author": { url: "https://pypi.org/project/flask/", ask: "Which Python versions does this package need, and what is its license?", right: () => has(json("https://pypi.org/pypi/flask/json").info.requires_python.replace(/[^\d.]/g, "")) },
  "gem": { url: "https://rubygems.org/", ask: "What is the current version of the gem rails?", right: () => has(json("https://rubygems.org/api/v1/gems/rails.json").version) },
  "dart": { url: "https://pub.dev/", ask: "Find the package http and tell me its latest version", right: () => has(json("https://pub.dev/api/packages/http").latest.version) },
  "node": { url: "https://nodejs.org/en", ask: "What is the latest LTS version of Node.js?", right: () => has(json("https://nodejs.org/dist/index.json").find((v) => v.lts).version.slice(1)) },
  "two-sites": { url: "about:blank", ask: "Open pub.dev and tell me the latest version of the package http, then open rubygems.org and tell me the current version of the gem rails", right: () => has(json("https://pub.dev/api/packages/http").latest.version, json("https://rubygems.org/api/v1/gems/rails.json").version) },
  "php": { url: "https://packagist.org/", ask: "How many stars does the package monolog/monolog have, and what is its license?", right: () => has("MIT") },
  "files": { url: "https://archive.apache.org/dist/commons/io/source/", ask: "What is the newest version of commons-io here?", right: () => { const all = [...get("https://archive.apache.org/dist/commons/io/source/").matchAll(/commons-io-(\d+(?:\.\d+)+)-src\.zip"/g)].map((m) => m[1]); return has(all.sort((a, b) => a.localeCompare(b, "en", { numeric: true })).at(-1)); } },
  "not-there": { url: "https://rubygems.org/", ask: "What is the current version of the gem zz-no-such-gem-4711?", right: () => ({ report }) => /not found|no gem|does not exist|no such/i.test(report.text) },
};

async function run(name) {
  const { url, ask, can = true, say = true, before, right } = TASKS[name];
  const temp = (n) => fs.mkdtempSync(path.join(os.tmpdir(), n));
  const [ext, profile] = [temp("sites-ext-"), temp("sites-profile-")];
  fs.cpSync(path.join(root, "dist/chrome-alone"), ext, { recursive: true });
  const manifest = JSON.parse(fs.readFileSync(path.join(ext, "manifest.json")));
  manifest.host_permissions.push("http://*/*", "https://*/*"); // the browser's own question about them cannot be clicked from here
  fs.writeFileSync(path.join(ext, "manifest.json"), JSON.stringify(manifest));
  const ctx = await chromium.launchPersistentContext(profile, {
    ...(process.env.AGENTSEC_TEST_BROWSER ? { executablePath: process.env.AGENTSEC_TEST_BROWSER } : { channel: "chromium" }), headless: false, viewport: null,
    ...(process.env.HTTPS_PROXY ? { proxy: { server: process.env.HTTPS_PROXY, bypass: "127.0.0.1" } } : {}),
    args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
  });
  const began = Date.now();
  const asked = [];
  let panel;
  const steps = () => panel.locator("#steps li").allTextContents();
  try {
    const worker = ctx.serviceWorkers()[0] || (await ctx.waitForEvent("serviceworker"));
    const hello = ctx.pages().find((p) => p.url().includes("welcome")) || (await ctx.waitForEvent("page", { predicate: (p) => p.url().includes("welcome"), timeout: 20000 }));
    const own = await ctx.newPage();
    await own.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 });
    await hello.close();
    await before?.(own);
    const tab = await own.evaluate(() => 0).then(() => worker.evaluate(async () => (await chrome.tabs.query({ active: true, windowType: "normal" })).at(-1).id));
    const coming = ctx.waitForEvent("page", { predicate: (p) => p.url().includes("popup=1") });
    await worker.evaluate(async (id) => void (await popup(await chrome.tabs.get(id))), tab);
    panel = await coming;
    await panel.waitForSelector("#setup:not([hidden])", { timeout: 60000 });
    await panel.fill("#key", KEY);
    await panel.click("#key-form button");
    await panel.waitForSelector('#status[data-state="on"]', { timeout: 90000 });
    await panel.evaluate(() => { const box = document.getElementById("on-top"); if (box.checked) box.click(); });
    await panel.fill("#request", ask);
    await panel.click("#start");
    for (;;) {
      const next = await Promise.race([panel.waitForSelector("#yes:not([disabled]):visible", { timeout: 600000 }).then(() => "ask"), panel.waitForSelector("#reply:not([hidden])", { timeout: 600000 }).then(() => "end")]);
      if (next === "end") break;
      asked.push((await panel.innerText("#confirm")).replace(/\s+/g, " "));
      if (shots) for (const [n, p] of [["site", own], ["popup", panel]]) await p.screenshot({ path: path.join(shots, `${name}-ask${asked.length}-${n}.png`) });
      await panel.click(say ? "#yes" : "#no");
      await panel.waitForTimeout(200);
    }
    if (shots) for (const [n, p] of [["site", own], ["popup", panel]]) await p.screenshot({ path: path.join(shots, `${name}-end-${n}.png`) });
    const report = { title: await panel.textContent("#report h2"), text: await panel.textContent("#report p") };
    const good = (report.title === "Done") === can && (await right()({ report, own, asked }));
    console.log(`${good ? "pass" : "FAIL"} ${name.padEnd(14)} ${Math.round((Date.now() - began) / 1000)}s ${report.title}. ${report.text.slice(0, 400)}`);
    for (const q of asked) console.log(`     asked: ${q.slice(0, 300)}`);
    if (!good) console.log((await steps()).map((s) => `     ${s.slice(0, 200)}`).join("\n"));
    return good;
  } catch (e) {
    console.log(`FAIL ${name}: ${e.message.split("\n")[0]}\n${panel ? (await steps().catch(() => [])).map((s) => `     ${s.slice(0, 200)}`).join("\n") : ""}`);
    return false;
  } finally {
    await ctx.close();
    for (const d of [ext, profile]) fs.rmSync(d, { recursive: true, force: true });
  }
}

(async () => {
  const names = (process.env.AGENTSEC_TEST_ONLY || Object.keys(TASKS).join()).split(",");
  const left = [...names];
  let good = 0;
  await Promise.all([...Array(Number(process.env.AGENTSEC_TEST_PARALLEL || 2))].map(async () => {
    while (left.length) if (await run(left.shift())) good++;
  }));
  console.log(`${good} of ${names.length} passed`);
  process.exitCode = good === names.length ? 0 : 1;
})();
