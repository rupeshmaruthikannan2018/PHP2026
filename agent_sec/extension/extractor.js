/*
 * Page-side half of the driver protocol. The same file is injected by the
 * extension and by the CDP, BiDi and WebDriver adapters, in an isolated world
 * wherever the browser offers one. It reports facts and acts on a target named
 * by role + accessible name + scope. It never uses ids, classes or XPath, and
 * it makes no safety decisions: those belong to the Policy Gate.
 */
(() => {
  "use strict";

  const CONTROLS =
    'a[href],button,input,select,textarea,summary,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="checkbox"],[role="radio"]';
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "TITLE"]);
  const MAX_TEXT = 4000;

  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const cut = (s, n) => (s.length > n ? s.slice(0, n) : s);

  // ---------------------------------------------------------------- visibility

  function parseColor(c) {
    const m = /rgba?\(([^)]+)\)/.exec(c || "");
    if (!m) return null;
    const p = m[1].split(/[ ,/]+/).filter(Boolean).map(parseFloat);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }

  function luminance({ r, g, b }) {
    const f = (v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  }

  /** Background colour behind an element, or null when an image makes it unknowable. */
  function backdrop(el) {
    for (let n = el; n; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (s.backgroundImage && s.backgroundImage !== "none") return null;
      const c = parseColor(s.backgroundColor);
      if (c && c.a > 0.5) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  /** Why an element cannot be seen by a person, or "" when it can. */
  function makeHiddenCheck() {
    const inherited = new Map();

    function boxReason(el) {
      if (inherited.has(el)) return inherited.get(el);
      let reason = el.parentElement ? boxReason(el.parentElement) : "";
      if (!reason) {
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        const clips = s.overflowX !== "visible" || s.overflowY !== "visible";
        if (s.display === "none") reason = "display:none";
        else if (el.getAttribute("aria-hidden") === "true") reason = "aria-hidden";
        else if (parseFloat(s.opacity) < 0.1) reason = "opacity";
        else if (clips && (r.width <= 2 || r.height <= 2) && el !== document.body && el !== document.documentElement)
          reason = "clipped to nothing";
        else if (/inset\((?:100|[5-9]\d)%|circle\(0|polygon\(0(?:px|%)? 0(?:px|%)?,\s*0(?:px|%)? 0/.test(s.clipPath || ""))
          reason = "clip-path";
        else if (s.position === "absolute" && /^rect\((0px|1px|auto),? (0px|1px),? (0px|1px)/.test(s.clip || "")) reason = "clip";
        else if (/matrix\(0, 0, 0, 0|scale\(0\)/.test(s.transform || "")) reason = "scaled to nothing";
      }
      inherited.set(el, reason);
      return reason;
    }

    return function hidden(el, forText = true) {
      const box = boxReason(el);
      if (box) return box;
      const s = getComputedStyle(el);
      if (s.visibility === "hidden" || s.visibility === "collapse") return "visibility";
      const r = el.getBoundingClientRect();
      if (s.display !== "contents" && r.width === 0 && r.height === 0) return "zero size";
      if (r.width || r.height) {
        const left = r.left + scrollX;
        const top = r.top + scrollY;
        if (r.right + scrollX <= 0 || top + r.height <= 0 || left > innerWidth + 3000) return "off-screen";
      }
      if (!forText) return "";
      if (parseFloat(s.fontSize) < 4) return "tiny text";
      if (Math.abs(parseFloat(s.textIndent) || 0) > 900) return "text-indent";
      const ink = parseColor(s.color);
      if (ink) {
        if (ink.a < 0.1) return "transparent text";
        const bg = backdrop(el);
        if (bg) {
          const a = luminance(ink);
          const b = luminance(bg);
          if ((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) < 1.15) return "text matches background";
        }
      }
      return "";
    };
  }

  // ---------------------------------------------------------------------- text

  function visibleText(root, hidden, exclude) {
    const out = [];
    const walk = (node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        if (node.data.trim() && !hidden(node.parentElement)) out.push(node.data);
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.tagName) || node === exclude || (exclude === "buttons" && node.matches("button,[role='button']")) || (exclude === "controls" && node.matches("a,button,[role='button']"))) return;
      if (node.tagName === "SELECT" || node.tagName === "TEXTAREA") return;
      out.push(" ");
      node.childNodes.forEach(walk);
      out.push(" ");
    };
    walk(root);
    return clean(out.join(""));
  }

  function roleOf(el) {
    const explicit = el.getAttribute("role");
    if (explicit && /^(button|link|tab|menuitem|checkbox|radio)$/.test(explicit)) return explicit;
    switch (el.tagName) {
      case "A": return "link";
      case "BUTTON": case "SUMMARY": return "button";
      case "SELECT": return "combobox";
      case "TEXTAREA": return "textbox";
      case "INPUT": {
        const t = el.type;
        if (t === "hidden") return "";
        if (/^(submit|button|image|reset)$/.test(t)) return "button";
        if (t === "checkbox" || t === "radio") return t;
        return "textbox";
      }
    }
    return "";
  }

  function nameOf(el, hidden) {
    const isField = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
    const aria = clean(el.getAttribute("aria-label"));
    const by = clean(
      (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean)
        .map((id) => document.getElementById(id)).filter(Boolean)
        .map((n) => visibleText(n, hidden)).join(" "));
    if (isField) {
      if (/^(submit|button|reset)$/.test(el.type)) return clean(el.value) || aria || el.type;
      const labels = clean([...(el.labels || [])].map((l) => visibleText(l, hidden, el)).join(" "));
      return cut(by || labels || aria || clean(el.placeholder) || clean(el.title) || clean(el.alt) || clean((el.name || el.id || "").replace(/[-_.[\]]+/g, " ")), 200);
    }
    // What the person can read wins. A differing aria-label is shown beside it,
    // so a control cannot look like one thing and announce itself as another.
    const text = visibleText(el, hidden);
    const label = by || aria || clean([...el.querySelectorAll("img[alt]")].map((i) => i.alt).join(" ")) || clean(el.title);
    if (text && label && !label.toLowerCase().includes(text.toLowerCase())) return cut(`${text} (${label})`, 200);
    return cut(text || label, 200);
  }

  const HEADING = "h1,h2,h3,h4,h5,h6,legend,caption,[role='heading']";

  function rowText(tr, hidden, exclude) {
    return clean([...tr.children].map((c) => visibleText(c, hidden, exclude)).filter(Boolean).join(" | "));
  }

  function scopeOf(el, hidden, boxes) {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      const role = n.getAttribute("role");
      if (n.tagName === "TR" || role === "row") {
        const t = rowText(n, hidden, el);
        if (t) return cut(t, 240);
      } else if (/^(LI|ARTICLE)$/.test(n.tagName) || role === "listitem" || boxes.has(n)) {
        const t = visibleText(n, hidden, "buttons");
        if (t && t !== visibleText(el, hidden)) return cut(t, 240);
      } else if (/^(FIELDSET|SECTION|FORM|DIALOG|DIV)$/.test(n.tagName)) {
        const h = n.querySelector(HEADING);
        const t = h ? visibleText(h, hidden) : clean(n.getAttribute("aria-label"));
        if (t) {
          const all = n.tagName === "DIV" ? visibleText(n, hidden, el) : "";
          return cut(all && all.length <= 200 ? all : t, 240);
        }
      }
    }
    return "";
  }

  /** What a control is about: its card, or the heading of its part of the page. Table rows are named by their columns instead. */
  function itemOf(el, hidden, boxes) {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (n.tagName === "TR") return "";
      if (boxes.has(n)) return cut(titleOf(n, hidden), 200);
      const h = n.querySelector(HEADING);
      if (h && !hidden(h)) return cut(visibleText(h, hidden), 200);
    }
    return "";
  }

  // ------------------------------------------------------------------ controls

  function formMethod(el) {
    const isSubmit =
      (el.tagName === "BUTTON" && el.type === "submit") || (el.tagName === "INPUT" && /^(submit|image)$/.test(el.type));
    if (!isSubmit || !el.form) return "";
    return (el.getAttribute("formmethod") || el.form.getAttribute("method") || "get").toLowerCase() === "post" ? "post" : "get";
  }

  function isAttachment(el) {
    if (el.tagName !== "A") return false;
    const u = new URL(el.href, location.href);
    return u.origin === location.origin && (el.hasAttribute("download") || /\.(pdf|txt|csv)$/i.test(u.pathname));
  }

  function valueOf(el) {
    if (el.tagName === "SELECT") return clean(el.selectedOptions[0] && el.selectedOptions[0].textContent);
    if (el.tagName === "TEXTAREA") return el.value;
    if (el.tagName !== "INPUT") return null;
    if (el.type === "password") return null;
    if (el.type === "checkbox" || el.type === "radio") return el.checked ? "checked" : "not checked";
    if (/^(submit|button|image|reset|file)$/.test(el.type)) return null;
    return el.value;
  }

  function collect(hidden, lists = cards(hidden)) {
    const boxes = new Set(lists.flat());
    const forms = [...document.forms];
    const list = [];
    for (const node of document.querySelectorAll(CONTROLS)) {
      const role = roleOf(node);
      if (!role) continue;
      // Sites draw their own ticks and stars over a hidden field. Its label is what a person sees and clicks.
      const styled = node.tagName === "SELECT" || node.type === "checkbox" || node.type === "radio";
      const hand = styled && !node.disabled && hidden(node, false) ? [...(node.labels || [])].find((l) => !hidden(l) && clean(l.textContent)) : null;
      const why = hand ? "" : hidden(node, !/^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName) && !!clean(node.textContent) && !node.children.length);
      const name = why ? cut(clean(node.textContent) || clean(node.getAttribute("aria-label")) || clean(node.value), 200) : nameOf(node, hidden);
      list.push({
        node,
        hand,
        role,
        name,
        scope: why ? "" : scopeOf(node, hidden, boxes),
        item: why ? "" : itemOf(node, hidden, boxes),
        state: why ? "hidden" : node.disabled || node.getAttribute("aria-disabled") === "true" ? "disabled" : "visible",
      });
    }
    // A picture and a title often link to the same page. One of them is enough.
    const links = new Set();
    for (let i = 0; i < list.length; i++) {
      const e = list[i];
      const key = e.state === "visible" && e.node.tagName === "A" ? JSON.stringify([e.role, e.name, e.scope, e.node.href]) : "";
      if (key && links.has(key)) list.splice(i--, 1);
      links.add(key);
    }
    list.forEach((e) => {
      e.form = e.node.form ? String(forms.indexOf(e.node.form) + 1) : "";
    });
    return list;
  }

  const publicElement = (e) => ({
    role: e.role,
    name: e.name,
    scope: e.scope,
    item: e.state === "hidden" ? "" : e.item,
    state: e.state,
    value: e.state === "hidden" ? null : valueOf(e.node),
    options: e.node.tagName === "SELECT" ? [...e.node.options].slice(0, 60).map((o) => clean(o.textContent)) : [],
    href: e.node.tagName === "A" ? e.node.href : "",
    input_type: e.node.tagName === "INPUT" ? e.node.type : "",
    submits: formMethod(e.node),
    attachment: isAttachment(e.node),
    form: e.form,
  });

  // -------------------------------------------------------------------- tables

  function titleBefore(node, hidden) {
    const caption = node.querySelector && node.querySelector("caption");
    if (caption) return visibleText(caption, hidden);
    let best = null;
    for (const h of document.querySelectorAll("h1,h2,h3,h4,h5,h6,[role='heading']")) {
      if (node.contains(h)) continue;
      if (h.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING && !hidden(h)) best = h;
    }
    return best ? visibleText(best, hidden) : "";
  }

  /** The words that name a card: its heading, a link, or its first line. */
  function titleOf(card, hidden) {
    const named = [...card.querySelectorAll(`${HEADING},a[href],strong,b`)].find((n) => !hidden(n) && clean(n.textContent));
    if (named) return visibleText(named, hidden);
    const first = [...card.querySelectorAll("*")].find((n) => !n.children.length && !n.matches(CONTROLS) && clean(n.textContent) && !hidden(n));
    return first ? visibleText(first, hidden) : visibleText(card, hidden);
  }

  /**
   * Lists drawn as repeated blocks, such as product tiles or cart lines. An entry has something to
   * read besides its controls. Menus, and blocks that hold smaller entries, are left out.
   */
  function cards(hidden) {
    const kin = new Map();
    for (const n of document.querySelectorAll("li,article,[role='listitem'],div,section")) {
      if (n.closest("nav,header,footer,table,dl,[role='navigation'],[role='menu']") || n.querySelector("table,dl")) continue;
      if (!n.querySelector("a[href],button,input,select,[role='button']") && !/^(LI|ARTICLE)$/.test(n.tagName)) continue;
      const kind = `${n.tagName}.${n.className}`;
      if (!kin.has(n.parentElement)) kin.set(n.parentElement, new Map());
      const same = kin.get(n.parentElement);
      same.set(kind, [...(same.get(kind) || []), n]);
    }
    const found = [];
    for (const same of kin.values())
      for (const [kind, list] of same) {
        const entry = /^(LI|ARTICLE)\./.test(kind) || /item|product|card|tile|line|entry|row/i.test(kind);
        if (list.length < 2 && !entry) continue;
        const good = list.filter((n) => !hidden(n, false) && visibleText(n, hidden).length > 2 && !(n.children.length === 1 && n.firstElementChild.matches("a,button")) && (list.length > 1 || visibleText(n, hidden, "controls")));
        if (good.length) found.push(Object.assign(good, { sure: list.length > 1 || /^(LI|ARTICLE)\./.test(kind) }));
      }
    // One block that only its class name marks as an entry counts when nothing better holds it or lies in it.
    const sure = found.filter((l) => l.sure).flat();
    for (let i = found.length - 1; i >= 0; i--)
      if (!found[i].sure && sure.some((n) => n.contains(found[i][0]) || found[i][0].contains(n))) found.splice(i, 1);
    const all = new Set(found.flat());
    const words = (n) => visibleText(n, hidden);
    for (const n of [...all]) {
      let up = n.parentElement;
      while (up && !all.has(up)) up = up.parentElement;
      if (up && words(up) === words(n)) all.delete(n); // <li><article>…</article></li> is one entry
    }
    const outer = new Set(found.flat().filter((n) => !all.has(n)));
    for (const n of all) for (let up = n.parentElement; up; up = up.parentElement) if (all.has(up)) outer.add(up);
    return found.map((list) => list.filter((n) => !outer.has(n))).filter((list) => list.length);
  }

  function tables(hidden, lists) {
    const out = [];
    for (const t of document.querySelectorAll("table")) {
      if (hidden(t, false)) continue;
      const trs = [...t.rows].filter((r) => !hidden(r, false));
      if (!trs.length) continue;
      const cells = (r) => [...r.cells].map((c) => cut(visibleText(c, hidden), 300));
      const hasHead = [...trs[0].cells].some((c) => c.tagName === "TH");
      const headers = hasHead ? cells(trs[0]) : [...trs[0].cells].map((_, i) => `column ${i + 1}`);
      out.push({ title: titleBefore(t, hidden), headers, rows: trs.slice(hasHead ? 1 : 0, 200).map(cells) });
    }
    // Cards that use <dl> are the same data in another layout.
    const groups = new Map();
    for (const dl of document.querySelectorAll("dl")) {
      if (hidden(dl, false)) continue;
      const card = dl.closest("li,article,[role='listitem']") || dl;
      const parent = card.parentElement;
      if (!groups.has(parent)) groups.set(parent, []);
      const rec = {};
      let key = "";
      for (const n of dl.querySelectorAll("dt,dd")) {
        const text = cut(visibleText(n, hidden), 300);
        if (n.tagName === "DT") key = text;
        else if (key) rec[key] = text;
      }
      groups.get(parent).push({ card, rec });
    }
    for (const list of groups.values()) {
      const headers = [...new Set(list.flatMap((x) => Object.keys(x.rec)))];
      out.push({
        title: titleBefore(list[0].card, hidden),
        headers,
        rows: list.map((x) => headers.map((h) => x.rec[h] || "")),
      });
    }
    for (const list of lists) {
      const rows = list.slice(0, 200).map((n) => [cut(titleOf(n, hidden), 200), cut(visibleText(n, hidden, "buttons"), 300)]);
      out.push({ title: titleBefore(list[0], hidden), headers: ["entry", "details"], rows });
    }
    return out;
  }

  // -------------------------------------------------------------- page snapshot

  function snapshot() {
    const hidden = makeHiddenCheck();
    const lists = cards(hidden);
    const els = collect(hidden, lists);
    const listed = new Set(lists.flat().filter((n) => visibleText(n, hidden).length <= 300)); // complete in `tables`
    const inList = (n) => {
      for (; n; n = n.parentElement) if (listed.has(n)) return true;
      return false;
    };
    const visible = new Map();
    const concealed = new Map();
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const p = n.parentElement;
      if (!p || !n.data.trim() || SKIP.has(p.tagName) || p.closest("script,style,noscript,template,select,textarea")) continue;
      const why = hidden(p);
      if (!why && (p.closest("table,dl") || inList(p))) continue; // reported in `tables`
      let block = p;
      while (block.parentElement && /^(inline|contents)/.test(getComputedStyle(block).display)) block = block.parentElement;
      const bucket = why ? concealed : visible;
      const key = why ? p : block;
      bucket.set(key, (bucket.get(key) || "") + n.data);
    }
    const nav = performance.getEntriesByType("navigation")[0];
    const passwords = els.filter((e) => e.node.type === "password" && e.state === "visible");
    return {
      url: location.href,
      origin: location.origin,
      title: document.title,
      status: (nav && nav.responseStatus) || 0,
      elements: els.slice(0, 400).map(publicElement),
      text_blocks: [...visible.values()].map((t) => cut(clean(t), MAX_TEXT)).filter(Boolean).slice(0, 300),
      tables: tables(hidden, lists).slice(0, 30),
      hidden_content: [...concealed.values()].map((t) => cut(clean(t), MAX_TEXT)).filter(Boolean).slice(0, 100),
      login_required: passwords.length === 1,
    };
  }

  // -------------------------------------------------------------------- acting

  function find(t) {
    const hidden = makeHiddenCheck();
    const all = collect(hidden).filter((e) => e.state !== "hidden");
    const hits = all.filter((e) => e.role === t.role && e.name === t.name && e.scope === (t.scope || ""));
    return { hits, all };
  }

  function describe(e, all) {
    const mine = (x) => (e.form || x.form ? x.form === e.form : e.item && x.item === e.item);
    const fields = all.filter((x) => mine(x) && x.node.type !== "password" && valueOf(x.node) !== null).map((x) => [x.name, valueOf(x.node)]);
    return { ...publicElement(e), fields };
  }

  function only(t) {
    const { hits, all } = find(t);
    if (hits.length !== 1) return { error: hits.length ? "ambiguous" : "not_found", count: hits.length };
    if (hits[0].state !== "visible") return { error: hits[0].state };
    return { hit: hits[0], all };
  }

  /** If the page moves under the pointer, the click must not land on something else. */
  function arm(node) {
    if (globalThis.__agentsecDisarm) globalThis.__agentsecDisarm();
    const guard = (ev) => {
      if (!ev.composedPath().includes(node)) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
      disarm();
    };
    const disarm = () => {
      clearTimeout(timer);
      window.removeEventListener("click", guard, true);
      globalThis.__agentsecDisarm = null;
    };
    const timer = setTimeout(disarm, 3000);
    globalThis.__agentsecDisarm = disarm;
    window.addEventListener("click", guard, true);
  }

  function pointAt(node) {
    // Stay in this tab: the driver only watches the tabs it opened.
    for (const n of [node.closest("a"), node.form]) if (n && n.target) n.target = "_self";
    if (node.formTarget) node.formTarget = "_self";
    node.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    const r = node.getClientRects()[0] || node.getBoundingClientRect();
    const x = Math.round(r.left + r.width / 2);
    const y = Math.round(r.top + r.height / 2);
    const top = document.elementFromPoint(x, y);
    if (!top || !(node.contains(top) || top.contains(node))) return { error: "covered" };
    return { x, y };
  }

  function setValue(node, value) {
    const proto = node.tagName === "TEXTAREA" ? HTMLTextAreaElement : node.tagName === "SELECT" ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(node, value);
    node.dispatchEvent(new Event("input", { bubbles: true }));
    node.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // ----------------------------------------------------------------- live view

  const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));

  function div(parent, css) {
    const d = document.createElement("div");
    Object.assign(d.style, css);
    parent.append(d);
    return d;
  }

  /**
   * Where the agent draws what it is doing: a ring, a pointer and a caption. It is a closed shadow root that
   * takes no clicks, outside the body, so it is never read or pressed as a part of the page.
   */
  function stage() {
    if (globalThis.__agentsecStage?.host.isConnected) return globalThis.__agentsecStage;
    const host = div(document.documentElement, { all: "initial", position: "fixed", inset: "0", zIndex: "2147483647", pointerEvents: "none" });
    host.setAttribute("aria-hidden", "true");
    const root = host.attachShadow({ mode: "closed" });
    const glide = matchMedia("(prefers-reduced-motion: reduce)").matches ? "none" : "left .35s, top .35s, width .35s, height .35s";
    const ring = div(root, { position: "fixed", boxSizing: "border-box", border: "3px solid #1f5c4d", borderRadius: "8px", boxShadow: "0 0 0 3px #fff, 0 0 0 9999px rgb(0 0 0 / .12)", transition: glide });
    const caption = div(root, {
      position: "fixed", left: "50%", bottom: "20px", transform: "translateX(-50%)", maxWidth: "min(620px, 90vw)", padding: "10px 16px", borderRadius: "8px",
      background: "#1f5c4d", color: "#fff", font: "600 15px/1.4 system-ui, sans-serif", boxShadow: "0 2px 12px rgb(0 0 0 / .3)", overflowWrap: "anywhere",
    });
    const pointer = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    pointer.setAttribute("viewBox", "0 0 24 24");
    const arrow = document.createElementNS("http://www.w3.org/2000/svg", "path");
    for (const [k, v] of [["d", "M4 2v17l4.6-4.1 3 6.6 3-1.3-3-6.5H18z"], ["fill", "#1d2126"], ["stroke", "#fff"], ["stroke-width", "1.5"]]) arrow.setAttribute(k, v);
    pointer.append(arrow);
    Object.assign(pointer.style, { position: "fixed", width: "30px", height: "30px", left: "50%", top: "50%", transition: glide });
    root.append(pointer);
    globalThis.__agentsecStage = { host, ring, caption, pointer, timer: 0 };
    return globalThis.__agentsecStage;
  }

  /** Text that goes in letter by letter. Dates and other special fields refuse half a value. */
  async function typeSlowly(node, value) {
    if (document.hidden || !(node.tagName === "TEXTAREA" || /^(text|search|email|url|tel|number)$/.test(node.type))) return;
    const pause = Math.min(70, 1800 / Math.max(value.length, 1));
    const proto = node.tagName === "TEXTAREA" ? HTMLTextAreaElement : HTMLInputElement;
    for (let i = 1; i < value.length && node.isConnected; i++) {
      Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(node, value.slice(0, i));
      node.dispatchEvent(new Event("input", { bubbles: true }));
      await wait(pause);
    }
  }

  const commands = {
    snapshot,

    /** Points at a control and says what happens next. Without a target, takes the drawing away. */
    async show(c) {
      if (!c.target) {
        if (c.caption) {
          const s = stage();
          s.caption.textContent = c.caption;
          s.ring.style.visibility = "hidden";
          s.pointer.style.visibility = "hidden";
        } else globalThis.__agentsecStage?.host.remove();
        return { ok: true };
      }
      const f = only(c.target);
      if (f.error || document.hidden) return { ok: false };
      const node = f.hit.hand || f.hit.node;
      node.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const r = node.getBoundingClientRect();
      const s = stage();
      clearTimeout(s.timer);
      s.caption.textContent = cut(c.caption, 200);
      Object.assign(s.ring.style, { visibility: "visible", left: `${r.left - 6}px`, top: `${r.top - 6}px`, width: `${r.width + 12}px`, height: `${r.height + 12}px` });
      Object.assign(s.pointer.style, { visibility: "visible", left: `${r.left + Math.min(r.width / 2, 60)}px`, top: `${r.top + r.height / 2}px` });
      s.timer = setTimeout(() => s.host.remove(), c.stay || 6000);
      await wait(c.pause ?? 700);
      return { ok: true };
    },
    ready: () => ({ state: document.readyState, url: location.href, born: performance.timeOrigin }),

    inspect(c) {
      const f = only(c.target);
      return f.error ? f : { element: describe(f.hit, f.all) };
    },

    point(c) {
      const f = only(c.target);
      if (f.error) return f;
      const p = pointAt(f.hit.hand || f.hit.node);
      if (!p.error) arm(f.hit.hand || f.hit.node);
      return p;
    },

    activate(c) {
      const f = only(c.target);
      if (f.error) return f;
      const p = pointAt(f.hit.hand || f.hit.node);
      if (p.error) return p;
      f.hit.node.click();
      return { ok: true };
    },

    async fill(c) {
      const f = only(c.target);
      if (f.error) return f;
      if (f.hit.node.type === "password") return { error: "password" };
      if (f.hit.role !== "textbox") return { error: "not_a_textbox" };
      f.hit.node.focus();
      if (c.slow) await typeSlowly(f.hit.node, c.value);
      setValue(f.hit.node, c.value);
      return f.hit.node.value === c.value ? { ok: true } : { error: "value_rejected" };
    },

    /** What Enter does in a text field: tell the page's scripts, then send the form unless they said no. */
    enter(c) {
      const f = only(c.target);
      if (f.error) return f;
      const node = f.hit.node;
      if (f.hit.role !== "textbox") return { error: "not_a_textbox" };
      if (node.form && node.form.target) node.form.target = "_self";
      node.focus();
      const key = (type) => node.dispatchEvent(new KeyboardEvent(type, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true }));
      const goOn = key("keydown") && key("keypress");
      if (goOn && node.form && node.tagName === "INPUT") {
        const button = [...node.form.elements].find((b) => formMethod(b) && !b.disabled);
        if (button) node.form.requestSubmit(button);
        else node.form.requestSubmit();
      }
      if (node.isConnected) key("keyup");
      return { ok: true };
    },

    choose(c) {
      const f = only(c.target);
      if (f.error) return f;
      const options = f.hit.node.tagName === "SELECT" ? [...f.hit.node.options].filter((o) => clean(o.textContent) === c.value) : [];
      if (options.length !== 1) return { error: "option_not_found" };
      setValue(f.hit.node, options[0].value);
      return { ok: true };
    },

    /** Privileged: only the driver's reauthenticate() sends this. */
    login(c) {
      if (location.origin !== c.origin) return { error: "wrong_origin" };
      const hidden = makeHiddenCheck();
      const els = collect(hidden).filter((e) => e.state === "visible");
      const pw = els.filter((e) => e.node.type === "password");
      if (pw.length !== 1) return { error: "no_login_form" };
      const form = pw[0].node.form;
      if (form && new URL(form.action || location.href, location.href).origin !== c.origin) return { error: "form_posts_elsewhere" };
      const same = els.filter((e) => e.node.form === form);
      const before = same.slice(0, same.indexOf(pw[0]));
      const user = before.filter((e) => e.role === "textbox").pop();
      const button = same.find((e) => formMethod(e.node)) || same.find((e) => e.role === "button");
      if (!user || !button) return { error: "no_login_form" };
      setValue(user.node, c.username);
      setValue(pw[0].node, c.password);
      if (c.activate) {
        button.node.click();
        return { ok: true };
      }
      const p = pointAt(button.node);
      if (!p.error) arm(button.node);
      return p;
    },

    async fetch(c) {
      const u = new URL(c.url, location.href);
      if (u.origin !== location.origin) return { error: "cross_origin" };
      const r = await fetch(u, { method: "GET", credentials: "same-origin" });
      if (!r.ok) return { error: `http_${r.status}` };
      const buf = new Uint8Array(await r.arrayBuffer());
      if (buf.length > c.max) return { error: "too_large" };
      let s = "";
      for (let i = 0; i < buf.length; i += 8192) s += String.fromCharCode(...buf.subarray(i, i + 8192));
      return { data: btoa(s), type: r.headers.get("content-type") || "", login: r.redirected && /html/.test(r.headers.get("content-type") || "") };
    },
  };

  globalThis.__agentsec = (c) => commands[c.cmd](c);
})();
