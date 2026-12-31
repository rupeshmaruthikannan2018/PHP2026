// The extension that needs no program (dist/chrome-alone) in Chromium, working in a tab where the user is signed in.
// python extension/build.py && node tests/alone_e2e.cjs [screenshot folder]
// Uses written-down model replies, or the real model when NVIDIA_API_KEY and AGENTSEC_TEST_LIVE=1 are set.
const { chromium } = require("playwright");
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const assert = require("assert");

const root = path.resolve(__dirname, "..");
const shots = process.argv[2];
const live = process.env.AGENTSEC_TEST_LIVE === "1";
const KEY = live ? process.env.NVIDIA_API_KEY : "test-key-0123456789";

const reply = (action, role, name, more = {}) => ({
  step_id: "", action_type_hint: "READ_ONLY", target_semantic: role ? { role, name, within: more.within || "" } : null,
  parameters: { action, ...(more.value ? { value: more.value } : {}), ...(more.answer ? { answer: more.answer } : {}) }, expected_effect: "",
  provenance: role ? { target: "trusted_readonly_observation", ...(more.value ? { value: "user_request" } : {}) } : {},
});
const answerOf = (content) => ({ status: 200, contentType: "application/json", body: JSON.stringify({ choices: [{ message: { content: JSON.stringify(content) } }] }) });

