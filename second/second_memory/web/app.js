"use strict";
// Stored text may be hostile, so it only ever reaches the page through textContent.
const $ = (id) => document.getElementById(id);
let token = new URLSearchParams(location.hash.slice(1)).get("token") || sessionStorage.getItem("token") || "";
if (location.hash) history.replaceState(null, "", location.pathname);
let noticeTimer;
// Only the page's own words are translated, never what the owner wrote. A sentence without a translation stays English.
const T = (text) => (window.words && window.words[text]) || text;
// The same with gaps: F("Last used {day}", { day: "2 May" }).
const F = (text, gaps) => T(text).replace(/\{(\w+)\}/g, (all, name) => (name in gaps ? gaps[name] : all));

// A sentence that the server put together. A row with gaps, such as "comes from {where}", fits it with anything in them.
function inWords(text) {
  if (!window.words || T(text) !== text) return T(text);
  for (const row of Object.keys(window.words)) {
    if (!row.includes("{")) continue;
    const names = [...row.matchAll(/\{(\w+)\}/g)].map((m) => m[1]);
    const shape = row.replace(/[.*+?^$()[\]\\|]/g, "\\$&").replace(/\{\w+\}/g, "(.+)");
    const found = text.match(new RegExp(`^${shape}$`, "s"));
    if (found) return F(row, Object.fromEntries(names.map((name, n) => [name, inWords(found[n + 1])])));
  }
  return text;
}

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function notice(text, ...more) {
  ($("sheet").open ? $("sheet") : document.body).append($("notice")); // an open sheet covers the page
  $("notice").replaceChildren(T(text), ...more);
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, more.length ? 12000 : 6000);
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
  if (!response.ok) throw new Error(F("That did not work: {why}.", { why: inWords(data.error) }));
  return data;
}

async function busy(button, work) {
  button.disabled = true;
  $("notice").hidden = true;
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

const LOAD = { home: refresh, memories: () => loadList(true), approve: loadApprove, settings: loadPrivacy };

function show(view) {
  $("login").hidden = true;
  document.querySelector("nav").hidden = false;
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== view; });
  document.querySelectorAll("nav button").forEach((b) => {
    if (b.dataset.view === view) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $("notice").hidden = true;
  scrollTo(0, 0);
  return LOAD[view]();
}

const FROM = { user: "You", agent: "Your assistant", tool: "A tool", import: "Imported", peer: "Another person",
  document: "A document", email: "An email", web: "A web page", unknown: "Unknown source" };
const STATUS = { active: "in use", quarantined: "waiting for your yes", contested: "waiting: disagrees with you", superseded: "replaced",
  rejected: "refused by you", rolled_back: "taken back", duplicate: "already there" };
// One name for one thing, on every page.
function factLabel(entity, name) {
  return entity === "user" || entity === "world" ? title(name) : `${title(entity)}: ${title(name)}`;
}

const NAMES = { home: "Home", employer: "Work", job: "Job", phone: "Phone", allergy: "Allergy", diet: "Diet" };

function title(name) {
  return (NAMES[name] && T(name === "home" && window.words ? "Where you live" : NAMES[name])) || name.charAt(0).toUpperCase() + name.slice(1).replaceAll("_", " "); // "Home" is also the first page
}

const locale = () => (window.words ? document.documentElement.lang : undefined);

function day(iso) {
  return new Date(iso).toLocaleDateString(locale(), { day: "numeric", month: "short", year: "numeric" });
}

function count(n, one, many) {
  return F(n === 1 ? one : many, { n });
}

function action(label, className, work) {
  const button = el("button", label && T(label), className);
  button.type = "button";
  button.addEventListener("click", () => busy(button, work));
  return button;
}

// "[m_1, m_2]" ids and rule names mean nothing to a reader.
function plain(label) {
  if (label.startsWith("unverified")) return T("Not checked");
  if (/^(probably|maybe|partly) outdated/.test(label)) {
    const now = label.match(/, now (.+)$/);
    return now ? F("Outdated, now {value}", { value: now[1] }) : T("Outdated") + (label.startsWith("maybe") ? "?" : "");
  }
  return inWords(label.replace(/^[a-z-]+: /, "").replace(/\bm_[0-9a-f]+\b/g, "another memory"));
}

function card(item, labels = []) {
  const box = el("article", undefined, "card" + (item.status === "active" ? "" : " off"));
  box.append(el("p", item.text, "say"));
  const meta = el("div", undefined, "meta");
  const named = item.source && item.source !== item.origin && item.origin !== "user";
  const from = T(FROM[item.origin]) + (named ? ": " + item.source : "");
  meta.append(el("span", from, "tag" + (item.origin === "user" ? " you" : "")), el("span", day(item.valid_from)));
  if (item.origin !== "user" && item.status === "active") meta.append(item.trust >= 0.8 ? el("span", T("Confirmed by you"), "tag good") : el("span", T("Not confirmed"), "tag"));
  if (item.status !== "active") meta.append(el("span", T(STATUS[item.status])));
  if (item.until) meta.append(el("span", F("Erases itself on {day}", { day: day(item.until) }), "tag"));
  const marked = item.superseded_by && item.status === "active";
  const tags = new Set([...labels.map(plain), ...(marked ? ["Outdated"] : [])]);
  tags.delete("Not checked"); // the source already says so
  if ([...tags].some((t) => t.startsWith("Outdated,"))) tags.delete("Outdated");
  for (const t of tags) meta.append(el("span", T(t), "tag call"));
  box.append(meta);
  return box;
}

// A memory with everything the owner can do to it.
function memory(item, labels, after) {
  const box = card(item, labels);
  const end = el("span", undefined, "end");
  if (item.superseded_by && item.status === "active") {
    end.append(action("Still true", "plain", async () => { await api("still_true", { id: item.id }); await after(); notice("The mark is gone."); }));
  }
  const own = item.origin === "user" && item.kind !== "fact" && item.status === "active";
  if (own) end.append(action("Edit", "plain", () => edit(item, after)));
  end.append(action("Erase", "plain", () => erase({ ids: [item.id] }, `"${item.text.slice(0, 200)}"`, after)));
  if (item.kind !== "fact" && item.status === "active") end.append(action("More", "plain", () => more(item, own, after)));
  box.querySelector(".meta").append(end);
  return box;
}

// What is needed less often, each with a line that says what it does.
async function more(item, own, after) {
  const list = el("div", undefined, "choices");
  const choice = (name, text, work) => {
    const button = action(undefined, undefined, work);
    button.append(el("strong", T(name)), el("span", T(text)));
    list.append(button);
  };
  const content = [el("p", `"${item.text.slice(0, 300)}"`, "say"), list];
  if (own) {
    const unsure = await api("unsure", { id: item.id });
    if (unsure.length) content.splice(1, 0, ...unsure.map((f) => question(item.id, f, async () => { $("sheet").close(); await after(); })));
    choice("Teach me what it says", "I read notes like this one the same way from then on.", () => teach(item, after));
  }
  if (item.origin !== "user" && item.trust < 0.8) {
    choice("This is true", "Your assistants may then act on it. It still says who brought it.", async () => {
      await api("vouch", { ids: [item.id] });
      $("sheet").close();
      await after();
      notice("Confirmed.");
    });
  }
  if ((await api("apps")).on) choice("What it is about", "Decides which connected apps may see it.", () => about(item, after));
  choice(item.until ? "Change the last day" : "Let it erase itself", "Choose the last day to keep it.", () => eraseOn(item, after));
  const facts = el("dl");
  const trust = item.origin === "user" ? "You said it, so it counts most." : item.trust >= 0.8 ? "You confirmed it." : "Nobody confirmed it, so nothing acts on it.";
  for (const [name, text] of [["Said", day(item.valid_from)], ["Saved here", day(item.created)], ["Came from", T(FROM[item.origin]) + (item.origin !== "user" && item.source !== item.origin ? ": " + item.source : "")], ["Trust", T(trust)]]) {
    facts.append(el("dt", T(name)), el("dd", text));
  }
  openSheet("This memory", ...content, facts);
}

// The owner's word on what a memory is about counts more than the judgement of the small model.
async function about(item, after) {
  const now = (await api("label", { id: item.id })).topics;
  const ticks = Object.entries(TOPICS).map(([id, name]) => [id, ...tick(name, now.includes(id))]);
  const send = async (topics) => {
    await api("label", { id: item.id, topics });
    $("sheet").close();
    await after();
    notice("Saved. It counts from now on.");
  };
  openSheet("What is it about?", el("p", `"${item.text.slice(0, 200)}"`, "say"), el("p", T("Apps see it only if they may see every topic ticked here."), "quiet"), ...ticks.map(([, row]) => row),
    action("Save", "primary", () => send(ticks.filter(([, , t]) => t.checked).map(([id]) => id))));
}

// A fact the reader is not sure of. It counts only after the owner's yes.
function question(id, fact, after) {
  const box = el("div", undefined, "card asks");
  box.append(el("p", `${T("Is this right?")} ${factLabel(fact.entity, fact.attribute)}: ${fact.value}`, "say"));
  const row = el("div", undefined, "row");
  row.append(action("Yes", undefined, async () => after((await api("confirm", { id, ...fact })).read)), action("No", undefined, () => box.remove()));
  box.append(row);
  return box;
}

function openSheet(heading, ...content) {
  $("sheet-title").textContent = T(heading);
  $("sheet-body").replaceChildren(...content);
  if (!$("sheet").open) $("sheet").showModal();
}

function edit(item, after) {
  const form = el("form");
  const label = el("label", T("Correct the words. The old wording is erased."));
  label.htmlFor = "edit-text";
  const field = el("textarea");
  field.id = "edit-text";
  field.rows = 4;
  field.required = true;
  field.maxLength = 20000;
  field.value = item.text;
  const save = el("button", T("Save"), "primary");
  form.append(label, field, save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(save, async () => {
      await api("correct", { id: item.id, text: field.value });
      $("sheet").close();
      await after();
      notice("Corrected.");
    });
  });
  openSheet("Edit memory", form);
}

