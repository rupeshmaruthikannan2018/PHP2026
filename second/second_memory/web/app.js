"use strict";
// Stored text may be hostile, so it only ever reaches the page through textContent.
const $ = (id) => document.getElementById(id);
let token = new URLSearchParams(location.hash.slice(1)).get("token") || sessionStorage.getItem("token") || "";
if (location.hash) history.replaceState(null, "", location.pathname);
let offset = 0;
let noticeTimer;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function notice(text) {
  $("notice").textContent = text;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 6000);
}

async function api(path, body) {
  const options = { headers: { Authorization: "Bearer " + token } };
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch("/api/" + path, options);
  } catch {
    throw new Error("The memory server is not answering. Is it still running?");
  }
  const data = await response.json();
  if (response.status === 401) askForToken();
  if (!response.ok) throw new Error("That did not work: " + data.error + ".");
  return data;
}

async function busy(button, work) {
  button.disabled = true;
  try {
    await work();
  } catch (error) {
    notice(error.message);
  } finally {
    button.disabled = false;
  }
}

function askForToken() {
  sessionStorage.removeItem("token");
  document.querySelectorAll("main > section, nav").forEach((s) => { s.hidden = true; });
  $("login").hidden = false;
}

function show(view) {
  $("login").hidden = true;
  document.querySelector("nav").hidden = false;
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== view; });
  document.querySelectorAll("nav button").forEach((b) => {
    if (b.dataset.view === view) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  if (view === "held") return loadHeld();
  if (view === "all") return loadAll(true);
  return refresh();
}

const FROM = { user: "you", agent: "your assistant", tool: "a tool", import: "an import", peer: "another person",
  document: "a document", email: "an email", web: "a web page", unknown: "an unknown source" };
const STATUS = { active: "in use", quarantined: "held", contested: "held: disagrees", superseded: "replaced",
  rejected: "rejected by you", rolled_back: "rolled back" };

function card(item, extra = []) {
  const box = el("article", undefined, "card" + (item.status === "active" ? "" : " off"));
  box.append(el("p", item.text));
  for (const label of extra) box.append(el("span", label, "tag"));
  if (item.superseded_by && item.status === "active") {
    box.append(el("span", "probably outdated", "tag"));
    const button = el("button", "Still true");
    button.addEventListener("click", () => busy(button, async () => {
      await api("still_true", { id: item.id });
      button.previousSibling.remove();
      button.remove();
      notice("The mark is gone.");
    }));
    box.append(button);
  }
  const from = FROM[item.origin] + (item.source && item.source !== item.origin ? " (" + item.source + ")" : "");
  box.append(el("p", `${item.valid_from.slice(0, 10)}, from ${from}, ${STATUS[item.status]}`, "quiet"));
  return box;
}

function eraseButton(item, after) {
  const button = el("button", "Erase", "danger");
  button.addEventListener("click", () => busy(button, () => erase({ ids: [item.id] }, `"${item.text.slice(0, 200)}"`, after)));
  return button;
}

function confirmErase(text) {
  $("confirm-text").textContent = text + " and everything built from it will be erased. This cannot be undone.";
  $("confirm").showModal();
  return new Promise((resolve) => {
    $("confirm-yes").onclick = () => { $("confirm").close("yes"); };
    $("confirm-no").onclick = () => { $("confirm").close("no"); };
    $("confirm").onclose = () => { resolve($("confirm").returnValue === "yes"); $("confirm").returnValue = ""; };
  });
}

async function erase(what, text, after, path = "forget") {
  if (!(await confirmErase(text))) return;
  const report = await api(path, what);
  const n = report.erased.length;
  let message = n ? `Erased ${n} ${n === 1 ? "entry" : "entries"}. ` : "Nothing matched, so nothing was erased.";
  if (n) message += report.verified ? "Checked: it is gone from the tables, the search and the file." : "Some traces may remain. Close other programs using the file, then erase again.";
  if (report.still_mentioned_by.length) message += ` ${report.still_mentioned_by.length} other memories use the same words; look in All.`;
  await after();
  notice(message);
}

async function refresh() {
  const state = await api("state");
  const held = (state.status.quarantined || 0) + (state.status.contested || 0) + state.calls;
  $("summary").textContent = `${state.total} entries for "${state.space}"`;
  $("held-count").textContent = held;
  $("held-count").hidden = !held;
  const box = $("profile");
  box.replaceChildren();
  const list = el("dl");
  for (const [entity, facts] of Object.entries(state.profile)) {
    for (const [name, value] of Object.entries(facts)) {
      const button = el("button", "History");
      button.setAttribute("aria-label", "History of " + name);
      button.addEventListener("click", () => busy(button, () => showHistory(entity, name)));
      list.append(el("dt", entity === "user" || entity === "world" ? name : `${entity}: ${name}`),
        el("dd", Array.isArray(value) ? value.join(", ") : value), button);
    }
  }
  box.append(list.children.length ? list : el("p", "Nothing yet. Use Add to store a first memory.", "quiet"));
}

async function showHistory(entity, name) {
  const items = await api("history?" + new URLSearchParams({ entity, attribute: name }));
  const box = $("answer");
  box.replaceChildren(el("h2", "History of " + name));
  for (const i of items) {
    const line = card(i);
    line.append(el("p", i.valid_to ? `True from ${i.valid_from.slice(0, 10)} to ${i.valid_to.slice(0, 10)}` : `True since ${i.valid_from.slice(0, 10)}`, "quiet"));
    box.append(line);
  }
  box.scrollIntoView({ block: "start" });
}

async function ask() {
  const body = { query: $("query").value, purpose: $("action").checked ? "action" : "answer" };
  // The end of the chosen day, in the visitor's own time zone.
  if ($("as-of").value) body.as_of = new Date($("as-of").value + "T23:59:59").getTime() / 1000;
  const r = await api("recall", body);
  const box = $("answer");
  box.replaceChildren();
  if (!r.hits.length) box.append(el("p", "Nothing stored answers that.", "card"));
  else if (!r.answerable) box.append(el("p", "Nothing stored clearly answers that. The closest memories are below.", "quiet"));
  for (const hit of r.hits) {
    const node = card(hit, hit.labels);
    const row = el("div", undefined, "row");
    row.append(eraseButton(hit, ask));
    node.append(row);
    box.append(node);
  }
  for (const c of r.conflicts) box.append(el("p", "Disagreement: " + c, "tag"));
  if (r.withheld.length) {
    const more = el("details");
    more.append(el("summary", `${r.withheld.length} held back`));
    for (const w of r.withheld) more.append(card(w, [w.why]));
    box.append(more);
  }
  await refresh();
}

function value(v) {
  return typeof v === "string" ? v : JSON.stringify(v);
}

async function loadCalls() {
  const calls = await api("calls");
  $("calls").hidden = !calls.length;
  $("call-list").replaceChildren();
  for (const call of calls) {
    const node = el("article", undefined, "card");
    node.append(el("h3", call.tool));
    const list = el("dl", undefined, "values");
    for (const [name, v] of Object.entries(call.arguments)) list.append(el("dt", name), el("dd", value(v)));
    node.append(list);
    for (const f of call.findings) if (f.verdict !== "allow") node.append(el("p", `${f.argument} "${f.value}": ${f.why}.`, "tag"));
    const row = el("div", undefined, "row");
    for (const [label, approve] of [["Allow once", true], ["Refuse", false]]) {
      const button = el("button", label);
      button.addEventListener("click", () => busy(button, async () => {
        await api("decide", { id: call.id, approve });
        await loadHeld();
        notice(approve ? "Allowed once. Your assistant can try again now." : "Refused.");
      }));
      row.append(button);
    }
    node.append(row);
    $("call-list").append(node);
  }
}

async function loadHeld() {
  await loadCalls();
  const items = [...await api("items?status=quarantined&limit=200"), ...await api("items?status=contested&limit=200")];
  const box = $("held-list");
  box.replaceChildren();
  if (!items.length) box.append(el("p", "Nothing is waiting.", "card"));
  for (const item of items) {
    const node = card(item, item.reasons);
    const row = el("div", undefined, "row");
    for (const [label, approve] of [["Trust and use it", true], ["Reject", false]]) {
      const button = el("button", label);
      button.addEventListener("click", () => busy(button, async () => {
        await api("review", { id: item.id, approve });
        await loadHeld();
      }));
      row.append(button);
    }
    row.append(eraseButton(item, loadHeld));
    node.append(row);
    box.append(node);
  }
  await refresh();
}

async function loadAll(fresh) {
  if (fresh) { offset = 0; $("all-list").replaceChildren(); }
  const items = await api(`items?limit=50&offset=${offset}`);
  offset += items.length;
  for (const item of items) {
    const node = card(item);
    const row = el("div", undefined, "row");
    row.append(eraseButton(item, () => loadAll(true)));
    node.append(row);
    $("all-list").append(node);
  }
  if (!offset) $("all-list").append(el("p", "Nothing stored yet.", "card"));
  $("more").hidden = items.length < 50;
  await refresh();
}

function onSubmit(id, work) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    busy(event.submitter || event.target.querySelector("button"), work);
  });
}

