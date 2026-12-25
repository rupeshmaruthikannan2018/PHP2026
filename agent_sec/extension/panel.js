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
        status(m.problem ? "Connected, no model" : `Connected, ${m.model}`, !m.problem);
        problem(m.problem);
        if (!inside) {
          $("promptshield").value = m.settings.promptshield;
          $("report-to").value = m.settings.report_to;
          shield(m.shield);
        }
        browsers(m.browsers);
        logins(m.logins);
        details(m.details);
        refresh();
        break;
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
        addStep(`Started in ${app ? "this app" : m.driver.match(/browser=(\S+)/)?.[1] || "the browser"}`, "", "look"); break;
      case "note": if (/failed/.test(m.text)) addStep("That browser did not start", m.text, "blocked"); break;
      case "step": step(m.entry); break;
      case "confirm": ask(m); break;
      case "confirm_closed": if (question?.id === m.id) closeQuestion(); break;
      case "report": finish(m.report, m.portal, m.list); break;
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
      app ? "Open the website above and sign in there if it needs it."
      : v === "tab" ? "Uses the tab you are looking at, with your own sign-in."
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
  async function suggest() {
    const tab = installed ? await currentTab().catch(() => null) : null;
    const here = URL.canParse(tab?.url || "") ? new URL(tab.url).host : "";
    const past = [...new Set([...earlier().filter((e) => e.site === here), ...earlier().filter((e) => e.site !== here)].map((e) => e.request))].slice(0, 4);
    $("ideas").replaceChildren(...past.map((text) => Object.assign(document.createElement("button"), { type: "button", textContent: text, className: "past" })), ...examples.slice(0, Math.max(2, 4 - past.length)));
  }

  function logins(list) {
    $("logins").replaceChildren(...list.map((origin) => kept(origin, `the login for ${origin}`, () => send({ type: "forget_login", url: origin }))));
    if (list.length && !$("url").value) $("url").value = list[0];
  }

  async function currentTab() {
    if (app) return app.native("current");
    const asked = Number(new URLSearchParams(location.search).get("tab"));
    if (asked) return api.tabs.get(asked);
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
  });
  $("task").addEventListener("submit", (e) => {
    e.preventDefault();
    begin({ request: $("request").value.trim(), url: $("url").value.trim() });
  });

  async function begin(what) {
    problem("");
    const start = { type: "start", browser: $("browser").value, live: $("live").checked, ...what };
    localStorage.setItem("live", $("live").checked ? "yes" : "no");
    if (!start.request) return problem("Say what you want done first.");
    if (start.browser === "tab") {
      const tab = await currentTab();
      if (!/^https?:/.test(tab?.url || "")) return problem(app ? "Type the website's address at the top and tap Go first." : "Open the website in this tab first.");
      if (app) Object.assign(start, { tab: tab.id, url: tab.url, agent: agentName(), firewall: true });
      else {
        const site = `${new URL(tab.url).protocol}//${new URL(tab.url).hostname}/*`;
        // Shops keep the cart or the checkout at cart.shop.com, so the permission covers the addresses below the site's name too.
        const name = bare(tab.url);
        const origins = /[a-z]/i.test(name) && name.includes(".") ? [site, `${new URL(tab.url).protocol}//*.${name}/*`] : [site];
        const held = await api.permissions.contains({ origins });
        if (!held && !(await api.permissions.request({ origins }))) return problem("The agent needs your permission to work on this site.");
        Object.assign(start, { tab: tab.id, url: tab.url, agent: agentName(), firewall: Boolean(api.declarativeNetRequest?.updateSessionRules) });
      }
    } else if (!start.url) return problem("Enter the website address.");
    running = true;
    workSite = URL.canParse(start.url) ? new URL(start.url).host : "";
    refresh();
    $("task").hidden = true;
    $("run").hidden = false;
    $("unfinished").hidden = true;
    $("asked").textContent = start.request;
    $("steps").replaceChildren();
    $("report").hidden = true;
    $("working").hidden = false;
    $("stop").hidden = false;
    send(start);
  }

  function agentName() {
    const m = /(Edg|Firefox|Chrome|Version)\/([\d.]+)/.exec(navigator.userAgent.replace(/Chrome\/[\d.]+(?=.*Edg\/)/, ""));
    return m ? `${{ Edg: "edge", Version: "safari" }[m[1]] || m[1].toLowerCase()}/${m[2]}` : "browser";
  }

  // ------------------------------------------------------------------- feed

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
    li.scrollIntoView({ block: "nearest" });
  }

  const plain = (text) => (text || "").replaceAll("[REDACTED_PII]", "(hidden)"); // the log holds no emails or phone numbers

  function step(e) {
    if (e.step === "attach" || e.step === "report") return;
    if (e.step === "sign-in") return addStep(e.result === "signed_in" ? "Signed in" : "Sign-in was not accepted", "", e.result === "signed_in" ? "look" : "blocked");
    if (e.step === "records") {
      if (e.result === "changed") addStep(`Your ${e.verified} changed without your approval`, "", "blocked");
      if (e.result === "APPLIED") addStep("Confirmed on the site", e.verified, "act");
      return;
    }
    if (e.step === "loading") return addStep(e.description, e.result === "allowed" ? "Allowed until this task ends." : "You said no.", e.result === "allowed" ? "act" : "blocked");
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

  function finish(report, portal, list) {
    running = false;
    app?.native("show", { size: "half" });
    refresh();
    closeQuestion();
    $("working").hidden = true;
    $("stop").hidden = true;
    if (!report) {
      $("run").hidden = true;
      $("task").hidden = false;
      cutOff(unfinished);
      return;
    }
    $("report").dataset.status = report.status;
    $("report").querySelector("h2").textContent = report.status === "done" ? "Done" : "Not done";
    $("report").querySelector("p").textContent = report.summary;
    $("portal-report").textContent = portal || "";
    $("save-list").hidden = !list?.length;
    $("saved-file").textContent = "";
    $("report").hidden = false;
    $("again").focus();
  }

  $("save-list").addEventListener("click", () => send({ type: "save_list" }));
  $("again").addEventListener("click", () => {
    suggest();
    $("run").hidden = true;
    $("task").hidden = false;
    cutOff(unfinished);
    $("request").focus();
  });
  $("stop").addEventListener("click", () => send({ type: "stop" }));

  // ----------------------------------------------------------- confirmation

  const approved = new Set(); // hashes the user approved here, each good for one write

  function ask(m) {
    question = m;
    $("confirm-what").textContent = m.action_description;
    $("confirm-warnings").replaceChildren(...m.warnings.map((w) => Object.assign(document.createElement("li"), { textContent: w })));
    $("confirm").hidden = false;
    $("yes").disabled = true; // so that a click meant for something else cannot approve
    setTimeout(() => ($("yes").disabled = false), 700);
    $("no").focus();
    app?.native("show", { size: "half" }); // the question must be in sight, also when the panel was made small
  }

  function closeQuestion() {
    question = null;
    $("confirm").hidden = true;
  }

  function reply(yes, event) {
    if (!question || !event.isTrusted) return;
    if (yes) approved.add(question.action_hash);
    send({ type: "confirm_answer", id: question.id, approved: yes });
    closeQuestion();
  }
  $("yes").addEventListener("click", (e) => reply(true, e));
  $("no").addEventListener("click", (e) => reply(false, e));

  // ------------------------------------------------ working in the user's tab

  const WRITES = ["post", "put", "patch", "delete"];
  const KINDS = ["main_frame", "sub_frame", "xmlhttprequest", "ping", "script", "image", "stylesheet", "font", "media", "object", "other"];

  /** Browser-enforced: no write leaves the tab unless an approved action opened it. */
  const guard = {
    tabs: [],
    host: "", // without "www.", so that it also covers www.shop.com and api.shop.com
    open: false,
    loading: [], // addresses that the user allowed pages to load from, for this run
    blocked: [],
    async apply() {
      if (!installed || app) return; // the Android code blocks requests itself
      const old = (await api.declarativeNetRequest.getSessionRules()).map((r) => r.id);
      const addRules = [];
      if (this.tabs.length) {
        const tabIds = this.tabs;
        addRules.push(
          { id: 1, priority: 1, action: { type: "block" }, condition: { tabIds, requestMethods: WRITES, resourceTypes: KINDS } },
          // Writes to the portal from any other tab wait too, so a pop-up is no way around the first rule.
          { id: 4, priority: 1, action: { type: "block" }, condition: { requestDomains: [this.host], requestMethods: WRITES, resourceTypes: KINDS } },
          { id: 2, priority: 3, action: { type: "block" }, condition: { tabIds, excludedRequestDomains: [this.host], resourceTypes: ["main_frame"] } });
        this.loading.forEach((u, i) =>
          addRules.push({ id: 10 + i, priority: 2, action: { type: "allow" }, condition: { tabIds, regexFilter: `^${u.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\?.*)?$`, requestMethods: ["post"], resourceTypes: ["xmlhttprequest"] } }));
        if (this.open)
          addRules.push({ id: 3, priority: 2, action: { type: "allow" }, condition: { tabIds, requestDomains: [this.host], requestMethods: WRITES, resourceTypes: KINDS } });
      }
      await api.declarativeNetRequest.updateSessionRules({ removeRuleIds: old, addRules });
    },
    async release() {
      Object.assign(this, { tabs: [], open: false, loading: [], blocked: [] });
      approved.clear();
      await this.apply();
    },
  };

  api?.webRequest?.onErrorOccurred.addListener((r) => {
    if (guard.tabs.includes(r.tabId) && WRITES.includes(r.method.toLowerCase()) && r.type !== "main_frame" && guard.blocked.length < 200) guard.blocked.push([r.method, r.url]);
  }, { urls: ["<all_urls>"] });

  const FAMILY = /^(?:cart|basket|bag|checkout|secure|orders?|my|accounts?|m)\./;
  const belongs = (url) => bare(url) === guard.host || (guard.host.includes(".") && FAMILY.test(bare(url)) && bare(url).replace(FAMILY, "") === guard.host);
  const bare = (url) => new URL(url).hostname.replace(/^www\./, "");

  async function inTab(tab, command) {
    if (!guard.tabs.includes(tab)) throw new Error("that tab is not part of this run");
    await api.scripting.executeScript({ target: { tabId: tab }, files: ["extractor.js"] });
    const [out] = await api.scripting.executeScript({ target: { tabId: tab }, func: async (c) => JSON.stringify(await globalThis.__agentsec(c)), args: [command] });
    if (!out?.result) throw new Error("the page could not be read");
    return JSON.parse(out.result);
  }

  const methods = {
    async guard({ tab, origin }) {
      const own = await currentTab();
      if (own?.id !== tab || new URL(own.url).origin !== origin) throw new Error("the tab changed before the run started");
      Object.assign(guard, { tabs: [tab], host: bare(origin), open: false });
      await guard.apply();
      return {};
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

  /** In the app the Android code keeps the pages and the write block. The user's approvals are still counted here. */
  async function inApp(method, params) {
    if (method === "writes" && params.allowed && params.action_hash !== "sign-in" && !approved.delete(params.action_hash)) throw new Error("the user has not approved this action");
    if (method === "release") approved.clear();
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
    $("settings").showModal();
  });
  $("close-settings").addEventListener("click", () => $("settings").close());
  $("browser").addEventListener("change", describeChoice);
  $("key-form").addEventListener("submit", async () => {
    problem("");
    await inside.setKey($("key").value.trim());
    $("key").value = "";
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

  suggest();
  $("live").checked = localStorage.getItem("live") !== "no";

  document.body.dataset.home = inside ? "phone" : "computer"; // which settings are shown
  (async () => {
    if (app) return connect();
    if (installed) {
      api.runtime.connect({ name: "panel" }); // the background lifts the write block if this panel closes
      await guard.apply();
    }
    if (inside) return connect();
    code = await savedCode();
    connect();
  })();
})();