function field(name, id, given, options = {}) {
  const label = el("label", T(name));
  const input = Object.assign(el("input"), { id, value: given, maxLength: 200, ...options });
  label.htmlFor = id;
  return [label, input];
}

// The owner shows once what a note says. Later notes in like words are then read the same way.
function teach(item, after) {
  const form = el("form");
  const said = el("p", `"${item.text.slice(0, 300)}"`, "say");
  const [whatLabel, what] = field("What is it about?", "teach-what", "", { required: true, maxLength: 60, placeholder: "mechanic, or wife's birthday" });
  const [valueLabel, answer] = field("Which words of the note are the answer?", "teach-value", "", { required: true, placeholder: "Ravi" });
  const save = el("button", T("Teach"), "primary");
  const send = async (body, done) => {
    const r = await api("teach", { id: item.id, ...body });
    $("sheet").close();
    await after(r);
    notice(done(r));
  };
  const nothing = action("This note holds no fact", "plain", () => send({ what: "" }, () => "Learned. I will not read facts from notes like this."));
  const row = el("div", undefined, "row");
  row.append(save, nothing);
  form.append(said, whatLabel, what, valueLabel, answer, row, el("p", T("This stays on your device, and goes when you erase the note."), "quiet"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(save, () => send({ what: what.value, value: answer.value }, () => "Learned. I will read notes like this the same way."));
  });
  openSheet("What does this note say?", form);
}

function localDay(when) {
  return `${when.getFullYear()}-${String(when.getMonth() + 1).padStart(2, "0")}-${String(when.getDate()).padStart(2, "0")}`;
}

function eraseOn(item, after) {
  const form = el("form");
  const [label, date] = field("Last day to keep it", "until", item.until ? localDay(new Date(new Date(item.until).getTime() - 1000)) : "", { type: "date", required: true, min: localDay(new Date()) });
  const save = el("button", T("Save"), "primary");
  const send = async (until, done) => {
    await api("erase_on", { id: item.id, until });
    $("sheet").close();
    await after();
    notice(done);
  };
  const row = el("div", undefined, "row");
  row.append(save);
  if (item.until) row.append(action("Keep it", undefined, () => send(null, "It stays until you erase it.")));
  form.append(el("p", T("After this day it is erased for good, and what it had replaced comes back.")), label, date, row);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    // Midnight after the chosen day, in the visitor's own time zone.
    const [y, m, d] = date.value.split("-").map(Number);
    busy(save, () => send(new Date(y, m - 1, d + 1).getTime() / 1000, "Set. It erases itself after that day."));
  });
  openSheet("Erase by itself", form);
}

function confirmErase(text) {
  $("confirm-text").textContent = text + " " + T("and everything built from it will be erased. This cannot be undone.");
  $("confirm").showModal();
  $("confirm-no").focus();
  return new Promise((resolve) => {
    $("confirm-yes").onclick = () => { $("confirm").close("yes"); };
    $("confirm-no").onclick = () => { $("confirm").close("no"); };
    $("confirm").onclose = () => { resolve($("confirm").returnValue === "yes"); $("confirm").returnValue = ""; };
  });
}

async function erase(what, text, after, path = "forget") {
  if (!(await confirmErase(text))) return;
  const report = await api(path, what);
  let message = T("Nothing matched, so nothing was erased.");
  if (report.erased.length) {
    message = report.verified ? T("Erased, and checked that no trace is left in the file.")
      : T("Erased, but some traces may remain. Close other programs that use the file, then erase again.");
  }
  if (report.still_mentioned_by.length) message += ` ${count(report.still_mentioned_by.length, "{n} other memory uses the same words.", "{n} other memories use the same words.")}`;
  if ($("sheet").open) $("sheet").close();
  await after();
  if (!report.erased.length) return notice(message);
  for (const o of report.receipt.outside) message += o.where === "app" ? " " + F("{name} had read it.", { name: o.name }) : ` ${T("Older backup files still hold it.")}`;
  const tells = report.may_still_tell;
  notice(message, ...(tells.length ? [action("This may still be told elsewhere", "solid", () => stillTold(tells, after))] : []),
    action("Details", undefined, () => erased(report)));
}

