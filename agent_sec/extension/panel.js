/*
 * The panel. It shows what the agent does, carries the user's yes or no, and,
 * when installed as an extension, works in the user's own tab for the agent.
 * Everything that came from a page is written with textContent only.
 */
"use strict";
(() => {
  const api = globalThis.browser?.scripting ? globalThis.browser : globalThis.chrome;
  const app = globalThis.agentApp; // inside the Android app
  const inside = app || globalThis.agentInside; // the agent runs in this panel: in the app, or in the extension that needs no program
  const installed = Boolean(app || api?.scripting);
  const PORT = 8765;
  const HOST = "com.agentsec.host";
  const KEYS = "https://build.nvidia.com/settings/api-keys";
  const $ = (id) => document.getElementById(id);

  let ws = null;
  let code = "";
  let running = false;
  let ready = false;
  let question = null;
  let retry = 0;
  let askedHost = false;
  let unfinished = [];
  let workSite = "";
  let workTab = 0; // the tab of the user's that a run may use
  let follow = false; // does the next message go on from the last answer?
  let shown = null; // the tab the user looks at, kept up to date so that a permission can be asked for within the click
  let allowed = null; // what the user has let this extension work on
  const WELCOME = new URLSearchParams(location.search).has("welcome"); // the panel in a tab of its own, after the installation
  const POPUP = new URLSearchParams(location.search).has("popup"); // the panel in a small window of its own
  const CHECK = new URLSearchParams(location.search).has("check"); // opened by the clock, for the daily checks
  let beside = Number(new URLSearchParams(location.search).get("window")); // the browser window that the user was in last
  const EVERY = ["http://*/*", "https://*/*"];

  // ------------------------------------------------------------- connection

  async function savedCode() {
    const fromLink = new URLSearchParams(location.hash.slice(1)).get("code");
    if (fromLink) {
      history.replaceState(null, "", location.pathname + location.search);
      sessionStorage.setItem("code", fromLink);
      return fromLink;
    }
    return installed ? (await api.storage.local.get("code")).code || "" : sessionStorage.getItem("code") || "";
  }

  const send = (m) => inside ? inside.send(m) : ws && ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify(m));

  function status(text, on) {
    $("status").textContent = text;
    $("status").dataset.state = on ? "on" : "off";
  }

  function problem(text) {
    // The page behind an open dialog cannot be seen, so the dialog has its own line.
    for (const [id, shown] of [["problem", text], ["settings-problem", $("settings").open ? text : ""]]) {
      $(id).textContent = shown || "";
      $(id).hidden = !shown;
    }
  }

  /** Has the native host start the agent and hand over the code. Once per panel, so an agent you stopped stays stopped. */
  async function pairByHost() {
    if (askedHost || !installed || !api.runtime.sendNativeMessage) return false;
    askedHost = true;
    status("Starting the agent", false);
    try {
      const answer = await api.runtime.sendNativeMessage(HOST, { type: "pair" });
      if (!answer?.code) return false;
      code = answer.code;
      await api.storage.local.set({ code });
      return true;
    } catch {
      return false; // not installed: the code can still be typed in
    }
  }

  function refresh() {
    $("start").disabled = !ready || running;
    $("recheck").disabled = running;
  }

  async function connect() {
    if (inside) {
      status("Starting the agent", false);
      return inside.connect(receive, (why) => {
        ready = false;
        refresh();
        status("The agent could not start", false);
        problem(app ? `Close the app and open it again. If that does not help, update "Android System WebView" in the Play Store. (${why})` : `Close this panel and open it again. If that does not help, update your browser. (${why})`);
      });
    }
    clearTimeout(retry);
    if (ws) {
      ws.onclose = null;
      ws.close();
    }
    if (!code && !(await pairByHost())) {
      status("Not paired", false);
      problem("Open Settings and enter the pairing code to connect.");
      return;
    }
    const host = installed ? `127.0.0.1:${PORT}` : location.host;
    ws = new WebSocket(`ws://${host}/ws`);
    ws.onopen = () => send({ type: "auth", code });
    ws.onmessage = (e) => receive(JSON.parse(e.data));
    ws.onclose = async (e) => {
      ready = false;
      refresh();
      closeQuestion();
      await guard.release();
      if (running) finish({ status: "not_done", summary: "The connection to the agent was lost. Check the site before trying again." });
      if (await pairByHost()) return connect();
      if (e.code === 4401) {
        status("Wrong pairing code", false);
        problem("That pairing code was not accepted. Copy it again from the terminal.");
        return;
      }
      status("Agent is not running", false);
      problem("Start it with python -m agentsec serve. This panel connects on its own.");
      retry = setTimeout(connect, 3000);
    };
  }

  function receive(m) {
    switch (m.type) {
      case "ready":
        ready = !m.problem;
        $("setup").hidden = !inside || ready;
        $("task").hidden = !$("setup").hidden || running || !$("run").hidden;
        if (WELCOME && ready) $("welcome").hidden = false;
        status(m.problem ? (inside ? "One step left" : "Connected, no model") : `Connected, ${m.model}`, !m.problem);
        problem(inside ? "" : m.problem);
        if (!inside) {
          $("promptshield").value = m.settings.promptshield;
          $("report-to").value = m.settings.report_to;
          shield(m.shield);
        }
        browsers(m.browsers);
        logins(m.logins);
        details(m.details);
        refresh();
        if (CHECK && !checking) runChecks();
        break;
      case "key_refused":
        inside.setKey("");
        problem("NVIDIA did not accept this key. Copy it again, all of it, or make a new one.");
        break;
      case "opened": workSite = m.host; addStep(`Opened ${m.host}`, "", "look"); break;
      case "details": details(m.details); break;
      case "saved_file": $("saved-file").textContent = m.text; break;
      case "logins": logins(m.logins); break;
      case "shield": shield(m); break;
      case "unfinished": cutOff(m.items); break;
      case "problem":
        problem(m.text);
        if (running && !$("steps").children.length) finish(null);
        break;
      case "started":
        if (m.request) $("asked").textContent = $("request").value = m.request; // without any password
        if (m.request) remember(m.request);
        $("meaning").textContent = m.meaning ? `I understood: ${m.meaning}` : "";
        $("meaning").hidden = !m.meaning;
        addStep("Read the page", "", "look"); doing(THINKS); break;
      case "note": if (/failed/.test(m.text)) addStep("That browser did not start", m.text, "blocked"); break;
      case "step": step(m.entry); doing(THINKS); break;
      case "confirm": ask(m); break;
      case "confirm_closed": if (question?.id === m.id) closeQuestion(); break;
      case "report": finish(m.report, m.portal, m.list, m.safety, m.named, m.receipts, m.timing, m.read_on, m.shown); break;
      case "paused": paused(m.why); break;
      case "resumed": rested(); break;
      case "driver_call": driverCall(m); break;
    }
  }

  // ------------------------------------------------------------------- form

  function browsers(list) {
    const select = $("browser");
    const before = select.value;
    select.replaceChildren();
    const add = (value, text) => select.add(new Option(text, value));
    if (installed) add("tab", app ? "The page above" : "This tab");
    for (const b of list) add(b.key, b.protocol === "http-readonly" ? b.label : `${b.label}, separate window`);
    if ([...select.options].some((o) => o.value === before)) select.value = before;
    $("where-to-work").hidden = Boolean(inside);
    describeChoice();
  }

  function describeChoice() {
    const v = $("browser").value;
    $("address").hidden = v === "tab";
    $("where").textContent =
      app ? "Name a website in your request and I open it. Or open it above first, and sign in there if it needs it."
      : v === "tab" ? "Name a website in your request and I open it. Otherwise I use the tab you are looking at, with your own sign-in."
      : v === "http" ? "Can look things up and download files. It cannot change, submit or pay for anything."
      : "Opens a fresh browser that knows nothing about you and is deleted afterwards. Save your login in Settings first.";
  }

  /** A line of a list in Settings, with a button that removes it. */
  function kept(text, label, forgetIt) {
    const li = document.createElement("li");
    const forget = document.createElement("button");
    forget.type = "button";
    forget.className = "quiet";
    forget.textContent = "Forget";
    forget.setAttribute("aria-label", `Forget ${label}`);
    forget.addEventListener("click", forgetIt);
    li.append(text, forget);
    return li;
  }

  function details(saved = {}) {
    $("details").replaceChildren(...Object.entries(saved).map(([name, value]) => kept(`${name}: ${value}`, name, () => send({ type: "save_detail", name, value: "" }))));
  }

  // The last requests, those for this site first. Logins were taken out of them before.
  const examples = [...$("ideas").children];
  const earlier = () => JSON.parse(localStorage.getItem("earlier") || "[]");
  function remember(request) {
    if (request.includes("[kept private]")) return;
    localStorage.setItem("earlier", JSON.stringify([{ request, site: workSite }, ...earlier().filter((e) => e.request !== request || e.site !== workSite)].slice(0, 30)));
  }
  // Tasks to use again, with blanks for what changes. Only text: nothing about an approval is kept.
  const routines = () => JSON.parse(localStorage.getItem("routines") || "[]");
  $("keep-routine").addEventListener("click", () => {
    $("routine-text").value = $("asked").textContent;
    $("keep-routine").hidden = true;
    $("routine").hidden = false;
    $("routine-text").focus();
  });
  $("routine").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("routine-text").value.trim();
    if (text) localStorage.setItem("routines", JSON.stringify([text, ...routines().filter((r) => r !== text)].slice(0, 20)));
    $("routine").hidden = true;
    $("saved-file").textContent = "Saved. You find it under the text box of a new task.";
  });
  function showRoutines() {
    $("kept-routines").hidden = !routines().length;
    $("routines").replaceChildren(...routines().map((text) => kept(text, text, () => {
      localStorage.setItem("routines", JSON.stringify(routines().filter((r) => r !== text)));
      showRoutines();
      suggest();
    })));
  }
  async function suggest() {
    const tab = installed ? await currentTab().catch(() => null) : null;
    const here = URL.canParse(tab?.url || "") ? new URL(tab.url).host : "";
    const past = [...new Set([...earlier().filter((e) => e.site === here), ...earlier().filter((e) => e.site !== here)].map((e) => e.request))].slice(0, 4);
    $("ideas").replaceChildren(...[...routines().slice(0, 6), ...past.filter((t) => !routines().includes(t))].map((text) => Object.assign(document.createElement("button"), { type: "button", textContent: text, className: "past" })), ...examples.slice(0, Math.max(2, 4 - past.length)));
  }

  function logins(list) {
    $("logins").replaceChildren(...list.map((origin) => kept(origin, `the login for ${origin}`, () => send({ type: "forget_login", url: origin }))));
    if (list.length && !$("url").value) $("url").value = list[0];
  }

  async function currentTab() {
    if (app) return app.native("current");
    const asked = Number(new URLSearchParams(location.search).get("tab"));
    if (asked) return api.tabs.get(asked);
    if (WELCOME) return (workTab && (await api.tabs.get(workTab).catch(() => null))) || null; // never this panel's own tab
    if (POPUP) {
      const all = (await api.windows.getAll({ populate: true })).filter((w) => w.type === "normal");
      return (all.find((w) => w.id === beside) || all[0])?.tabs.find((t) => t.active); // null when every website is closed
    }
    const [tab] = await api.tabs.query({ active: true, lastFocusedWindow: true });
    return tab;
  }

  function shield({ state, text }) {
    $("shield").dataset.state = state;
    $("shield").textContent = { off: "Off", starting: "Starting, this can take a minute", on: "On", failed: `Not working: ${text}` }[state];
  }

  function cutOff(items) {
    unfinished = items;
    const first = items[0];
    $("unfinished").hidden = !first || running;
    if (!first) return;
    $("unfinished-what").textContent = first.request
      ? `"${first.request}" was sent, but the agent stopped before it saw the result.`
      : "The agent stopped before it saw the result of an earlier action. Please look at the site.";
    $("unfinished-hint").textContent = first.request ? `I can read the records at ${new URL(first.url).host}. This sends nothing.` : "";
    $("recheck").hidden = !first.request;
  }
  $("dismiss").addEventListener("click", () => send({ type: "dismiss", run_id: unfinished[0].run_id }));
  $("recheck").addEventListener("click", () => begin({ request: unfinished[0].request, url: unfinished[0].url, recheck: unfinished[0].run_id }));
  $("ideas").addEventListener("click", (e) => {
    if (e.target.tagName !== "BUTTON") return;
    $("request").value = e.target.textContent;
    $("request").focus();
    const blank = /\[[^\][]+\]/.exec($("request").value);
    if (blank) $("request").setSelectionRange(blank.index, blank.index + blank[0].length); // typing replaces it
  });
  $("task").addEventListener("submit", (e) => {
    e.preventDefault();
    begin({ request: $("request").value.trim(), url: $("url").value.trim(), follow: false });
  });
  $("reply").addEventListener("submit", (e) => {
    e.preventDefault();
    begin({ request: $("reply-text").value.trim(), url: $("url").value.trim(), follow: true });
  });
  for (const id of ["request", "reply-text"]) $(id).addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing || app) return; // on a phone Enter makes a new line
    e.preventDefault();
    if (!$("start").disabled) $(id).form.requestSubmit();
  });

  /** The addresses that a permission for this page covers. Shops keep the cart or the checkout at cart.shop.com, so those below the site's name too. */
  function originsOf(url) {
    const { protocol, hostname } = new URL(url);
    const name = bare(url);
    return /[a-z]/i.test(name) && name.includes(".") ? [`${protocol}//${hostname}/*`, `${protocol}//*.${name}/*`] : [`${protocol}//${hostname}/*`];
  }
  let front = true; // is the small window the one the user is in?
  const inFront = () => (POPUP ? front : document.hasFocus());
  const web = (url) => /^https?:/.test(url || "");
  const covers = (url) => allowed?.some((o) => {
    const [, scheme, host] = /^(\*|https?):\/\/([^/]+)/.exec(o) || (o === "<all_urls>" ? [0, "*", "*"] : []);
    const u = new URL(url);
    return host && (scheme === "*" || u.protocol === `${scheme}:`) && (host === "*" || u.hostname === host.replace(/:\d+$/, "") || (host.startsWith("*.") && `.${u.hostname}`.endsWith(host.slice(1))));
  });

  /** Browsers show the question only straight after a click, so nothing may be waited for before it. */
  async function permit() {
    if (!installed || app || (web(shown?.url) ? covers(shown.url) : EVERY.every((o) => allowed?.includes(o)) || allowed?.includes("<all_urls>"))) return true;
    const once = localStorage.getItem("one-by-one") && web(shown?.url);
    if (await api.permissions.request({ origins: once ? originsOf(shown.url) : EVERY })) return true;
    if (!once) localStorage.setItem("one-by-one", "yes");
    if (!web(shown?.url)) return true; // the site that gets opened can still be allowed on its own
    problem(once ? "The agent needs your permission to work on this site." : "I cannot work without your permission. Press Start again to allow only this website.");
    return false;
  }

  async function watchTabs() {
    const look = async () => (shown = await currentTab().catch(() => null));
    const learn = async () => (allowed = (await api.permissions.getAll()).origins || []);
    api.tabs.onActivated.addListener(look);
    api.tabs.onUpdated.addListener((id, change) => change.url && look());
    if (POPUP) {
      const { id } = await api.windows.getCurrent();
      api.windows.onFocusChanged.addListener(async (now) => {
        front = now === id;
        if (!front && now > 0 && (await api.windows.get(now).catch(() => null))?.type === "normal") beside = now;
        look();
      });
    } else api.windows?.onFocusChanged.addListener(look);
    api.permissions.onAdded?.addListener(learn);
    api.permissions.onRemoved?.addListener(learn);
    await Promise.all([look(), learn()]);
  }

  async function begin(what, given = null) {
    problem("");
    asked = false;
    const start = { type: "start", browser: $("browser").value, live: $("live").checked, region: Intl.DateTimeFormat().resolvedOptions().timeZone, waits: !given, ...what, ...limits() }; // the region decides between amazon.in and amazon.com
    localStorage.setItem("live", $("live").checked ? "yes" : "no");
    if (!start.request) return problem("Say what you want done first.");
    const blank = /\[[^\][]+\]/.exec(start.request);
    if (blank && !given && routines().some((r) => r.includes(blank[0]))) { // a routine that still has its blanks
      const box = $(start.follow ? "reply-text" : "request");
      box.focus();
      box.setSelectionRange(blank.index, blank.index + blank[0].length);
      return problem(`Write what ${blank[0]} is this time.`);
    }
    if (start.browser === "tab") {
      if (!given && !(await permit())) return;
      let tab = given || (await currentTab().catch(() => null));
      if (!tab) tab = await api.tabs.create({ url: "about:blank", active: true });
      workTab = tab.id;
      if (start.recheck && !web(tab.url)) return problem("Open the website first.");
      Object.assign(start, { tab: tab.id, url: web(tab.url) ? tab.url : "", agent: agentName(), firewall: Boolean(app || api.declarativeNetRequest?.updateSessionRules) });
    }
    if (start.follow) talked($("asked").textContent, $("report").querySelector("p").textContent);
    else $("talk").replaceChildren();
    running = true;
    workSite = URL.canParse(start.url) ? new URL(start.url).host : "";
    refresh();
    $("task").hidden = true;
    $("run").hidden = false;
    $("unfinished").hidden = true;
    $("asked").textContent = start.request;
    $("steps").replaceChildren();
    $("log").hidden = false;
    $("log").querySelector("summary").textContent = "Steps";
    $("meaning").hidden = true;
    $("report").hidden = $("reply").hidden = true;
    $("reply-text").value = "";
    $("working").hidden = false;
    $("log").open = true;
    doing("Working out what you want");
    tell("working", start.request.includes("password") ? "Working out what you want" : start.request);
    app?.native("show", { size: "small" }); // the website is what counts while the agent works on it
    mark("");
    if (!start.recheck) last = start;
    if (POPUP && $("on-top").checked && !given) mini.open(); // before anything is waited for, the browser asks for a click
    $("stop").hidden = false;
    $("pause").hidden = Boolean(given);
    $("pause").disabled = false;
    send(start);
  }

  /** Moves the last request and its answer up, as one exchange of the conversation. */
  function talked(asked, answer) {
    const item = document.createElement("li");
    item.append(Object.assign(document.createElement("b"), { textContent: asked }), Object.assign(document.createElement("p"), { textContent: answer }));
    $("talk").append(item);
  }

  function agentName() {
    const m = /(Edg|Firefox|Chrome|Version)\/([\d.]+)/.exec(navigator.userAgent.replace(/Chrome\/[\d.]+(?=.*Edg\/)/, ""));
    return m ? `${{ Edg: "edge", Version: "safari" }[m[1]] || m[1].toLowerCase()}/${m[2]}` : "browser";
  }

  // ------------------------------------------------------------------- feed

  const THINKS = "Choosing the next step";
  /** Tells the Android code how a task stands, for the little window and the notifications. */
  const tell = (state, text) => app?.native("task", { state, text: text.slice(0, 300) }).catch(() => {});
  let last = null; // what was asked for, to try it again
  let since = 0;
  let now = "";

  /** Says what is going on and for how long, so that a slow moment does not look like a standstill. */
  function doing(text) {
    now = text;
    since = Date.now();
    tick();
  }
  function tick() {
    mini.draw();
    if (!running) return;
    const s = Math.round((Date.now() - since) / 1000);
    $("working").textContent = resting ? "Paused" : question ? "Waiting for your answer below" : `${now}${s > 2 ? `, ${s} s` : ""}${s > 25 ? ". The AI service is slow right now, I am still waiting for it" : ""}`;
    if (question) {
      const left = Math.max(0, Math.round((question.until - Date.now()) / 1000));
      $("confirm-time").textContent = left < 120 ? `${left} seconds left to answer.` : `${Math.ceil(left / 60)} minutes left to answer.`;
    }
  }
  setInterval(tick, 1000);

  function addStep(text, detail, kind) {
    const li = document.createElement("li");
    li.dataset.kind = kind;
    li.append(text);
    if (detail) {
      const small = document.createElement("small");
      small.textContent = detail;
      li.append(small);
    }
    $("steps").append(li);
    if (running) tell("working", text);
    li.scrollIntoView({ block: "nearest" });
  }

  const plain = (text) => (text || "").replaceAll("[REDACTED_PII]", "(hidden)"); // the log holds no emails or phone numbers

  function step(e) {
    if (e.step === "attach" || e.step === "report") return;
    if (e.step === "sign-in") return addStep(e.result !== "signed_in" ? "Sign-in was not accepted" : e.reasons.length ? "The site had signed you out, so I signed in again" : "Signed in", "", e.result === "signed_in" ? "look" : "blocked");
    if (e.step === "records") {
      if (e.result === "changed") addStep(`Your ${e.verified} changed without your approval`, "", "blocked");
      if (e.result === "APPLIED") addStep("Confirmed on the site", e.verified, "act");
      return;
    }
    if (e.step === "loading") return addStep(e.description, e.result === "allowed" ? "Allowed until this task ends." : "You said no.", e.result === "allowed" ? "act" : "blocked");
    if (e.step === "pause") return addStep(e.result === "paused" ? "Paused, the page is yours" : "Going on, and looking at the page again", e.reasons.join(" "), "look");
    if (e.step === "recheck") return addStep("Checked the site", e.verified, e.result === "APPLIED" ? "act" : "blocked");
    if (e.result === "page_reopened") return addStep("The page did not respond, so I opened the site again", "", "look");
    if (e.result === "page_changed") return addStep("The page changed before I could ask you, so I am looking again", "", "look");
    if (e.result === "finish_refused") return addStep("Kept going, because your request is not finished yet", "", "look");
    const name = e.target_semantic?.name ? `"${e.target_semantic.name}"` : "";
    const flagged = e.injection_flags?.some((f) => !f.startsWith("judge_")) ? "Planted instructions on this page were removed."
      : e.injection_flags?.includes("judge_unavailable") ? "PromptShield did not answer for this page. The other checks still ran." : "";
    if (e.action_type === "IRREVERSIBLE" && e.policy_decision !== "deny") {
      const outcome = {
        APPLIED: "Approved, and confirmed on the site.", NOT_APPLIED: "Approved and sent, but the site shows no change.",
        WRONG: `Approved, but the site did something else: ${e.verified}.`,
        INDETERMINATE: "Approved and sent, but the outcome could not be confirmed.",
        not_sent: e.confirmation_status === "denied" ? e.reasons[0] || "You said no, so it was not sent." : "Not sent, because the page changed after you approved.",
      }[e.result];
      return addStep(plain(e.description) || name, outcome, e.result === "APPLIED" ? "act" : "blocked");
    }
    if (e.policy_decision === "deny" || e.result === "blocked_write") {
      const why = e.result === "blocked_write" ? "The page tried to change something without your approval." : e.reasons.join("; ");
      return addStep(`Blocked: ${e.action} ${name}`, why, "blocked");
    }
    if (e.result === "failed") return addStep(`Could not ${e.action} ${name}`, e.reasons.join("; "), "blocked");
    if (e.result === "no_step") return;
    const said = /^\{\{.+\}\}$/.test(e.value) ? `your ${e.value.slice(2, -2).toLowerCase()}` : `"${plain(e.value)}"`;
    const words = { click: `Opened ${name}`, type: `Typed ${said} in ${name}`, select: `Chose "${e.value}" in ${name}`, enter: `Pressed Enter in ${name}`, observe: "Looked at the page" };
    addStep(words[e.action] || "Checked the answer against the site", flagged, "look");
  }

  // The page belongs to the user while the agent waits: for a code, a check that a person is there, or anything else.
  let resting = false;
  function paused(why) {
    resting = true;
    $("paused-why").textContent = why || "Do what you like on the page. I look at it again when you press Go on.";
    $("paused").hidden = false;
    $("pause").hidden = true;
    app?.native("show", { size: "half" });
    if (!inFront()) mark("?");
    if (why) calls(true);
    tell(why ? "asks" : "working", why || "Paused");
    tick();
    $("go-on").focus();
  }
  function rested() {
    resting = false;
    $("paused").hidden = true;
    $("pause").hidden = !running;
    $("pause").disabled = false;
    mark("");
    if (running) doing(THINKS);
  }
  $("pause").addEventListener("click", () => {
    $("pause").disabled = true;
    doing("Pausing after this step");
    send({ type: "pause" });
  });
  $("go-on").addEventListener("click", () => send({ type: "resume" }));

  const NAMES = { thinking: "choosing steps", screening: "reading pages for tricks", checking: "checking results", you: "waiting for you", pages: "the website" };
  function took(timing) {
    if (!timing?.total) return "";
    const s = (n) => (n < 90 ? `${Math.round(n)} s` : `${Math.round(n / 60)} min`);
    const parts = Object.entries(NAMES).filter(([k]) => timing[k] >= 1).sort((a, b) => timing[b[0]] - timing[a[0]]).map(([k, text]) => `${text} ${s(timing[k])}`);
    return `Took ${s(timing.total)}${parts.length ? `: ${parts.join(", ")}` : ""}.`;
  }

  /** What was approved, what should have come of it, and what a second look at the site found. */
  function receipt(r) {
    const li = document.createElement("li");
    li.dataset.kind = r.good ? "act" : "blocked";
    li.append(Object.assign(document.createElement("b"), { textContent: plain(r.outcome) }), Object.assign(document.createElement("p"), { textContent: plain(r.change) }));
    for (const text of [r.expected, r.found && `Found: ${r.found}`, r.why.join("; ")]) if (text) li.append(Object.assign(document.createElement("small"), { textContent: plain(text) }));
    return li;
  }

  function finish(report, portal, list, safety = [], named = [], receipts = [], timing = null, readOn = [], shown = "") {
    running = false;
    rested();
    app?.native("show", { size: "half" });
    refresh();
    closeQuestion();
    $("working").hidden = true;
    $("stop").hidden = true;
    $("log").open = false; // the answer is what counts now
    $("log").querySelector("summary").textContent = `Steps (${$("steps").children.length})`;
    $("log").hidden = !$("steps").children.length;
    ended?.(report, named);
    offer(report, named);
    $("retry").hidden = report?.status !== "not_done" || !last;
    tell("ended", report?.summary || "Stopped");
    if (!report) {
      $("run").hidden = true;
      $("task").hidden = false;
      cutOff(unfinished);
      return;
    }
    $("report").dataset.status = report.status;
    $("report").querySelector("h2").textContent = { done: "Done", answer: "Answer" }[report.status] || "Not done";
    $("report").querySelector("p").textContent = shown || report.summary; // with the email addresses that the model never saw
    $("portal-report").textContent = portal || "";
    $("save-list").hidden = !list?.length;
    $("saved-file").textContent = "";
    $("read-on").hidden = !readOn.length;
    $("read-on").querySelector("ul").replaceChildren(...readOn.map(([url, title, line]) => {
      const li = document.createElement("li");
      const page = !app && /^https?:/.test(url) ? Object.assign(document.createElement("a"), { href: url, target: "_blank", rel: "noreferrer" }) : document.createElement("span");
      page.textContent = title || url;
      li.append(`“${line}” `, page);
      return li;
    }));
    $("receipts").hidden = !receipts.length;
    $("receipts").querySelector("ol").replaceChildren(...receipts.map(receipt));
    $("took").textContent = took(timing);
    $("routine").hidden = true;
    $("keep-routine").hidden = report.status !== "done" || Boolean(last?.follow) || /kept private/.test($("asked").textContent);
    $("safety").hidden = !safety.length;
    $("safety").querySelector("ul").replaceChildren(...lines(safety));
    $("report").hidden = $("reply").hidden = false;
    $("reply-text").placeholder = report.status === "not_done" ? "Answer, correct it, or say what to do instead" : "What next? For example: add the second one to my cart";
    calls(false);
    mini.draw();
    if (!inFront()) mark("✓");
    if (!app) $("reply-text").focus(); // on a phone the keyboard would cover the answer
  }

  $("retry").addEventListener("click", () => begin({ request: last.request, url: $("url").value.trim(), follow: last.follow }));
  $("save-list").addEventListener("click", () => send({ type: "save_list" }));
  $("save-receipts").addEventListener("click", () => send({ type: "save_receipts" }));
  $("save-log").addEventListener("click", () => send({ type: "save_log" }));
  $("again").addEventListener("click", () => {
    $("request").value = "";
    suggest();
    $("run").hidden = true;
    $("task").hidden = false;
    cutOff(unfinished);
    $("request").focus();
  });
  $("stop").addEventListener("click", () => send({ type: "stop" }));

  // ---------------------------------------------------- limits, daily checks

  const DAY = 24 * 60 * 60 * 1000;
  let asked = false; // did this run need an answer of the user's?
  let checking = false; // is this the window that the clock opened?
  let ended = null;

  /** Sent with every run and applied by fixed rules there. */
  function limits() {
    const { spend = null, never = [] } = JSON.parse(localStorage.getItem("limits") || "{}");
    return { spend, never };
  }
  function showLimits() {
    const { spend, never } = limits();
    $("spend").value = spend ?? "";
    $("never").value = never.join("\n");
  }
  $("limits").addEventListener("submit", () => {
    const spend = $("spend").value.trim();
    localStorage.setItem("limits", JSON.stringify({ spend: spend === "" ? null : Number(spend), never: $("never").value.split(/[\s,;]+/).filter(Boolean) }));
  });

  const watches = async () => (await api.storage.local.get("watches")).watches || [];
  /** The model words the same answer differently each time, so the things it names and its figures are compared. */
  const gist = (summary, named) => JSON.stringify([[...named].sort(), (summary.match(/\d+(?:[.,]\d+)*/g) || []).sort()]);

  /** A question that was answered by looking alone can be asked again without the user. */
  let toWatch = null;
  async function offer(report, named) {
    const looked = ["done", "answer"].includes(report?.status) && !asked && !last?.follow && !/kept private|\{\{/.test($("asked").textContent);
    toWatch = null;
    $("watch").hidden = $("watching").hidden = true;
    if (!looked || !installed || app || checking || last?.browser !== "tab" || !api.alarms) return;
    const tab = await api.tabs.get(workTab).catch(() => null);
    const url = web(last.url) ? last.url : tab?.url;
    if (!web(url) || $("steps").querySelector('[data-kind="act"]') || !named.length) return;
    toWatch = { id: crypto.randomUUID(), request: $("asked").textContent, url, summary: report.summary, gist: gist(report.summary, named), checked: Date.now(), next: Date.now() + DAY };
    $("watch").hidden = false;
  }
  $("watch").addEventListener("click", async () => {
    if (!toWatch) return;
    await api.storage.local.set({ watches: [...(await watches()).filter((w) => w.request !== toWatch.request || w.url !== toWatch.url), toWatch].slice(-20) });
    $("watch").hidden = true;
    $("watching").textContent = "I look again once a day while this browser is open, and tell you when the answer is different. You can end it in Settings.";
    $("watching").hidden = false;
  });
  async function showWatches() {
    $("checks").hidden = !installed || Boolean(app) || !api.alarms;
    if ($("checks").hidden) return;
    $("watches").replaceChildren(...(await watches()).map((w) => kept(`${w.request} (${new URL(w.url).host}${w.problem ? ", the last check did not work" : ""})`, w.request, async () => {
      await api.storage.local.set({ watches: (await watches()).filter((x) => x.id !== w.id) });
      showWatches();
    })));
  }

  async function check(w) {
    if (!covers(w.url)) return null;
    const tab = await api.tabs.create({ url: w.url, active: false, windowId: beside || undefined });
    try {
      await landed(async () => {
        const now = await api.tabs.get(tab.id);
        return { url: now.url, loading: now.status !== "complete" || !web(now.url) };
      });
      const over = new Promise((ok) => (ended = (report, named) => ok({ report, named })));
      await begin({ request: w.request, url: w.url, look_only: true, browser: "tab" }, await api.tabs.get(tab.id));
      const { report, named } = await over;
      return report && report.status !== "not_done" && named.length ? { summary: report.summary, gist: gist(report.summary, named) } : null;
    } catch {
      return null;
    } finally {
      ended = null;
      await api.tabs.remove(tab.id).catch(() => {});
    }
  }

  async function runChecks() {
    checking = true;
    const news = [];
    for (const w of (await watches()).filter((w) => w.next <= Date.now())) {
      const now = await check(w);
      if (now && now.gist !== w.gist) news.push([w, now.summary]);
      const fresh = { ...w, ...(now || {}), problem: !now, checked: Date.now(), next: Date.now() + DAY };
      await api.storage.local.set({ watches: (await watches()).map((x) => (x.id === w.id ? fresh : x)) }); // the user may have ended it meanwhile
    }
    checking = false;
    if (!news.length) return window.close();
    $("run").hidden = true;
    $("task").hidden = false;
    $("news").querySelector("ul").replaceChildren(...news.map(([w, summary]) => {
      const li = lines([w.request])[0];
      li.append(...[`Now: ${summary}`, `Before: ${w.summary}`].map((textContent) => Object.assign(document.createElement("p"), { textContent })));
      return li;
    }));
    $("news").hidden = false;
    mark("!");
    const { id } = await api.windows.getCurrent();
    api.windows.update(id, { drawAttention: true }).catch(() => {});
  }

  // ----------------------------------------------------------- confirmation

  const lines = (texts) => texts.map((t) => Object.assign(document.createElement("li"), { textContent: t }));
  const approved = new Set(); // hashes the user approved here, each good for one write

  function ask(m) {
    asked = true;
    if (checking) return send({ type: "confirm_answer", id: m.id, approved: false }); // nobody is there to say yes
    question = { ...m, until: Date.now() + m.seconds * 1000 };
    mark("?");
    tick();
    $("confirm-what").textContent = m.action_description;
    $("confirm-warnings").replaceChildren(...lines(m.warnings));
    $("confirm-checks").replaceChildren(...lines(m.checks || []));
    $("confirm-expects").textContent = m.expects || "";
    $("confirm-expects").hidden = !m.expects;
    $("confirm-checked").hidden = !m.checks?.length;
    $("confirm-checked").open = true;
    $("confirm").hidden = false;
    $("yes").disabled = true; // so that a click meant for something else cannot approve
    setTimeout(() => {
      $("yes").disabled = false;
      mini.draw();
    }, 700);
    if (POPUP && !inFront()) $("confirm-title").focus(); // a key meant for another window must not answer
    else $("no").focus();
    calls(true);
    tell("asks", m.action_description);
    app?.native("show", { size: "half" }); // the question must be in sight, also when the panel was made small
  }

  /** A sign on the extension's icon, for when the panel is not in sight. */
  function mark(text) {
    if (installed && !app) api.action?.setBadgeText({ text });
    else if (app && text) navigator.vibrate?.(200);
  }

  /** Brings the small window to the front for a question, and lets it blink for a result. */
  async function calls(question) {
    if (!POPUP || inFront() || mini.shown) return;
    const { id } = await api.windows.getCurrent();
    await api.windows.update(id, question ? { focused: true, state: "normal" } : { drawAttention: true }).catch(() => {});
  }

  /** A little window that stays above every other one while the agent works. It belongs to the extension, so no website can reach it. */
  const mini = {
    shown: null,
    async open() {
      if (this.shown || !globalThis.documentPictureInPicture) return;
      const w = await documentPictureInPicture.requestWindow({ width: 340, height: 230 }).catch(() => null);
      if (!w) return;
      this.shown = w;
      w.addEventListener("pagehide", () => (this.shown = null));
      w.document.title = "Safe Web Agent";
      const make = (tag, more = {}) => Object.assign(w.document.createElement(tag), more);
      w.document.head.append(make("style", { textContent: [...document.styleSheets[0].cssRules].map((r) => r.cssText).join("\n") }));
      w.document.body.className = "mini";
      const answers = make("div", { className: "answers" });
      this.what = make("p", { id: "what" });
      this.more = make("p", { className: "hint" });
      this.no = make("button", { textContent: "Don't do it" });
      this.yes = make("button", { textContent: "Approve once", className: "primary" });
      this.stop = make("button", { textContent: "Stop" });
      this.no.addEventListener("click", (e) => reply(false, e));
      this.yes.addEventListener("click", (e) => reply(true, e));
      this.stop.addEventListener("click", () => $("stop").click());
      answers.append(this.no, this.yes);
      this.answers = answers;
      w.document.body.append(this.what, this.more, answers, this.stop);
      this.draw();
    },
    draw() {
      if (!this.shown) return;
      const over = !$("report").hidden;
      this.answers.hidden = !question;
      this.stop.hidden = Boolean(question) || !running;
      this.shown.document.body.dataset.asks = question ? "yes" : "";
      this.yes.disabled = $("yes").disabled;
      this.what.textContent = question ? question.action_description : running ? $("steps").lastElementChild?.firstChild.textContent || "" : over ? $("report").querySelector("p").textContent : "";
      this.more.textContent = question ? [...question.warnings, $("confirm-time").textContent].join(" ") : running ? $("working").textContent : over ? $("report").querySelector("h2").textContent : "";
    },
  };

  function closeQuestion() {
    question = null;
    mark("");
    $("confirm").hidden = true;
  }

  function reply(yes, event) {
    if (!question || !event.isTrusted) return;
    if (yes) approved.add(question.action_hash);
    tell("working", yes ? "You approved it" : "You said no");
    app?.native("show", { size: "small" });
    send({ type: "confirm_answer", id: question.id, approved: yes });
    closeQuestion();
  }
  $("yes").addEventListener("click", (e) => reply(true, e));
  $("no").addEventListener("click", (e) => reply(false, e));

  // ------------------------------------------------ working in the user's tab

  const WRITES = ["post", "put", "patch", "delete"];
  const KINDS = ["main_frame", "sub_frame", "xmlhttprequest", "ping", "script", "image", "stylesheet", "font", "media", "object", "other"];

  // Addresses that change something when they are merely opened. The same text as in drivers/base.py, where it is explained.
  const VERBS = "add|remove|delete|destroy|buy|purchase|cancel|unsubscribe|subscribe|vote|logout|signout";
  const actsPath = (verbs) => `^[^?#]*/(?:${verbs})(?:[-_A-Z][^/?.#]*)?(?:\\?.|/[^/?#]*[0-9])`;
  const ALIVE = "^[^?#]*/(?:ping|heart-?beat|keep-?alive|presence)(?:/[a-z]+){0,2}(?:/[0-9a-f-]+)*/?(?:[?].*)?$";
  const ACTS_QUERY = "[?&](?:(?:action|do|op|cmd)=(?:add|remove|delete|buy|cancel)|(?:add|remove|delete)[-_](?:to[-_]cart|item|cart)[^=&]*=.)";
  const ACTS = new RegExp(`${actsPath(VERBS)}|${ACTS_QUERY}`);
  const HOLD = "hold"; // the script that holds back live connections, see hold.js

  /** Browser-enforced: no write leaves the tab unless an approved action opened it. */
  const guard = {
    tabs: [],
    host: "", // without "www.", so that it also covers www.shop.com and api.shop.com
    open: false,
    resting: false, // the page is the user's while the agent is paused
    loading: [], // addresses that the user allowed pages to load from, for this run
    blocked: [],
    async apply() {
      if (!installed || app) return; // the Android code blocks requests itself
      const old = (await api.declarativeNetRequest.getSessionRules()).map((r) => r.id);
      const addRules = [];
      if (this.tabs.length && !this.resting) {
        const tabIds = this.tabs;
        addRules.push(
          { id: 1, priority: 1, action: { type: "block" }, condition: { tabIds, requestMethods: WRITES, resourceTypes: KINDS } },
          // Writes to the portal from any other tab wait too, so a pop-up is no way around the first rule.
          { id: 4, priority: 1, action: { type: "block" }, condition: { requestDomains: [this.host], requestMethods: WRITES, resourceTypes: KINDS } },
          { id: 2, priority: 3, action: { type: "block" }, condition: { tabIds, excludedRequestDomains: [this.host], resourceTypes: ["main_frame"] } });
        this.loading.forEach((u, i) =>
          addRules.push({ id: 10 + i, priority: 2, action: { type: "allow" }, condition: { tabIds, regexFilter: `^${u.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\?.*)?$`, requestMethods: ["post"], resourceTypes: ["xmlhttprequest"] } }));
        // "Somebody has this page open": an editor that gets no answer takes the line for dead and stops saving. The same rule as ALIVE_PATH in base.py.
        addRules.push({ id: 8, priority: 2, action: { type: "allow" }, condition: { tabIds, requestDomains: [this.host], regexFilter: ALIVE, isUrlFilterCaseSensitive: true, requestMethods: ["post"], resourceTypes: ["xmlhttprequest"] } });
        if (!this.open) {
          const words = VERBS.split("|"); // a browser takes only short patterns
          [actsPath(words.slice(0, 6).join("|")), actsPath(words.slice(6).join("|")), ACTS_QUERY].forEach((regexFilter, i) =>
            addRules.push({ id: 5 + i, priority: 1, action: { type: "block" }, condition: { tabIds, requestDomains: [this.host], regexFilter, isUrlFilterCaseSensitive: true, requestMethods: ["get"], resourceTypes: KINDS } }));
        } else
          addRules.push({ id: 3, priority: 2, action: { type: "allow" }, condition: { tabIds, requestDomains: [this.host], requestMethods: WRITES, resourceTypes: KINDS } });
      }
      await api.declarativeNetRequest.updateSessionRules({ removeRuleIds: old, addRules });
    },
    async release() {
      Object.assign(this, { tabs: [], open: false, resting: false, loading: [], blocked: [] });
      approved.clear();
      await api.scripting.unregisterContentScripts({ ids: [HOLD] }).catch(() => {});
      await this.apply();
    },
    /** Puts hold.js into the pages of this run: into the ones to come before their own scripts, and into the open one now. */
    async watch() {
      const matches = [`*://${this.host}/*`, ...(/[a-z]/.test(this.host) && this.host.includes(".") ? [`*://*.${this.host}/*`] : [])];
      await api.scripting.unregisterContentScripts({ ids: [HOLD] }).catch(() => {});
      await api.scripting.registerContentScripts([{ id: HOLD, js: ["hold.js"], matches, world: "MAIN", runAt: "document_start", allFrames: true, persistAcrossSessions: false }]);
    },
  };

  api?.webRequest?.onErrorOccurred.addListener((r) => {
    if (guard.tabs.includes(r.tabId) && (WRITES.includes(r.method.toLowerCase()) || (!guard.open && ACTS.test(r.url))) && r.type !== "main_frame" && guard.blocked.length < 200) guard.blocked.push([r.method, r.url]);
  }, { urls: ["<all_urls>"] });

  const FAMILY = /^(?:cart|basket|bag|checkout|secure|orders?|my|accounts?|m)\./;
  const belongs = (url) => bare(url) === guard.host || (guard.host.includes(".") && FAMILY.test(bare(url)) && bare(url).replace(FAMILY, "") === guard.host);
  const bare = (url) => new URL(url).hostname.replace(/^www\./, "");

  async function inTab(tab, command) {
    if (!guard.tabs.includes(tab)) throw new Error("that tab is not part of this run");
    if (command.cmd === "hold") {
      if (command.on === false && !guard.open && !guard.resting) throw new Error("the user has not approved this action");
      await api.scripting.executeScript({ target: { tabId: tab, allFrames: true }, files: ["hold.js"], world: "MAIN" });
    }
    await api.scripting.executeScript({ target: { tabId: tab }, files: ["extractor.js"] });
    const [out] = await api.scripting.executeScript({ target: { tabId: tab }, func: async (c) => JSON.stringify(await globalThis.__agentsec(c)), args: [command] });
    if (!out?.result) throw new Error("the page could not be read");
    return JSON.parse(out.result);
  }

  const methods = {
    async guard({ tab, origin }) {
      const own = tab === workTab && (await api.tabs.get(tab));
      if (!own || new URL(own.url).origin !== origin) throw new Error("the tab changed before the run started");
      Object.assign(guard, { tabs: [tab], host: bare(origin), open: false });
      await guard.watch();
      await guard.apply();
      return {};
    },
    /** Before a run: brings the user's tab to the website that the request names. */
    async open({ tab, url }) {
      if (tab !== workTab || guard.tabs.length || !web(url)) throw new Error("that page cannot be opened now");
      if (!covers(url)) await allowSite(url);
      await api.tabs.update(tab, { url });
      return landed(async () => {
        const now = await api.tabs.get(tab);
        return { url: now.url, loading: now.status !== "complete" || !web(now.url) };
      });
    },
    async new_tab({ origin }) {
      const tab = await api.tabs.create({ url: "about:blank", active: false });
      guard.tabs.push(tab.id);
      guard.host = bare(origin);
      await guard.apply();
      return { tab: tab.id };
    },
    async close_tab({ tab }) {
      if (guard.tabs.indexOf(tab) < 1) return {}; // never the user's own tab
      guard.tabs = guard.tabs.filter((t) => t !== tab);
      await api.tabs.remove(tab);
      return {};
    },
    async navigate({ tab, url }) {
      if (!guard.tabs.includes(tab) || !belongs(url)) throw new Error("that address is outside the website");
      await api.tabs.update(tab, { url });
      return {};
    },
    async writes({ allowed, action_hash }) {
      if (allowed) {
        const signIn = action_hash === "sign-in" && (await inTab(guard.tabs[0], { cmd: "snapshot" })).login_required;
        if (!signIn && !approved.delete(action_hash)) throw new Error("the user has not approved this action");
      }
      guard.open = allowed;
      await guard.apply();
      return {};
    },
    async rest({ on }) {
      guard.resting = on === true;
      guard.open = false;
      await guard.apply();
      return {};
    },
    async notes() {
      const blocked = guard.blocked;
      guard.blocked = [];
      return { blocked };
    },
    async loading({ urls }) {
      guard.loading.push(...urls);
      await guard.apply();
      return {};
    },
    call: ({ tab, command }) => inTab(tab, command),
    async release() {
      for (const t of guard.tabs.slice(1)) await api.tabs.remove(t).catch(() => {});
      await guard.release();
      return {};
    },
  };

  /** Waits until the page has arrived, also at another address of the same website. */
  async function landed(look) {
    let now;
    for (let i = 0; i < 100; i++) {
      await new Promise((ok) => setTimeout(ok, 300));
      now = await look();
      if (!now.loading) break;
    }
    if (!web(now.url)) throw new Error("the website did not open. Check its address and your connection");
    if (!app && !covers(now.url)) await allowSite(now.url); // it sent us on to another address
    return { url: now.url };
  }

  /** The browser asks about a permission only after a click, so the panel shows a button for it. */
  function allowSite(url) {
    return new Promise((ok, no) => {
      $("allow-what").textContent = `Your browser wants to know whether the agent may work on ${new URL(url).host}.`;
      $("allow").hidden = false;
      const over = (error) => {
        $("allow").hidden = true;
        $("allow-yes").onclick = $("stop-allow").onclick = null;
        error ? no(new Error(error)) : ok();
      };
      $("stop-allow").onclick = () => over("you did not allow it to work on that website");
      $("allow-yes").onclick = async () => over((await api.permissions.request({ origins: originsOf(url) })) ? "" : "you did not allow it to work on that website");
    });
  }

  /** In the app the Android code keeps the pages and the write block. The user's approvals are still counted here. */
  async function inApp(method, params) {
    if (method === "writes" && params.allowed && params.action_hash !== "sign-in" && !approved.delete(params.action_hash)) throw new Error("the user has not approved this action");
    if (method === "release") approved.clear();
    if (method === "open") {
      await app.native("open", params);
      return landed(() => app.native("current"));
    }
    return app.native(method, params);
  }

  async function driverCall({ id, method, params }) {
    try {
      if (!installed || !Object.hasOwn(methods, method)) throw new Error("not supported here");
      if (method === "loading" && !approved.delete(params.action_hash)) throw new Error("the user has not approved this");
      send({ type: "driver_result", id, result: await (app ? inApp(method, params) : methods[method](params)) });
    } catch (e) {
      send({ type: "driver_result", id, error: String(e.message || e) });
    }
  }

  // --------------------------------------------------------------- settings

  $("open-settings").addEventListener("click", () => {
    $("code").value = code;
    showLimits();
    showWatches();
    showRoutines();
    $("settings").showModal();
  });
  $("close-settings").addEventListener("click", () => $("settings").close());
  $("browser").addEventListener("change", describeChoice);
  async function useKey() {
    const key = /nvapi-[\w-]+/.exec($("key").value)?.[0] || $("key").value.trim(); // copied with something around it
    if (!key) return;
    problem("");
    $("key").value = "";
    status("Checking the key", false);
    await inside.setKey(key);
  }
  $("key-form").addEventListener("submit", (e) => {
    e.preventDefault();
    useKey();
  });
  $("key").addEventListener("paste", () => setTimeout(() => /nvapi-[\w-]{20}/.test($("key").value) && useKey()));
  $("get-key").addEventListener("click", () => (app ? app.native("open", { url: KEYS }) : api.tabs.create({ url: KEYS })));
  $("change-key").addEventListener("click", () => {
    $("settings").close();
    $("setup").hidden = false;
    $("key").focus();
  });
  $("pair").addEventListener("submit", async () => {
    code = $("code").value.trim();
    if (installed) await api.storage.local.set({ code });
    else sessionStorage.setItem("code", code);
    problem("");
    connect();
  });
  $("options").addEventListener("submit", (e) => {
    e.preventDefault();
    problem("");
    send({ type: "save_settings", promptshield: $("promptshield").value, report_to: $("report-to").value });
  });
  $("detail").addEventListener("submit", (e) => {
    e.preventDefault();
    problem("");
    send({ type: "save_detail", name: $("detail-name").value.trim(), value: $("detail-value").value.trim() });
    $("detail-name").value = $("detail-value").value = "";
  });
  $("login").addEventListener("submit", (e) => {
    e.preventDefault();
    send({ type: "save_login", url: $("login-url").value.trim(), username: $("login-user").value, password: $("login-pass").value });
    $("login-pass").value = "";
  });

  $("home-as").addEventListener("change", () => api.storage.local.set({ home: $("home-as").value }));
  $("on-top").addEventListener("change", () => localStorage.setItem("on-top", $("on-top").checked ? "yes" : "no"));
  $("on-top").checked = localStorage.getItem("on-top") !== "no";
  $("on-top").parentElement.hidden = !POPUP || !globalThis.documentPictureInPicture;
  $("window").hidden = !installed || Boolean(app) || !(api.sidePanel || api.sidebarAction);
  addEventListener("focus", () => question || mark(""));
  addEventListener("beforeunload", (e) => running && !app && e.preventDefault()); // closing it would end the task

  suggest();
  $("live").checked = localStorage.getItem("live") !== "no";

  document.body.dataset.home = inside ? "phone" : "computer"; // which settings are shown
  (async () => {
    if (app) return connect();
    if (installed) {
      $("home-as").value = (await api.storage.local.get("home")).home || "popup";
      api.runtime.connect({ name: "panel" }); // the background lifts the write block if this panel closes
      await guard.apply();
      await watchTabs();
    }
    if (inside) return connect();
    code = await savedCode();
    connect();
  })();
})();