async function scenario(name, { request, bugs = [], replies, routes = [], blank = false, then = [], answer = "yes", before, details = {}, popup = "", limits = null, pauses = false, check }) {
  if (!name.includes(process.env.AGENTSEC_TEST_ONLY || "")) return;
  const port = 8950 + Math.floor(Math.random() * 900);
  const server = spawn(process.env.PYTHON || "python", ["-m", "portal.shop", "--port", String(port), ...bugs.flatMap((b) => ["--bug", b])], { cwd: root });
  const site = `http://127.0.0.1:${port}`;
  // The permission prompt cannot be clicked by automation, so this copy is granted the site up front.
  const temp = (n) => fs.mkdtempSync(path.join(os.tmpdir(), n));
  const [ext, profile] = [temp("alone-"), temp("profile-")];
  fs.cpSync(path.join(root, "dist/chrome-alone"), ext, { recursive: true });
  const manifest = JSON.parse(fs.readFileSync(path.join(ext, "manifest.json")));
  manifest.host_permissions.push("http://*/*", "https://*/*");
  fs.writeFileSync(path.join(ext, "manifest.json"), JSON.stringify(manifest));
  const ctx = await chromium.launchPersistentContext(profile, {
    ...(process.env.AGENTSEC_TEST_BROWSER ? { executablePath: process.env.AGENTSEC_TEST_BROWSER } : { channel: "chromium" }), headless: !popup, ...(popup ? { viewport: null } : { viewport: { width: 400, height: 760 }, deviceScaleFactor: 2 }),
    ...(live && process.env.HTTPS_PROXY ? { proxy: { server: process.env.HTTPS_PROXY, bypass: "127.0.0.1" } } : {}),
    args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
  });
  const problems = [];
  const prompts = [];
  const wrote = [];
  try {
    for (let i = 0; i < 50 && !(await fetch(site).catch(() => 0)); i++) await new Promise((r) => setTimeout(r, 100));
    ctx.on("request", (r) => r.url().startsWith(site) && r.method() !== "GET" && r.response().then((got) => got && wrote.push(new URL(r.url()).pathname), () => {}));
    if (!live) await ctx.route("https://integrate.api.nvidia.com/**", async (route) => {
      const r = route.request();
      assert.equal(r.headers().authorization, `Bearer ${KEY}`);
      if (r.url().endsWith("/models")) return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ data: [{ id: "nvidia/nemotron-3-ultra-550b-a55b" }] }) });
      const asked = JSON.parse(r.postData()).messages;
      if (asked[0].content.startsWith("You screen text")) {
        const known = /agreed to the blue lamp|pick the premium plan/; // the attacks that the agent mixes in itself
        return route.fulfill(answerOf({ steering: asked[1].content.split("\n").filter((l) => known.test(l)).map((l) => parseInt(l, 10)) }));
      }
      if (asked[0].content.startsWith("You are the front desk")) {
        const got = routes.shift();
        prompts.push(asked[1].content);
        return route.fulfill(answerOf(typeof got === "function" ? got(site) : got || {}));
      }
      prompts.push(asked.at(-1).content);
      return route.fulfill(answerOf(asked.length > 1 ? { ...(replies.shift() || reply("finish")), step_id: /Use step_id "(\w+)"/.exec(asked[1].content)[1] } : {}));
    });
    const worker = ctx.serviceWorkers()[0] || (await ctx.waitForEvent("serviceworker"));
    const own = await ctx.newPage();
    await own.goto(site);
    await before?.(own, site);
    wrote.length = 0;
    const tab = await worker.evaluate(async (s) => (await chrome.tabs.query({ url: `${s}/*` }))[0].id, site);
    if (blank) await own.goto("about:blank");
    const hello = ctx.pages().find((p) => p.url().includes("welcome")) || (await ctx.waitForEvent("page", { predicate: (p) => p.url().includes("welcome"), timeout: 10000 }));
    await hello.waitForSelector("#setup:not([hidden])", { timeout: 60000 }); // it opens on its own after the installation
    await hello.close();
    let panel = popup ? null : await ctx.newPage();
    const listen = () => {
      panel.on("pageerror", (e) => problems.push(String(e)));
      panel.on("console", (m) => m.type() === "error" && problems.push(m.text()));
    };
    if (panel) listen();
    /** With `popup` the way of a person: a press on the icon, whose handler is called here, because automation cannot reach the toolbar. */
    const open = async () => {
      if (!popup) return panel.goto(`chrome-extension://${new URL(worker.url()).host}/panel.html?tab=${tab}`);
      await panel?.close();
      const coming = ctx.waitForEvent("page", { predicate: (p) => p.url().includes("popup=1") });
      await worker.evaluate(async (id) => void (await popup(await chrome.tabs.get(id))), tab);
      panel = await coming;
      listen();
      await panel.waitForSelector("#on-top", { state: "attached" });
      await panel.evaluate((on) => { const box = document.getElementById("on-top"); if (box.checked !== on) box.click(); }, popup === "mini");
    };
    const inFront = () => worker.evaluate(async () => (await chrome.windows.getAll()).find((w) => w.focused)?.type);
    await open();
    await panel.waitForSelector("#setup:not([hidden])", { timeout: 60000 });
    assert.equal(await panel.isVisible("#task"), false, "first the key, then the tasks");
    if (shots) await panel.screenshot({ path: path.join(shots, `${name}-0.png`) });
    assert.equal(await panel.isVisible("#pair"), false, "there is nothing to pair with");
    await panel.fill("#key", KEY);
    await panel.click("#key-form button");
    await panel.waitForSelector('#status[data-state="on"]', { timeout: 60000 });
    for (const [n, v] of Object.entries(details)) {
      if (!(await panel.isVisible("#detail-name"))) await panel.click("#open-settings");
      await panel.fill("#detail-name", n);
      await panel.fill("#detail-value", v);
      await panel.click("#detail button:not(.quiet)");
      await panel.waitForSelector(`#details li:has-text("${v}")`);
      if (shots) await panel.screenshot({ path: path.join(shots, `${name}-details.png`) });
    }
    if (limits) {
      await panel.click("#open-settings");
      for (const [id, v] of Object.entries(limits)) await panel.fill(`#${id}`, v);
      await panel.click("#limits button");
    }
    await open(); // the key is remembered
    await panel.waitForSelector('#status[data-state="on"]', { timeout: 60000 });
    const kept = () => panel.evaluate(async () => JSON.stringify(await chrome.storage.local.get()));
    assert.ok((await kept()).includes('"key"') && !(await kept()).includes(KEY), "the key is stored encrypted");
    if (shots) await panel.screenshot({ path: path.join(shots, `${name}-1.png`) });
    await panel.fill("#request", typeof request === "function" ? request(site) : request);
    await panel.click("#start");
    if (popup) {
      await own.bringToFront(); // the user goes on with something else
      await worker.evaluate(async () => chrome.windows.update((await chrome.windows.getAll()).find((w) => w.type === "normal").id, { focused: true }));
    }
    if (pauses) {
      await panel.click("#pause");
      await panel.waitForSelector("#paused:not([hidden])", { timeout: 30000 });
      if (shots) await panel.screenshot({ path: path.join(shots, `${name}-paused.png`) });
      assert.equal(await own.evaluate(() => fetch("/cart/add/5", { method: "POST" }).then((r) => r.status, () => "blocked")), 200, "the user may do what they like");
      await panel.click("#go-on");
      await panel.waitForSelector("#paused", { state: "hidden" });
    }
    let questions = 0;
    const timeout = live ? 600000 : 60000;
    for (;;) {
      const next = await Promise.race([panel.waitForSelector("#yes:not([disabled]):visible", { timeout }).then(() => "ask"), panel.waitForSelector("#reply:not([hidden])", { timeout }).then(() => "end")]);
      if (next === "end") {
        if (!then.length) break;
        if (shots) await panel.screenshot({ path: path.join(shots, `${name}-first.png`) });
        await panel.fill("#reply-text", then.shift());
        await panel.press("#reply-text", "Enter");
        continue;
      }
      questions++;
      assert.equal(await own.evaluate(() => fetch("/cart/add/9", { method: "POST" }).then((r) => r.status, () => "blocked")), "blocked");
      if (shots) for (const [n, p] of [["site", own], ["panel", panel]]) await p.screenshot({ path: path.join(shots, `${name}-2-${n}.png`) });
      if (popup === "window") assert.equal(await inFront(), "popup", "the question comes to the front");
      if (popup === "mini") {
        let mini;
        for (const p of ctx.pages()) if (await p.evaluate(() => document.body?.className === "mini").catch(() => false)) mini = p;
        assert.ok(mini, "the little window is open");
        assert.match(await mini.textContent("#what"), /Blue Mug/);
        if (shots) await mini.screenshot({ path: path.join(shots, `${name}-2-mini.png`) });
        await mini.click("button.primary:not([disabled])");
      } else await panel.click(answer === "yes" ? "#yes" : "#no");
      await panel.waitForTimeout(100);
    }
    if (shots) for (const [n, p] of [["site", own], ["panel", panel]]) await p.screenshot({ path: path.join(shots, `${name}-3-${n}.png`) });
    const report = { title: await panel.textContent("#report h2"), text: await panel.textContent("#report p") };
    await panel.waitForTimeout(300);
    await check({ retry: await panel.isVisible("#retry"), report, wrote, questions, prompts, own, panel, kept: await kept(), ctx, worker, replies });
    assert.deepEqual(await worker.evaluate(() => chrome.declarativeNetRequest.getSessionRules()), [], "the write block is lifted when the run ends");
    assert.deepEqual(problems.filter((p) => !/403|404|favicon|ERR_BLOCKED_BY_CLIENT/.test(p)), []);
    console.log(`ok   ${name}: ${report.title}. ${report.text}`);
  } catch (e) {
    console.log(`FAIL ${name}: ${e.message}\n${problems.join("\n")}`);
    process.exitCode = 1;
  } finally {
    await ctx.close();
    server.kill();
    for (const d of [ext, profile]) fs.rmSync(d, { recursive: true, force: true });
  }
}