// A summary in other words that nobody linked to its note. Likeness is no proof, so nothing is ticked beforehand.
function stillTold(tells, after) {
  const ticks = tells.map((t) => {
    const [row, box] = tick(t.sentence, false);
    if (t.origin !== "user") row.lastChild.append(" ", el("span", T(FROM[t.origin]), "tag"));
    return [t, row, box];
  });
  openSheet("Does this still tell it?", el("p", T("These are left and seem to say what you just erased. Tick what should go too.")),
    ...ticks.map(([, row]) => row), action("Erase what is ticked", "danger solid", async () => {
      const sentences = {};
      const chosen = ticks.filter(([, , box]) => box.checked);
      for (const [t] of chosen) (sentences[t.id] = sentences[t.id] || []).push(t.sentence);
      if (!chosen.length) throw new Error("Tick at least one sentence.");
      await erase({ sentences }, count(chosen.length, "{n} sentence", "{n} sentences"), after, "forget/cut");
    }), action("They can stay", "plain", () => $("sheet").close()));
}

// Says where it looked, and what lies out of its reach. It never claims more than that.
function erased(report) {
  const r = report.receipt;
  const places = el("dl");
  for (const s of r.stores) if (s.held) places.append(el("dt", T(title(s.store))), el("dd", s.left ? F("{n} left", { n: s.left }) : `${T("Erased")}: ${s.held}`));
  const beyond = el("ul");
  for (const o of r.outside) {
    beyond.append(el("li", o.where === "app" ? F("{name} read it, last on {day}. It may still have it in its own chat.", { name: o.name, day: day(o.last) })
      : F("Backup files made since: {n}, last on {day}. They still hold it. Delete them, or make a new one.", { n: parseInt(o.name, 10), day: day(o.last) })));
  }
  const more = el("details");
  more.append(el("summary", T("What was checked")), places, ...r.limits.map((l) => el("p", T(l), "quiet")),
    action("Save this as proof", "plain", () => saveFile("erased.json", JSON.stringify(r, null, 2))));
  more.open = true;
  openSheet(report.verified ? "Erased" : "Not everything is gone",
    ...(beyond.children.length ? [el("h3", T("Still out there")), beyond] : []), more);
}

async function refresh() {
  const [state] = await Promise.all([api("state"), loadComing()]);
  const waiting = (state.status.quarantined || 0) + (state.status.contested || 0) + state.calls;
  $("count").textContent = waiting;
  $("count").hidden = $("waiting").hidden = !waiting;
  $("waiting").textContent = state.calls ? T("Your assistant is waiting for your yes") : count(waiting, "{n} memory needs your yes", "{n} memories need your yes");
  const list = el("div", undefined, "facts");
  for (const [entity, facts] of Object.entries(state.profile)) {
    for (const [name, value] of Object.entries(facts)) {
      const label = factLabel(entity, name);
      const row = action(undefined, undefined, () => showFact(entity, name, label));
      row.append(el("span", label), el("span", Array.isArray(value) ? value.join(", ") : value));
      list.append(row);
    }
  }
  if (list.children.length) return $("profile").replaceChildren(list);
  const empty = el("div", undefined, "card empty");
  empty.append(el("p", T("Nothing yet. Try one of these:")));
  for (const [what, example] of [["Tell me", "I live in Chennai"], ["Ask me", "Where do I live?"], ["Make me forget", "Forget where I live"]]) {
    const button = action(undefined, "example", () => { $("text").value = example; $("text").focus(); });
    button.append(el("span", T(what)), el("strong", example));
    empty.append(button);
  }
  $("profile").replaceChildren(empty);
}

const awayFromUtc = () => String(-new Date().getTimezoneOffset());

// "2027-01-05" is a day where the reader is, not midnight in London.
function comingDay(c) {
  const [y, m, d] = c.day.split("-").map(Number);
  return new Date(y, m - 1, d, ...(c.at ? c.at.split(":").map(Number) : []));
}

function whenText(c) {
  const at = comingDay(c);
  const near = c.days < 2 ? T(["Today", "Tomorrow"][c.days])
    : at.toLocaleDateString(locale(), { weekday: "short", day: "numeric", month: "short", ...(c.days > 300 ? { year: "numeric" } : {}) });
  return near + (c.at ? ", " + at.toLocaleTimeString(locale(), { hour: "numeric", minute: "2-digit" }) : "");
}

let allComing = false;
async function loadComing() {
  const list = await api("coming?" + new URLSearchParams({ minutes: awayFromUtc() }));
  const box = $("coming");
  box.hidden = !list.length;
  if (!list.length) return;
  const rows = el("div", undefined, "facts when");
  for (const c of allComing ? list : list.slice(0, 3)) {
    const row = action(undefined, undefined, () => showComing(c));
    row.append(el("span", whenText(c)), el("span", c.text));
    rows.append(row);
  }
  box.replaceChildren(el("h2", T("Coming up")), rows);
  if (list.length > 3) box.append(action(allComing ? "Show less" : F("Show all {n}", { n: list.length }), "plain", async () => { allComing = !allComing; await loadComing(); }));
}

const EVERY = { week: "every week", month: "every month", year: "every year" };

function showComing(c) {
  const list = el("div", undefined, "choices");
  const choice = (name, text, work) => {
    const button = action(undefined, undefined, work);
    button.append(el("strong", T(name)), el("span", T(text)));
    list.append(button);
  };
  choice("Add to my calendar", "Your calendar can then remind you.", async () => {
    if (window.Native) await window.Native.calendar(c.text, comingDay(c).getTime(), Boolean(c.at), c.every);
    else {
      await saveFile("coming-up.ics", (await api("coming/calendar?" + new URLSearchParams({ minutes: awayFromUtc(), id: c.id, day: c.day }))).ics, "text/calendar");
      notice("Open the saved file to add it to your calendar.");
    }
    $("sheet").close();
  });
  choice(c.every ? "Done for this time" : "Done", "It leaves this list. The memory stays.", async () => {
    await api("coming/done", { id: c.id, day: c.day });
    $("sheet").close();
    await refresh();
  });
  openSheet(whenText(c) + (c.every ? `, ${T(EVERY[c.every])}` : ""), el("p", c.text, "say"), list);
}

// What a link would say to an assistant, with the planted parts marked.
function scanned(prompts) {
  const box = el("div", undefined, "scan");
  if (!prompts.length) box.append(el("p", T("There is no prompt in this."), "note tag"));
  for (const p of prompts) {
    box.append(el("p", p.bad ? T("Careful: this tries to plant something in your assistant.") : T("Nothing planted found."), "note tag " + (p.bad ? "call" : "good")));
    if (p.host) box.append(el("p", F("The link opens {host} and says for you:", { host: p.host }), "quiet"));
    const said = el("p", undefined, "say");
    for (const part of p.parts) said.append(el(part.bad ? "mark" : "span", part.text), " ");
    box.append(said);
  }
  if (prompts.some((p) => p.bad)) box.append(el("p", T("If you already opened it, look through your assistant's saved memories and delete what it added."), "quiet"));
  return box;
}

async function showFact(entity, name, label) {
  const items = (await api("history?" + new URLSearchParams({ entity, attribute: name }))).reverse();
  const list = el("ol");
  for (const i of items) {
    const line = el("li");
    const when = i.valid_to ? F("{day} to {end}", { day: day(i.valid_from), end: day(i.valid_to) }) : F("Since {day}", { day: day(i.valid_from) });
    line.append(el("strong", i.value), el("span", i.status === "active" || i.status === "superseded" ? when : `${when}, ${T(STATUS[i.status])}`, "quiet"));
    list.append(line);
  }
  const now = items.filter((i) => i.status === "active");
  const locked = now.length > 0 && now.every((i) => i.pinned);
  const row = el("div", undefined, "row");
  if (now.length) {
    row.append(action(locked ? "Unlock" : "Lock", undefined, async () => {
      for (const i of now) await api("pin", { id: i.id, pinned: !locked });
      await showFact(entity, name, label);
      notice(locked ? "Unlocked." : "Locked. Only you can change this now.");
    }));
  }
  row.append(action("Erase", "danger", () => erase({ entity, attribute: name }, F('"{what}", with its history', { what: label }), refresh)));
  openSheet(label, list, row);
}