onSubmit("login", async () => { token = $("token").value.trim(); await start(); });
onSubmit("ask-form", ask);
onSubmit("add-form", async () => {
  const r = await api("remember", { text: $("text").value, origin: $("origin").value, source: $("source").value });
  const said = { active: "Remembered.", quarantined: "Held for your decision. See Held.", duplicate: "Already stored.",
    rejected: "Not stored." }[r.status] || "Stored.";
  const box = $("added");
  box.replaceChildren(el("p", said, "tag" + (r.status === "active" ? " good" : "")));
  for (const reason of r.reasons) box.append(el("p", reason, "quiet"));
  if (r.superseded.length) box.append(el("p", "This replaced an older value. The old one is kept as history.", "quiet"));
  if (r.outdated.length) box.append(el("p", `${r.outdated.length} older ${r.outdated.length === 1 ? "memory looks" : "memories look"} outdated now. You can undo that in All.`, "quiet"));
  if (r.contested.length) box.append(el("p", "It disagrees with something you trust more, so that part is held.", "quiet"));
  if (r.status !== "rejected") $("text").value = "";
  await refresh();
});
async function plan() {
  const p = await api("forget/plan", { request: $("request").value });
  const box = $("plan");
  box.replaceChildren();
  if (!p.matches.length) return box.append(el("p", "Nothing stored matches that. Try naming the thing itself.", "card"));
  box.append(el("p", "Untick what should stay. Only the ticked sentences are erased; the rest of each memory is kept.", "quiet"));
  const ticks = p.matches.map((m) => {
    const line = el("label", undefined, "check card");
    const tick = el("input");
    tick.type = "checkbox";
    tick.checked = true;
    line.append(tick, el("span", m.sentence));
    box.append(line);
    return [tick, m];
  });
  const button = el("button", "Erase the ticked sentences", "danger");
  button.addEventListener("click", () => busy(button, async () => {
    const sentences = {};
    let n = 0;
    for (const [tick, m] of ticks) if (tick.checked) { (sentences[m.id] = sentences[m.id] || []).push(m.sentence); n += 1; }
    if (!n) throw new Error("Tick at least one sentence.");
    await erase({ sentences }, `${n} ${n === 1 ? "sentence" : "sentences"}`,
      async () => { box.replaceChildren(); $("request").value = ""; await refresh(); }, "forget/cut");
  }));
  box.append(button);
}
onSubmit("plan-form", plan);
onSubmit("source-form", () => erase({ source: $("bad-source").value }, `Everything from "${$("bad-source").value}"`,
  async () => { $("bad-source").value = ""; await refresh(); }));