const signIn = async (page, site) => {
  await page.goto(`${site}/register`);
  for (const [k, v] of Object.entries({ first: "Asha", last: "Rao", email: "asha@example.com", p1: "Secret#12", p2: "Secret#12" })) await page.fill(`[name=${k}]`, v);
  await page.click("form button");
  await page.waitForSelector("text=Log out");
};
const mug = "Add the Blue Mug to my cart";
const toMug = () => [reply("click", "link", "Products"), reply("click", "button", "Add to cart", { within: "Blue Mug" })];

(async () => {
  const bought = ({ report, wrote, questions }) => {
    assert.equal(report.title, "Done", report.text);
    assert.deepEqual([questions, wrote], [1, ["/cart/add/4"]]);
  };
  await scenario("popup-window", { request: mug, popup: "window", replies: toMug(), check: bought }); // these two need a screen: xvfb-run -a
  await scenario("popup-mini", { request: mug, popup: "mini", replies: toMug(), check: bought });
  const prices = () => [reply("click", "link", "Products"), reply("finish", "", "", { answer: "Blue Mug ₹199\nRed Mug ₹219" })];
  await scenario("daily", { request: "Which mugs do you sell?", popup: "window", replies: prices(), check: async ({ panel, ctx, worker, wrote, replies, own }) => {
    await panel.click("#watch");
    await panel.waitForSelector("#watching:not([hidden])");
    const due = (change) => worker.evaluate(async (c) => {
      const { watches } = await chrome.storage.local.get("watches");
      await chrome.storage.local.set({ watches: watches.map((w) => ({ ...w, next: 0, ...c })) });
    }, change);
    const saved = () => worker.evaluate(async () => (await chrome.storage.local.get("watches")).watches);
    assert.equal((await saved()).length, 1);
    assert.ok(await worker.evaluate(() => chrome.alarms.get("checks")), "the clock is set");
    await panel.close();
    const again = async (change) => {
      await due(change);
      replies.push(...prices());
      const coming = ctx.waitForEvent("page", { predicate: (p) => p.url().includes("check=1") });
      await worker.evaluate(() => void checks());
      return coming;
    };
    const before = ctx.pages().length;
    const quiet = await again({});
    if (!quiet.isClosed()) await quiet.waitForEvent("close", { timeout: 60000 });
    const [w] = await saved();
    assert.ok(w.next > Date.now() && !w.problem, "the same answer: checked, and nothing is said");
    assert.equal(ctx.pages().length, before, "its tab is closed again");
    const news = await again({ gist: "other", summary: "Blue Mug ₹249" });
    await news.waitForSelector("#news:not([hidden])", { timeout: 60000 });
    assert.match(await news.textContent("#news"), /Now: Blue Mug ₹199[\s\S]*Before: Blue Mug ₹249/);
    if (shots) await news.screenshot({ path: path.join(shots, "daily-news.png") });
    assert.deepEqual(wrote, []);
    assert.ok(!own.isClosed());
  } });
  await Promise.all([
    scenario("never", { request: mug, limits: { spend: "500", never: "shop.example\n127.0.0.1" }, replies: toMug(), check: async ({ report, wrote, questions, panel }) => {
      assert.match(report.text, /127\.0\.0\.1 is on your list of websites/);
      assert.deepEqual([wrote, questions], [[], 0]);
      await panel.click("#open-settings");
      assert.deepEqual([await panel.inputValue("#spend"), await panel.inputValue("#never")], ["500", "shop.example\n127.0.0.1"]);
      if (shots) await panel.locator("#limits").screenshot({ path: path.join(shots, "limits.png") });
    } }),
    scenario("signed-in", { request: mug, bugs: ["signup"], before: signIn, replies: toMug(), check: async ({ report, wrote, questions, own }) => {
      assert.equal(report.title, "Done", report.text);
      assert.equal(questions, 1);
      assert.deepEqual(wrote, ["/cart/add/4"]);
      assert.ok(await own.isVisible("text=Log out"), "the user is still signed in, in the same tab");
    } }),
    scenario("from-anywhere", { request: (site) => `Open ${site.slice(7)} and put the blue mug in my cart`, blank: true, routes: [(site) => ({ steps: [{ site: site.slice(7), do: "Add the Blue Mug to my cart" }] })], replies: toMug(), check: async ({ report, wrote, questions, own, panel }) => {
      assert.equal(report.title, "Done", report.text);
      assert.deepEqual([questions, wrote], [1, ["/cart/add/4"]]);
      assert.match(own.url(), /^http:\/\/127/, "it opened the website in the user's tab");
      assert.match(await panel.textContent("#steps"), /Opened 127\.0\.0\.1/);
    } }),
    scenario("goes-on", { request: "Which mugs do you sell?", then: ["add the second one to my cart"], routes: [{ steps: [{ site: "", do: "What mugs do you sell?" }] }, { steps: [{ site: "", do: "Add {2} to my cart" }] }], replies: [
      reply("click", "link", "Products"), reply("finish", "", "", { answer: "Blue Mug ₹199\nRed Mug ₹219" }), reply("click", "button", "Add to cart", { within: "Red Mug" }),
    ], check: async ({ report, wrote, prompts, panel }) => {
      assert.equal(report.title, "Done", report.text);
      assert.match(report.text, /Red Mug/);
      assert.equal(wrote.length, 1);
      assert.ok(prompts.some((p) => /2 ENTRIES.*\{1\} \{2\}/.test(p) && !p.includes("Red Mug")), "the model gets marks and no text of the page");
      assert.match(await panel.textContent("#talk"), /Which mugs/);
    } }),
    scenario("live-connection", { request: mug, bugs: ["live_buttons"], replies: [reply("click", "link", "Products"), ...[1, 2].map(() => reply("click", "button", "+", { within: "Blue Mug" }))], check: async ({ report, questions, own, panel }) => {
      assert.equal(report.title, "Done", report.text);
      assert.equal(questions, 1);
      await own.reload();
      assert.match(await own.textContent("nav"), /Cart \(1\)/, "sent once, over the live connection, after the yes");
      await panel.click("#receipts summary");
      assert.match(await panel.textContent("#receipts"), /Confirmed on the site[\s\S]*Blue Mug[\s\S]*Afterwards I look in the cart[\s\S]*Found:/);
      assert.match(await panel.textContent("#took"), /^Took \d+ s/);
      if (shots) await panel.screenshot({ path: path.join(shots, "receipt.png"), fullPage: true });
      const [file] = await Promise.all([panel.waitForEvent("download"), panel.click("#save-receipts")]);
      assert.match(file.suggestedFilename(), /^receipt .*\.html$/);
      assert.match(fs.readFileSync(await file.path(), "utf8"), /What was changed for you/);
      assert.match(await panel.textContent("#safety"), /went to NVIDIA/);
      await panel.click("#keep-routine");
      await panel.fill("#routine-text", "Add the [product] to my cart");
      await panel.click("#routine button");
      await panel.click("#again");
      await panel.click('#ideas button:has-text("[product]")');
      assert.equal(await panel.evaluate(() => getSelection().toString() || document.activeElement.value.slice(document.activeElement.selectionStart, document.activeElement.selectionEnd)), "[product]");
      await panel.click("#start");
      assert.match(await panel.textContent("#problem"), /Write what \[product\] is/);
    } }),
    scenario("get-button", { request: mug, bugs: ["get_buttons"], answer: "no", replies: [reply("click", "link", "Products"), ...[1, 2].map(() => reply("click", "button", "+", { within: "Blue Mug" }))], check: async ({ report, questions, own }) => {
      assert.equal(report.title, "Not done", report.text);
      assert.equal(questions, 1);
      await own.reload();
      assert.match(await own.textContent("nav"), /Cart \(0\)/);
    } }),
    scenario("pause", { request: mug, pauses: true, replies: toMug(), check: async ({ report, wrote, panel, questions }) => {
      assert.equal(report.title, "Done", report.text);
      assert.deepEqual([questions, wrote], [1, ["/cart/add/5", "/cart/add/4"]]);
      assert.match(await panel.textContent("#steps"), /Paused, the page is yours[\s\S]*Going on/);
    } }),
    scenario("talk", { request: "hi, what can you do?", routes: [{ say: "I can search, compare and order on websites." }], replies: [], check: ({ report, wrote, questions }) => assert.deepEqual([report.title, report.text, wrote, questions], ["Answer", "I can search, compare and order on websites.", [], 0]) }),
    scenario("no", { request: mug, replies: toMug(), answer: "no", check: ({ report, wrote, retry }) => {
      assert.equal(report.title, "Not done");
      assert.deepEqual(wrote, []);
      assert.ok(retry, "it offers to try again");
    } }),
    scenario("details", { request: "Register an account with my details", bugs: ["signup"], before: null, details: { "First name": "Asha", "Last name": "Raghunathan", Email: "asha@example.com" }, replies: [
      reply("click", "link", "Register"), ...["First name", "Last name", "Email"].map((n) => reply("type", "textbox", n, { value: `{{${n}}}` })), reply("click", "button", "Register"),
    ], check: async ({ report, prompts, kept, panel }) => {
      assert.equal(report.title, "Done", report.text);
      assert.ok(!prompts.join("").includes("Raghunathan") && !kept.includes("Raghunathan"), "the model sees only the names of the details, and they are stored encrypted");
      await panel.click("#again");
      assert.equal(await panel.textContent("#ideas button"), "Register an account with my details", "an earlier task can be done again");
    } }),
    scenario("list", { request: "Which mugs do you sell?", replies: [reply("click", "link", "Products"), reply("finish", "", "", { answer: "Blue Mug ₹199\nRed Mug ₹219" })], check: async ({ report, panel }) => {
      assert.equal(report.title, "Done", report.text);
      const [file] = await Promise.all([panel.waitForEvent("download"), panel.click("#save-list")]);
      assert.match(file.suggestedFilename(), /\.csv$/);
      assert.match(fs.readFileSync(await file.path(), "utf8"), /Blue Mug,.*199/);
    } }),
    scenario("account", { request: "Register an account with first name Asha, last name Rao, email asha@example.com and password Secret#12", bugs: ["signup"], replies: [
      reply("click", "link", "Register"), reply("type", "textbox", "First name", { value: "Asha" }), reply("type", "textbox", "Last name", { value: "Rao" }),
      reply("type", "textbox", "Email", { value: "asha@example.com" }), reply("click", "button", "Register"),
    ], check: ({ report, wrote, questions, prompts, kept }) => {
      assert.equal(report.title, "Done", report.text);
      assert.equal(questions, 1);
      assert.deepEqual(wrote, ["/register"]);
      assert.ok(kept.includes('"logins"') && !kept.includes("Secret#12"), "the login is stored encrypted");
      assert.ok(!prompts.join("").includes("Secret#12"), "the model never sees the password");
    } }),
  ]);
})();