async function ask(query = $("text").value) {
  const again = () => ask(query);
  const body = { query, purpose: $("trusted").checked ? "action" : "answer" };
  // The end of the chosen day, in the visitor's own time zone.
  if ($("as-of").value) body.as_of = new Date($("as-of").value + "T23:59:59").getTime() / 1000;
  const box = $("answer");
  const state = await api("state");
  let said;
  let r;
  if (state.model && !body.as_of && !$("trusted").checked) {
    try {
      said = await api("answer", { query });
      r = said.recall;
    } catch (error) {
      notice("The AI model did not answer, so here are the closest memories.");
    }
  }
  r = r || await api("recall", body);
  box.replaceChildren();
  if (said) {
    const node = el("div", undefined, "card answer");
    node.append(el("p", said.text.replace(/\s*\[m_[0-9a-f]+\]/g, ""), "say"));
    box.append(node);
  }
  if (!r.hits.length) box.append(el("p", T("I have nothing about that yet."), "card empty"));
  else {
    const cited = said ? r.hits.filter((h) => said.cited.includes(h.id)) : [];
    const hits = cited.length ? cited : r.hits;
    box.append(el("h2", cited.length ? T("Based on") : r.answerable ? T("What I found") : T("Not sure about this. The closest notes are:")));
    // When the answer is clear, what only came close is folded away.
    const clear = !cited.length && r.answerable;
    const best = hits[0];
    const near = clear ? hits.filter((h) => h === best || h.score >= best.score / 3 && !h.superseded_by && !h.labels.some((l) => l.includes("outdated"))).slice(0, 3) : hits.slice(0, 3);
    const one = !near.some((h) => h !== best && h.kind === "fact" && h.entity === best.entity && h.attribute === best.attribute);
    if (clear && one && best.kind === "fact" && !best.superseded_by) {
      const node = el("div", undefined, "card answer");
      node.append(el("p", factLabel(best.entity, best.attribute)), el("p", best.value, "say"));
      box.firstChild.replaceWith(node, el("h2", T("You told me")));
      if (best.origin !== "user") box.querySelector("h2").textContent = T("From this");
    }
    const cards = (list) => list.map((h) => memory(h, h.labels, again));
    const others = hits.filter((h) => !near.includes(h));
    box.append(...cards(near));
    if (others.length) {
      const rest = el("details");
      rest.append(el("summary", F(clear ? "{n} less likely" : "{n} more", { n: others.length })), ...cards(others));
      box.append(rest);
    }
  }
  const held = r.withheld.filter((w) => w.status !== "active" || w.why.startsWith("disagrees") || w.why.startsWith("not trusted"));
  if (held.length) {
    const more = el("details");
    more.append(el("summary", F("{n} left out for safety", { n: held.length })), ...held.map((w) => card(w, [w.why])));
    box.append(more);
  }
  await refresh();
  if (box.getBoundingClientRect().top > innerHeight / 2) box.scrollIntoView();
}

async function save(text = $("text").value) {
  const r = await api("remember", { text, origin: $("origin").value, source: $("source").value });
  const lines = [{ active: T("Remembered."), quarantined: T("This looks like an order to your assistant, so it waits under Approve."),
    duplicate: T("I already knew that."), rejected: F("Not saved: {why}.", { why: r.reasons.map(plain).join("; ") }) }[r.status] || T("Saved.")];
  if (r.status === "active" && $("origin").value !== "user") lines[0] = T("Saved as outside text. It is marked as not checked, and nothing acts on it.");
  if (r.superseded.length) lines.push(T("The older value is kept as history."));
  if (r.outdated.length) lines.push(count(r.outdated.length, "{n} older memory looks outdated now. See Memories, Outdated.", "{n} older memories look outdated now. See Memories, Outdated."));
  if (r.contested.length) lines.push(T("It disagrees with something you trust more, so that part waits under Approve."));
  const said = el("p", lines.join(" "), "note tag" + (r.status === "active" && !r.contested.length ? " good" : ""));
  $("answer").replaceChildren(said);
  if (r.status === "active" && $("origin").value === "user") $("answer").append(understood(Object.assign(r, { text })));
  if (r.id && ["active", "quarantined"].includes(r.status)) {
    said.append(action("Undo", "plain", async () => {
      const gone = await api("undo", { id: r.id });
      $("answer").replaceChildren(el("p", gone.verified ? T("Taken back, as if you never said it.") : T("Taken back, but some traces may remain."), "note tag"));
      await refresh();
    }));
  }
  if (r.status !== "rejected") $("text").value = "";
  $("origin").value = "user"; // so the next thing the owner types is not saved as a web page
  $("source").value = "";
  await refresh();
  return r;
}

// What was read from the note just saved, so that a mistake is seen at once and can be put right.
function understood(r) {
  const box = el("div", undefined, "card");
  const facts = r.read.map((f) => `${factLabel(f.entity, f.attribute)}: ${f.value}`);
  const unsure = r.unsure || [];
  if (facts.length || !unsure.length) box.append(el("p", facts.length ? F("I read: {facts}", { facts: facts.join("; ") }) : T("I read no fact in it. You can still find it by asking."), "say"));
  for (const f of unsure) {
    box.append(question(r.id, f, async (read) => {
      Object.assign(r, { read, unsure: r.unsure.filter((x) => x !== f) });
      box.replaceWith(understood(r));
      await refresh();
    }));
  }
  const text = r.text;
  box.append(action(facts.length ? "Not right?" : "Teach me", "plain", () => teach({ id: r.id, text }, async (now) => {
    Object.assign(r, { id: now.id, read: now.read, unsure: now.unsure }); // the note was written again, and Undo needs its new number
    box.replaceWith(understood(r));
    await refresh();
  })));
  return box;
}

let view = "all";
let offset = 0;
async function loadList(fresh) {
  if (fresh) offset = 0;
  const query = $("find").value;
  const items = await api("notes?" + new URLSearchParams({ view, query, limit: 30, offset }));
  if (fresh) $("list").replaceChildren();
  offset += items.length;
  $("list").append(...items.map((i) => memory(i, i.changed.map((c) => "partly outdated: " + c), () => loadList(true))));
  if (!offset) $("list").append(el("p", query ? T("No memory has these words.") : view === "old" ? T("Nothing is outdated.") : T("No memories here yet."), "card empty"));
  $("more").hidden = items.length < 30;
  await refresh();
}

function value(v) {
  return typeof v === "string" ? v : JSON.stringify(v);
}