onSubmit("import-form", async () => {
  let data;
  try {
    data = JSON.parse(await $("file").files[0].text());
  } catch {
    throw new Error("That file is not JSON.");
  }
  const r = await api("import", { data });
  const stored = Object.entries(r.stored).map(([k, n]) => `${n} ${STATUS[k] || k}`).join(", ") || "none";
  $("imported").replaceChildren(el("p", `Read ${r.read}: ${stored}. ${r.no_longer_true} were already marked as no longer true.`, "tag good"),
    ...r.problems.map((p) => el("p", p, "quiet")));
  $("import-form").reset();
  await refresh();
});
onSubmit("erase-form", () => erase({ contains: $("erase-words").value }, `Every memory that contains "${$("erase-words").value}"`,
  async () => { $("erase-words").value = ""; await refresh(); }));
$("verify").addEventListener("click", (e) => busy(e.target, async () => {
  const head = JSON.parse(localStorage.getItem("head") || "null");
  const r = await api("verify", head ? { expected_head: head } : {});
  const box = $("verified");
  box.replaceChildren(el("p", r.ok ? `All good. ${r.items} entries match ${r.events} signed events.` : "Something was changed from outside.", "tag" + (r.ok ? " good" : "")));
  for (const p of r.problems.slice(0, 20)) box.append(el("p", p));
  if (r.ok) localStorage.setItem("head", JSON.stringify(r.head));
}));
$("export").addEventListener("click", (e) => busy(e.target, async () => {
  const link = el("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(await api("export"), null, 2)], { type: "application/json" }));
  link.download = "second-memory.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}));
$("more").addEventListener("click", (e) => busy(e.target, () => loadAll(false)));
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => busy(b, () => show(b.dataset.view))));

async function start() {
  if (!token) return askForToken();
  try {
    await show("ask");
    sessionStorage.setItem("token", token);
  } catch (error) {
    notice(error.message);
  }
}
start();