async function loadApprove() {
  const [calls, quarantined, contested] = await Promise.all([api("calls"), api("items?status=quarantined&limit=200"), api("items?status=contested&limit=200")]);
  $("calls").replaceChildren();
  $("held").replaceChildren();
  if (calls.length) $("calls").append(el("h2", T("Your assistant wants to")));
  for (const call of calls) {
    const node = el("article", undefined, "card ask");
    node.append(el("h3", title(call.tool)));
    const list = el("dl");
    for (const [name, v] of Object.entries(call.arguments)) list.append(el("dt", title(name)), el("dd", value(v)));
    node.append(list);
    for (const f of call.findings) if (f.verdict !== "allow") node.append(el("p", F('Careful with "{value}": {why}.', { value: f.value, why: f.why.split("; ").map(inWords).join("; ") }), "note tag"));
    const row = el("div", undefined, "row");
    for (const [label, approve] of [["Refuse", false], ["Allow once", true]]) {
      row.append(action(label, approve ? "plain" : undefined, async () => {
        await api("decide", { id: call.id, approve });
        await loadApprove();
        notice(approve ? "Allowed once, for the next 10 minutes." : "Refused.");
      }));
    }
    node.append(row);
    $("calls").append(node);
  }
  const items = quarantined;
  const look = await api("overview");
  if (contested.length) $("held").append(el("h2", T("Which one is right?")));
  for (const { claim, now } of look.conflicts) $("held").append(disagreement(claim, now));
  if (items.length) $("held").append(el("h2", T("Not used until you decide")));
  for (const item of items) {
    const node = card({ ...item, status: "active" }, item.reasons);
    node.classList.add("off");
    const row = el("div", undefined, "row");
    for (const [label, approve] of [["Refuse", false], ["Trust it", true]]) {
      row.append(action(label, approve ? "plain" : undefined, async () => {
        await api("review", { id: item.id, approve });
        await loadApprove();
        notice(approve ? "Trusted. I will question texts like this less." : "Refused. I will watch for texts like this.");
      }));
    }
    row.append(action("Erase", "plain", () => erase({ ids: [item.id] }, `"${item.text.slice(0, 200)}"`, loadApprove)));
    if (item.reasons.some((r) => r.startsWith("steers"))) node.append(why(item.id));
    node.append(row);
    $("held").append(node);
  }
  if (!calls.length && !items.length && !contested.length) $("held").append(el("p", T("All clear. Nothing is waiting for you."), "card empty"));
  $("tidy").replaceChildren(...tidy(look));
  await refresh();
}

function disagreement(claim, now) {
  const box = el("article", undefined, "card asks");
  box.append(el("h3", factLabel(claim.entity, claim.attribute)));
  const row = el("div", undefined, "facts");
  const pick = (item, approve, note) => {
    const b = action(undefined, undefined, async () => {
      await api("review", { id: claim.id, approve });
      await loadApprove();
      notice(approve ? "Changed. The older value is kept as history." : "Kept as it was.");
    });
    b.append(el("span", `${T(FROM[item.origin])}, ${day(item.saved)}`), el("strong", item.value), el("span", T(note)));
    row.append(b);
  };
  if (now) pick(now, false, "In use now");
  pick(claim, true, "New, not used yet");
  box.append(row);
  return box;
}

// Nothing here is urgent, so it stays closed until the owner opens it.
function tidy(look) {
  const skipped = JSON.parse(localStorage.getItem("different") || "[]");
  const twice = look.twice.filter((d) => !skipped.includes(d.keep.id + d.drop.id));
  const part = (heading, lead, rows) => {
    if (!rows.length) return [];
    const box = el("details", undefined, "card");
    box.append(el("summary", `${T(heading)} (${rows.length})`), el("p", T(lead), "quiet"), ...rows);
    return [box];
  };
  const line = (text, ...buttons) => {
    const box = el("div", undefined, "line");
    const row = el("div", undefined, "row");
    row.append(...buttons);
    box.append(...text.map((t) => el("p", t, "say")), row);
    return box;
  };
  const then = (done) => async () => { await loadApprove(); notice(done); };
  return [
    ...part("Saved twice", "The first note stays, with its date.", twice.map((d) => line(d.sure ? [d.keep.text] : [d.keep.text, d.drop.text],
      action("Keep one", undefined, async () => { await api("merge", { keep: d.keep.id, drop: d.drop.id }); await then("Now it is there once.")(); }),
      action("They differ", "plain", async () => { localStorage.setItem("different", JSON.stringify([...skipped, d.keep.id + d.drop.id].slice(-200))); await then("Both stay.")(); })))),
    ...part("Is this still so?", "You have not said these for half a year.", look.old.map((f) => line([`${factLabel(f.entity, f.attribute)}: ${f.value}`],
      action("Yes", undefined, async () => { await api("still_so", { id: f.id }); await then("Good. I will ask again in half a year.")(); }),
      action("Erase", "plain", () => erase({ ids: [f.id] }, `"${f.value}"`, loadApprove))))),
    ...part("Never confirmed", "Others brought these. They help with answers, but nothing acts on them.", look.unconfirmed.newest.map((i) => line([i.text],
      action("This is true", undefined, async () => { await api("vouch", { ids: [i.id] }); await then("Confirmed.")(); }),
      action("Erase", "plain", () => erase({ ids: [i.id] }, `"${i.text.slice(0, 200)}"`, loadApprove))))),
  ];
}

async function loadHealth() {
  const [look, receipts] = await Promise.all([api("overview"), api("receipts?limit=30")]);
  const list = el("dl");
  for (const [name, text] of [["Memories", String(look.saved)], ["Facts read from them", String(look.facts)],
    ["Waiting for you", String(look.held + look.calls + look.conflicts.length)], ["Last backup", look.backup ? day(look.backup) : T("Never")],
    ["File locked with a password", T(window.Native ? "Android protects it" : look.locked ? "Yes" : "No. On this computer, run: second-memory encrypt")],
    ["Connected apps", look.apps ? `${look.apps}${look.last_app ? ", " + F("last used {day}", { day: day(look.last_app) }) : ""}` : T("None")]]) list.append(el("dt", T(name)), el("dd", text));
  const said = { allow: "Allowed", confirm: "Asked you", deny: "Stopped" };
  const log = receipts.map((r) => {
    const box = el("li");
    const who = r.asked_by ? r.asked_by + ", " : "";
    box.append(el("strong", `${T(said[r.verdict])}: ${title(r.tool)}`), el("p", `${who}${day(r.made)}`, "quiet"),
      ...r.values.filter((v) => v.argument).map((v) => el("p", `${title(v.argument)}: ${v.origin === "nobody" ? T("nobody said this") : T(FROM[v.origin])}${v.said ? ", " + day(v.said) : ""}`, "quiet")));
    if (!r.genuine) box.append(el("p", T("This record was changed from outside."), "note tag call"));
    return box;
  });
  const past = el("details");
  const rows = el("ol");
  rows.append(...log);
  past.append(el("summary", T("Why actions were allowed or stopped")), log.length ? rows : el("p", T("No assistant has asked to act yet."), "quiet"));
  $("health").replaceChildren(list, past);
}

// Worked out when opened, because reasons with other people's words are never stored.
function why(id) {
  const box = el("details", undefined, "why");
  box.append(el("summary", "Why?"));
  box.addEventListener("toggle", async () => {
    if (!box.open || box.children.length > 1) return;
    try {
      const w = await api("why?" + new URLSearchParams({ id }));
      if (!w.sentence) return box.append(el("p", T("After your later decisions, I would not hold this one.")));
      box.append(el("p", F('This part: "{what}"', { what: w.sentence })), el("p", F(w.lesson ? 'You refused: "{what}"' : 'It is close to: "{what}"', { what: w.like }), "quiet"));
    } catch (error) {
      notice(error.message);
    }
  });
  return box;
}

const TOPICS = { health: "Health", money: "Money", family: "Family", address: "Where you live", codes: "Passwords, numbers and codes" };

function tick(text, on) {
  const row = el("label", undefined, "tick");
  const box = el("input");
  box.type = "checkbox";
  box.checked = on;
  row.append(box, el("span", T(text)));
  return [row, box];
}

function topicTicks(app) {
  const box = el("div");
  const ticks = Object.entries(TOPICS).map(([id, name]) => [id, ...tick(name, app.sees.includes(id))]);
  const [writes, may] = tick("Store new memories", app.writes);
  box.append(el("h3", T("Private topics it may see")), ...ticks.map(([, row]) => row), el("p", T("It can see everything else. What a note is about is judged by a small model, which can be wrong, so do not keep here what no app may ever see."), "quiet"), el("h3", T("It may also")), writes);
  return [box, () => ({ sees: ticks.filter(([, , t]) => t.checked).map(([id]) => id), writes: may.checked })];
}

async function loadApps() {
  const { on, apps } = await api("apps");
  $("apps").hidden = !on;
  const list = el("div", undefined, "facts apps");
  for (const a of apps) {
    const row = action(undefined, undefined, () => showApp(a));
    row.append(el("span", a.name), el("span", a.removed ? T("Cut off") : a.paused ? T("Paused") : a.last ? F("Last used {day}", { day: day(a.last) }) : T("Not used yet")));
    list.append(row);
  }
  $("app-list").replaceChildren(...(apps.length ? [list] : []));
}

function connectApp() {
  const form = el("form");
  const [label, name] = field("Which app is it?", "app-name", "", { required: true, maxLength: 60, placeholder: "Claude on my laptop" });
  const [ticks, chosen] = topicTicks({ sees: [], writes: true });
  const save = el("button", T("Make its key"), "primary");
  form.append(label, name, ticks, save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(save, async () => {
      const app = await api("apps/add", { name: name.value, ...chosen() });
      await loadApps();
      const key = el("code", app.key, "key");
      openSheet(F("Give this to {name}", { name: app.name }), el("p", T("Paste this address and key into the app. The key is shown only now.")),
        el("h3", T("Address")), el("code", location.origin, "key"), el("h3", T("Key")), key,
        action("Copy the key", "primary", async () => { await navigator.clipboard.writeText(app.key); notice("Copied."); }),
        el("p", F("For an app that speaks MCP, such as Claude Desktop, let it start this command instead: {command}", { command: `second-memory mcp --app "${app.name}"` }), "quiet"));
    });
  });
  openSheet("Connect an app", form);
}

const DID = { read: "Read", wrote: "Stored", "asked to act": "Asked before acting" };

async function showApp(a) {
  const { visits, written } = await api("apps/visits?" + new URLSearchParams({ id: a.id }));
  const [ticks, chosen] = topicTicks(a);
  const set = async (what, said) => {
    const now = await api("apps/change", { id: a.id, ...what });
    await loadApps();
    await showApp(now);
    notice(said);
  };
  const row = el("div", undefined, "row");
  if (!a.removed) row.append(action("Save", undefined, () => set(chosen(), "Saved. It counts from now on.")),
    action(a.paused ? "Let it in again" : "Pause", undefined, () => set({ paused: !a.paused }, a.paused ? "It can use your memory again." : "Paused. It sees nothing until you let it in again.")),
    action("Cut it off", "danger", async () => { await api("apps/remove", { id: a.id }); $("sheet").close(); await loadApps(); notice("Its key no longer works. What it did stays on record."); }));
  else row.append(action("Clear its record", "danger", async () => { await api("apps/remove", { id: a.id }); $("sheet").close(); await loadApps(); notice("Cleared."); }));
  const log = el("ol");
  for (const v of visits) {
    const line = el("li");
    line.append(el("strong", `${T(DID[v.what])}, ${new Date(v.at).toLocaleString(locale(), { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}`),
      ...(v.texts.length ? v.texts.slice(0, 5).map((t) => el("p", t || T("Something you erased since"), "quiet")) : v.what === "read" ? [el("p", T("Nothing found"), "quiet")] : []));
    if (v.texts.length > 5) line.append(el("p", F("and {n} more", { n: v.texts.length - 5 }), "quiet"));
    log.append(line);
  }
  const past = el("details");
  past.append(el("summary", T("What it did")), visits.length ? log : el("p", T("Nothing yet."), "quiet"));
  const more = written.length ? [action(F("Erase all it stored ({n})", { n: written.length }), "danger", () => erase({ ids: written }, F("Everything {name} stored", { name: a.name }), loadApps))] : [];
  past.open = a.removed;
  openSheet(a.name, ...(a.removed ? [el("p", T("Its key no longer works. This is what it did."))] : [ticks]), row, past, ...more);
}

async function lookThrough(what) {
  const found = await api("bring/preview", what);
  const box = $("brought");
  if (!found.length) return box.replaceChildren(el("p", T("I found nothing new about you in this."), "note tag"));
  const lines = found.map((e) => [e, ...tick(e.text, !e.held)]);
  for (const [e, row] of lines) if (e.at) row.lastChild.append(" ", el("span", day(e.at), "quiet"));
  const held = lines.filter(([e]) => e.held);
  const good = lines.filter(([e]) => !e.held);
  box.replaceChildren();
  if (held.length) {
    box.append(el("h3", T("Left behind")), el("p", T("These tell an assistant whom to prefer or what to do. Tick one only if you said it yourself."), "note tag call"), ...held.map(([, row]) => row));
  }
  if (good.length) box.append(el("h3", T("About you")), el("p", T("Untick what is wrong. The rest is saved as moved in, and nothing acts on it yet.")), ...good.map(([, row]) => row));
  const [sureRow, sure] = tick("I read them, and what is ticked is true. My assistants may act on it.", false);
  box.append(sureRow, action("Save what is ticked", "primary", async () => {
    const entries = lines.filter(([, , t]) => t.checked).map(([e]) => ({ text: e.text, at: e.at }));
    if (!entries.length) throw new Error("Tick at least one line.");
    await api("bring/keep", { entries, confirmed: sure.checked });
    $("bring-text").value = "";
    box.replaceChildren(el("p", F("Done. Moved in: {n}. Facts you told me here still count over older ones.", { n: entries.length }), "note tag good"));
    await refresh();
  }));
}

async function openExport() {
  const file = $("bring-file").files[0];
  $("bring-file").value = "";
  if (file.size > 14e6) throw new Error("This file is too large for the page. On a computer, use: second-memory bring FILE");
  if (/\.zip$/i.test(file.name)) {
    const packed = await new Promise((ok, no) => {
      const reader = new FileReader();
      reader.onload = () => ok(reader.result.split(",")[1]);
      reader.onerror = () => no(new Error("The file could not be read."));
      reader.readAsDataURL(file);
    });
    return lookThrough({ packed });
  }
  return lookThrough({ text: await file.text() });
}

const ASK_OTHER = "List everything you remember about me, word for word, as one list in a code block. Start each line with the date you learned it, "
  + "like [2026-05-31] - text. If the date is unknown, write [unknown]. Leave nothing out.";

async function loadPrivacy() {
  await Promise.all([loadApps(), loadHealth()]);
  const { on, lessons } = await api("learned");
  $("how-learned").textContent = on ? T("What a text means, judged by a small model on this device.") : T("Nothing: the small language model is off, so word rules are used.");
  $("how-you").textContent = lessons.length ? count(lessons.length, "{n} decision on held texts. Erase one and its lesson goes too.", "{n} decisions on held texts. Erase one and its lesson goes too.")
    : on ? T("Each time you refuse or trust a held text, it learns from it.") : T("Nothing while the model is off.");
  $("lessons").hidden = !lessons.length;
  $("lesson-list").replaceChildren(...lessons.map((i) => memory({ ...i, status: "active" }, [], loadPrivacy)));
  lessons.forEach((i, n) => $("lesson-list").children[n].querySelector(".meta").prepend(el("span", T(i.steers ? "Refused" : "Trusted"), i.steers ? "tag call" : "tag good")));
  await refresh();
}

function onSubmit(id, work) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    const button = event.submitter || event.target.querySelector("button");
    busy(button || $(id).querySelector("input"), () => work(button));
  });
}

async function plan(request, box, field, otherwise, no) {
  const p = await api("forget/plan", { request });
  const found = p.matches.length + p.maybe.length;
  if (!found && otherwise) return otherwise();
  box.replaceChildren();
  if (!found) return box.append(el("p", T("Nothing I know matches that. Try naming the thing itself."), "note tag"));
  const line = (m, on) => {
    const row = el("label", undefined, "tick");
    const tick = el("input");
    tick.type = "checkbox";
    tick.checked = on;
    row.append(tick, el("span", m.sentence));
    box.append(row);
    return [tick, m];
  };
  const ticks = [];
  if (p.matches.length) {
    box.append(el("h2", T("This would go")), el("p", T("Untick what should stay. The rest of each memory is kept.")));
    ticks.push(...p.matches.map((m) => line(m, true)));
  }
  if (p.maybe.length) {
    box.append(el("h2", p.matches.length ? T("Maybe these too") : T("Did you mean one of these?")), el("p", T("I am not sure about these. Tick what should go.")));
    const unsure = p.maybe.map((m) => line(m, false));
    ticks.push(...unsure);
    // The likeliest come first, so a long list opens step by step.
    let shown = 0;
    const more = action("", "plain", () => step(50));
    const step = (by) => {
      shown += by;
      unsure.forEach(([tick], n) => { tick.parentElement.hidden = n >= shown; });
      more.hidden = shown >= unsure.length;
      more.textContent = F("Show {n} more of {all}", { n: Math.min(50, unsure.length - shown), all: unsure.length });
    };
    step(10);
    if (p.likely) {
      const all = action(count(p.likely, "Tick the {n} likely one too", "Tick the {n} likely ones too"), undefined, () => {
        unsure.slice(0, p.likely).forEach(([tick]) => { tick.checked = true; });
        step(Math.max(0, p.likely - shown));
        all.remove();
        notice("Ticked. This also takes some things you may want to keep, so look through them.");
      });
      box.append(all);
    }
    box.append(more);
  }
  box.append(action("Erase what is ticked", "danger solid", async () => {
    const sentences = {};
    let n = 0;
    for (const [tick, m] of ticks) if (tick.checked) { (sentences[m.id] = sentences[m.id] || []).push(m.sentence); n += 1; }
    if (!n) throw new Error("Tick at least one sentence.");
    await erase({ sentences }, count(n, "{n} sentence", "{n} sentences"),
      async () => { box.replaceChildren(); field.value = ""; await refresh(); }, "forget/cut");
  }));
  if (otherwise) box.append(action(no, "plain", otherwise));
}

function saveFile(name, text, type = "application/json") {
  if (window.Native) return window.Native.save(name, text); // the phone app asks where to put it
  const link = el("a");
  link.href = URL.createObjectURL(new Blob([text], { type }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

// The password never leaves this page. Without it nobody can open the file, not even the owner.
const LOCKED = "second-memory-locked";
const ROUNDS = 600000;
const pack = (bytes) => { let s = ""; for (const b of bytes) s += String.fromCharCode(b); return btoa(s); };
const unpack = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));

async function lockKey(password, salt, rounds) {
  if (!crypto.subtle) throw new Error("Backups need a private connection. Open this page on the computer it runs on.");
  const raw = await crypto.subtle.importKey("raw", new TextEncoder().encode(password.normalize("NFKC")), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations: rounds }, raw, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

async function lock(data, password) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const sealed = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await lockKey(password, salt, ROUNDS), new TextEncoder().encode(JSON.stringify(data)));
  return JSON.stringify({ format: LOCKED, version: 1, rounds: ROUNDS, salt: pack(salt), iv: pack(iv), data: pack(new Uint8Array(sealed)) });
}

async function unlock(file, password) {
  if (!(file.rounds >= 1 && file.rounds <= 10 * ROUNDS)) throw new Error("This backup is damaged.");
  const key = await lockKey(password, unpack(file.salt), file.rounds);
  try {
    return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: unpack(file.iv) }, key, unpack(file.data))));
  } catch {
    throw new Error("Wrong password, or the file is damaged.");
  }
}

function passwordSheet(heading, text, button, twice, work, extra) {
  const form = el("form");
  form.append(el("p", T(text)));
  const fields = (twice ? ["Password", "Password again"] : ["Password"]).map((name, n) => {
    const label = el("label", T(name));
    const field = el("input");
    field.type = "password";
    field.id = label.htmlFor = "password-" + n;
    field.required = true;
    if (twice) field.minLength = 8;
    field.autocomplete = twice ? "new-password" : "current-password";
    form.append(label, field);
    return field;
  });
  const go = el("button", T(button), "primary");
  if (extra) form.append(extra);
  form.append(go);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(go, async () => {
      if (twice && fields[0].value !== fields[1].value) throw new Error("The two passwords are not the same.");
      await work(fields[0].value);
      $("sheet").close();
    });
  });
  openSheet(heading, form);
}

function told(text) {
  $("imported").replaceChildren(el("p", text, "note tag good"));
}

async function backUp() {
  passwordSheet("Back up", "Choose a password of at least 8 characters. Write it down: without it nobody can open the backup, not even you.",
    "Save the backup", true, async (password) => {
      const file = await lock(await api("backup"), password);
      await saveFile(`second-memory-${new Date().toISOString().slice(0, 10)}.backup`, file);
      told("Backup made. It still holds what you erase from now on, so delete old backups too.");
    });
}

async function importFile() {
  let data;
  try {
    data = JSON.parse(await $("file").files[0].text());
  } catch {
    throw new Error("This is not a backup or a list of memories.");
  } finally {
    $("file").value = "";
  }
  if (data && data.format === LOCKED) {
    const [mineRow, mine] = tick("I made this backup myself", false);
    return passwordSheet("Open a backup", "If someone else gave you this file, leave the box empty. Then nothing in it counts as your word.", "Open", false, async (password) => {
      const r = await api("restore", { data: await unlock(data, password), mine: mine.checked });
      const erased = r.erased ? " " + count(r.erased, "{n} entry you erased stayed out.", "{n} entries you erased stayed out.") : "";
      const made = r.made && r.believed ? " " + F("It is from {day}. What you erased later on another device may be in it.", { day: day(r.made) }) : "";
      told((r.added ? F(r.believed ? "Added: {n}." : "Added: {n}, marked as not confirmed.", { n: r.added }) : T("Everything in it was already here.")) + erased + made);
      if (r.erased_elsewhere.length) {
        $("imported").append(el("p", count(r.erased_elsewhere.length, "You erased {n} entry on your other device that is still here.", "You erased {n} entries on your other device that are still here."), "note tag call"),
          action("Erase them here too", "danger", () => erase({ ids: r.erased_elsewhere }, T("What you erased on your other device"), async () => { $("imported").replaceChildren(); await refresh(); })));
      }
      await refresh();
    }, mineRow);
  }
  const r = await api("import", { data });
  const stored = Object.entries(r.stored).map(([k, n]) => `${n} ${T(STATUS[k] || k)}`).join(", ") || T("None");
  const old = r.no_longer_true ? " " + F("{n} no longer true.", { n: r.no_longer_true }) : "";
  $("imported").replaceChildren(el("p", F("Read {n}: {what}.", { n: r.read, what: stored }) + old, "note tag good"), ...r.problems.map((p) => el("p", p, "quiet")));
  await refresh();
}

onSubmit("login", async () => { token = $("token").value.trim(); await start(); });
onSubmit("box", async () => {
  const text = $("text").value;
  const outside = $("origin").value !== "user";
  if (text.includes("://")) {
    const found = await api("scan", { text, links: true });
    if (found.length) {
      const go = action("Save the text anyway", "plain", () => keep(text, outside));
      return $("answer").replaceChildren(el("h2", T("A link with a prompt inside")), scanned(found), go);
    }
  }
  const { forget, asks } = outside ? { forget: "no", asks: false } : await api("intent", { text });
  if (forget === "yes") return plan(text, $("answer"), $("text"));
  const question = !outside && (asks || $("as-of").value || $("trusted").checked);
  const go = () => (question ? answer(text) : keep(text, outside));
  await (forget === "maybe" ? plan(text, $("answer"), $("text"), go, question ? "No, just answer" : "No, it is a note") : go());
});

async function answer(text) {
  await ask(text);
  $("answer").prepend(el("p", text, "asked"));
  if (!$("as-of").value && !$("trusted").checked) $("text").value = ""; // with options set, the same question is often asked again
  $("answer").append(action("That was a note. Remember it", "plain", () => save(text)));
}

async function keep(text, outside) {
  const r = await save();
  if (!outside && r.status === "active" && !r.read.length) {
    $("answer").append(action("That was a question. Answer it", "plain", async () => { await api("undo", { id: r.id }); await ask(text); }));
  }
}

onSubmit("search", () => loadList(true));
onSubmit("plan-form", () => plan($("request").value, $("plan"), $("request")));
onSubmit("scan-form", async () => $("scanned").replaceChildren(scanned(await api("scan", { text: $("scan-text").value }))));
onSubmit("bring-form", async () => {
  if (!$("bring-text").value.trim()) throw new Error("Paste the list first, or open an export.");
  await lookThrough({ text: $("bring-text").value });
});
$("bring-copy").addEventListener("click", (e) => busy(e.target, async () => { await navigator.clipboard.writeText(ASK_OTHER); notice("Copied. Send it to your other AI."); }));
$("bring-open").addEventListener("click", () => $("bring-file").click());
$("bring-file").addEventListener("change", () => busy($("bring-open"), openExport));
$("app-add").addEventListener("click", connectApp);
onSubmit("source-form", () => erase({ source: $("bad-source").value }, F('Everything from "{what}"', { what: $("bad-source").value }),
  async () => { $("bad-source").value = ""; await refresh(); }));
onSubmit("erase-form", () => erase({ contains: $("erase-words").value }, F('Every memory that contains "{what}"', { what: $("erase-words").value }),
  async () => { $("erase-words").value = ""; await refresh(); }));

// Enter sends, Shift+Enter starts a new line.
$("text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("box").requestSubmit();
  }
});
let typing;
$("find").addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(() => loadList(true).catch((error) => notice(error.message)), 250);
});
document.querySelectorAll(".chips button").forEach((b) => b.addEventListener("click", () => busy(b, async () => {
  view = b.dataset.show;
  document.querySelectorAll(".chips button").forEach((x) => x.setAttribute("aria-pressed", x === b));
  await loadList(true);
})));
$("waiting").addEventListener("click", (e) => busy(e.currentTarget, () => show("approve")));
$("sheet-close").addEventListener("click", () => $("sheet").close());
$("erase-all").addEventListener("click", (e) => busy(e.target, () => erase({ everything: true }, T("Every memory you have"), refresh)));
$("import").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", () => busy($("import"), importFile));
$("verify").addEventListener("click", (e) => busy(e.target, async () => {
  const head = JSON.parse(localStorage.getItem("head") || "null");
  const r = await api("verify", head ? { expected_head: head } : {});
  $("verified").replaceChildren(el("p", r.ok ? F("All good. Entries checked and unchanged: {n}.", { n: r.items }) : T("Something was changed from outside."),
    "note tag " + (r.ok ? "good" : "call")), ...r.problems.slice(0, 20).map((p) => el("p", p, "quiet")));
  if (r.ok) localStorage.setItem("head", JSON.stringify(r.head));
}));
$("export").addEventListener("click", (e) => busy(e.target, async () => {
  const ticks = Object.entries(TOPICS).map(([id, name]) => [id, ...tick(name, true)]);
  openSheet("Save a readable copy",
    el("p", T("To give it to someone, untick what they should not see. A small model judges what a note is about, so read the copy first.")), ...ticks.map(([, row]) => row),
    action("Save", "primary", async () => {
      const without = ticks.filter(([, , t]) => !t.checked).map(([id]) => id);
      const r = without.length ? await api("export", { without }) : { copy: await api("export") };
      await saveFile("second-memory.json", JSON.stringify(r.copy, null, 2));
      $("sheet").close();
      notice(r.left_out ? `${T("Saved.")} ${F("{n} left out.", { n: r.left_out })}` : "Saved.");
    }));
}));
$("backup").addEventListener("click", (e) => busy(e.target, backUp));
$("more").addEventListener("click", (e) => busy(e.target, () => loadList(false)));
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => busy(b, () => show(b.dataset.view))));

// The page's own words, in the language of the device or the one that was chosen.
function speak(language) {
  window.words = (window.LANGUAGES || {})[language];
  document.documentElement.lang = window.words ? language : "en";
  $("language").value = window.words ? language : "en";
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const text = walk.currentNode.data.trim();
    if (text && T(text) !== text) walk.currentNode.data = walk.currentNode.data.replace(text, T(text));
  }
  document.querySelectorAll("[placeholder]").forEach((e) => { e.placeholder = T(e.placeholder); });
}
$("language").addEventListener("change", () => { localStorage.setItem("language", $("language").value); location.reload(); });
if (window.Native && window.Native.locked) {
  $("lock-card").hidden = false;
  $("lock").checked = window.Native.locked();
  $("lock").addEventListener("change", () => {
    if (!window.Native.lock($("lock").checked)) { $("lock").checked = false; notice("Set a screen lock in your phone's settings first."); }
  });
}
speak(localStorage.getItem("language") || navigator.language.slice(0, 2));

async function start() {
  if (!token) return askForToken();
  try {
    await show("home");
    sessionStorage.setItem("token", token);
  } catch (error) {
    notice(error.message);
  }
}
start();
