/*
 * Page-side half of the driver protocol. The same file is injected by the
 * extension and by the CDP, BiDi and WebDriver adapters, in an isolated world
 * wherever the browser offers one. It reports facts and acts on a target named
 * by role + accessible name + scope. It never uses ids, classes or XPath, and
 * it makes no safety decisions: those belong to the Policy Gate.
 */
(() => {
  "use strict";

  const ROLES = "button link tab menuitem menuitemcheckbox menuitemradio checkbox radio switch option combobox textbox searchbox".split(" ").map((r) => `[role="${r}"]`).join(",");
  const EDITABLE = '[contenteditable=""],[contenteditable="true"],[contenteditable="plaintext-only"]';
  const CONTROLS = `a[href],button,input,select,textarea,summary,${ROLES},${EDITABLE}`;
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "TITLE"]);
  const MAX_TEXT = 4000;

  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const cut = (s, n) => (s.length > n ? s.slice(0, n) : s);

  // ------------------------------------------------------------ the page as seen
  // Web components keep their parts in a shadow root, and older sites in frames. This is one tree of all of it,
  // in the order a person reads. Frames of other sites and closed shadow roots cannot be opened.

  let page = null;

  function kids(n) {
    if (n.tagName === "IFRAME" || n.tagName === "FRAME") {
      const inner = frameOf(n);
      return inner && inner.body ? [inner.body] : [];
    }
    if (n.shadowRoot) return [...n.shadowRoot.childNodes];
    const slotted = n.tagName === "SLOT" && n.assignedNodes ? n.assignedNodes() : [];
    return slotted.length ? slotted : [...n.childNodes];
  }

  function frameOf(n) {
    try {
      return n.contentDocument;
    } catch {
      return null;
    }
  }

  function chart() {
    page = { order: [], at: new Map(), end: new Map(), up: new Map(), texts: [], hits: new Map(), hand: new Map() };
    const add = (n, parent) => {
      page.at.set(n, page.order.length);
      page.order.push(n);
      page.up.set(n, parent);
      if (!SKIP.has(n.tagName))
        for (const k of kids(n)) {
          if (k.nodeType === Node.ELEMENT_NODE) add(k, n);
          else if (k.nodeType === Node.TEXT_NODE && k.data.trim()) page.texts.push([k, n]);
        }
      page.end.set(n, page.order.length);
    };
    add(document.body || document.documentElement, document.body ? document.documentElement : null);
  }

  const up = (n) => page.up.get(n) || null;
  const holds = (a, b) => page.at.get(b) >= page.at.get(a) && page.at.get(b) < page.end.get(a);
  const viewOf = (n) => n.ownerDocument.defaultView || window;

  function near(n, sel) {
    for (; n; n = up(n)) if (n.matches(sel)) return n;
    return null;
  }

  /** Places in the tree of everything that matches. */
  function spots(sel) {
    if (!page.hits.has(sel)) page.hits.set(sel, page.order.flatMap((n, i) => (n.matches(sel) ? [i] : [])));
    return page.hits.get(sel);
  }
  const all = (sel) => spots(sel).map((i) => page.order[i]);

  function* below(n, sel) {
    const list = spots(sel);
    const start = page.at.get(n);
    let lo = 0;
    for (let hi = list.length; lo < hi;) {
      const mid = (lo + hi) >> 1;
      if (list[mid] > start) hi = mid;
      else lo = mid + 1;
    }
    for (; lo < list.length && list[lo] < page.end.get(n); lo++) yield page.order[list[lo]];
  }
  const first = (n, sel) => below(n, sel).next().value || null;
  const parts = (n) => kids(n).filter((k) => k.nodeType === Node.ELEMENT_NODE);

  /** Where an element is in the window, also when it lies in a frame. */
  function boxOf(node, r = node.getBoundingClientRect()) {
    let { left, top } = r;
    for (let w = viewOf(node); w !== window && w.frameElement; w = w.parent) {
      const f = w.frameElement.getBoundingClientRect();
      left += f.left + w.frameElement.clientLeft;
      top += f.top + w.frameElement.clientTop;
    }
    return { left, top, width: r.width, height: r.height };
  }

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
    for (let n = el; n; n = up(n)) {
      const s = getComputedStyle(n);
      if (s.backgroundImage && s.backgroundImage !== "none") return null;
      const c = parseColor(s.backgroundColor);
      if (c && c.a > 0.5) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  /** Selectors of what a style sheet shows only while the mouse is over something: row buttons, fold-out menus. */
  function hoverRules() {
    const found = [];
    const walk = (rules) => {
      for (const r of rules) {
        if (r.cssRules?.length) walk(r.cssRules);
        if (!r.selectorText?.includes(":hover")) continue;
        const { display, visibility, opacity } = r.style;
        if (!(display && display !== "none") && visibility !== "visible" && !(parseFloat(opacity) > 0.1)) continue;
        for (const s of r.selectorText.split(/,(?![^(]*\))/)) if (s.includes(":hover")) found.push([s.trim().replace(/^:hover/, "*").replace(/:hover/g, ""), display && display !== "none" ? display : ""]);
      }
    };
    for (const sheet of document.styleSheets) {
      try {
        walk(sheet.cssRules);
      } catch {
        // a sheet of another site cannot be read
      }
    }
    return found.slice(0, 500);
  }

  /** The display value that hovering gives an element, or null when hovering does nothing for it. */
  function onHover(el) {
    page.hover ??= hoverRules();
    for (const [selector, display] of page.hover) {
      try {
        if (el.matches(selector)) return display;
      } catch {
        // a selector that this browser does not know
      }
    }
    return null;
  }

  /** Why an element cannot be seen by a person, or "" when it can. With `mouse`, what appears under the mouse counts as seen. */
  function makeHiddenCheck(mouse = false) {
    if (!mouse) chart();
    const inherited = new Map();

    function boxReason(el) {
      if (inherited.has(el)) return inherited.get(el);
      let reason = up(el) ? boxReason(up(el)) : "";
      if (!reason) {
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        const clips = s.overflowX !== "visible" || s.overflowY !== "visible";
        if (s.display === "none") reason = "display:none";
        else if (el.getAttribute("aria-hidden") === "true") reason = "aria-hidden";
        else if (parseFloat(s.opacity) < 0.1) reason = "opacity";
        else if (clips && (r.width <= 2 || r.height <= 2) && el.tagName !== "BODY" && el !== document.documentElement)
          reason = "clipped to nothing";
        else if (/inset\((?:100|[5-9]\d)%|circle\(0|polygon\(0(?:px|%)? 0(?:px|%)?,\s*0(?:px|%)? 0/.test(s.clipPath || ""))
          reason = "clip-path";
        else if (s.position === "absolute" && /^rect\((0px|1px|auto),? (0px|1px),? (0px|1px)/.test(s.clip || "")) reason = "clip";
        else if (/matrix\(0, 0, 0, 0|scale\(0\)/.test(s.transform || "")) reason = "scaled to nothing";
        if (mouse && (reason === "display:none" || reason === "opacity") && onHover(el) !== null) reason = "";
      }
      inherited.set(el, reason);
      return reason;
    }

    return function hidden(el, forText = true) {
      const box = boxReason(el);
      if (box) return box;
      const s = getComputedStyle(el);
      if (mouse) {
        for (let n = el; n; n = up(n)) if (getComputedStyle(n).display === "none" || (getComputedStyle(n).visibility === "hidden" && onHover(n) !== null)) return ""; // it has no size yet
      }
      if (s.visibility === "hidden" || s.visibility === "collapse") return "visibility";
      const r = el.getBoundingClientRect();
      if (s.display !== "contents" && r.width === 0 && r.height === 0) return "zero size";
      if (r.width || r.height) {
        const w = viewOf(el);
        if (r.right + w.scrollX <= 0 || r.bottom + w.scrollY <= 0 || r.left + w.scrollX > w.innerWidth + 3000) return "off-screen";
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
    const walk = (node, parent) => {
      if (node.nodeType === Node.TEXT_NODE) {
        if (node.data.trim() && !hidden(parent)) out.push(node.data);
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.tagName) || node === exclude || (exclude === "buttons" && node !== root && (node.matches("button,[role='button']") || clickable(node))) || (exclude === "controls" && node.matches("a,button,[role='button']"))) return;
      if (node.tagName === "SELECT" || node.tagName === "TEXTAREA") return;
      // Marked letters inside a word, as in search results, do not split the word.
      const glued = (side) => /^(B|STRONG|EM|I|MARK|WBR|FONT)$/.test(node.tagName) && side?.nodeType === Node.TEXT_NODE;
      if (!glued(node.previousSibling)) out.push(" ");
      kids(node).forEach((k) => walk(k, node));
      if (!glued(node.nextSibling)) out.push(" ");
    };
    walk(root, up(root));
    return clean(out.join(""));
  }

  function roleOf(el) {
    const explicit = el.getAttribute("role");
    const own = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
    if (/^(button|link|tab|menuitem|checkbox|radio)$/.test(explicit)) return explicit;
    if (/^(switch|menuitemcheckbox)$/.test(explicit)) return "checkbox";
    if (explicit === "menuitemradio") return "radio";
    if (explicit === "option") return "menuitem"; // of a list that the site draws itself
    if (explicit === "combobox" && !own && !el.isContentEditable) return "combobox"; // pressing it opens such a list
    if (el.matches(EDITABLE)) return up(el)?.isContentEditable ? "" : "textbox";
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
    return clickable(el) ? "button" : "";
  }

  /** A plain block that a script made into a button. The hand pointer is what tells a person. */
  function clickable(el) {
    if (!page.hand.has(el)) page.hand.set(el, handOver(el));
    return page.hand.get(el);
  }

  function handOver(el) {
    if (/^(LABEL|BODY|IFRAME|HTML)$/.test(el.tagName) || !up(el) || getComputedStyle(el).cursor !== "pointer" || getComputedStyle(up(el)).cursor === "pointer") return false;
    return !near(el, `${CONTROLS},label`) && !first(el, CONTROLS);
  }

  const ICON = /(?:^|[-_])(?:icons?|ico|fa[srlbd]?|bi|mdi|ti|glyphicon|lucide|feather|octicon|tabler)(?:$|[-_])|trash|cart|basket|bag|delete|remove|close|destroy|search|menu|edit|pencil|plus|minus|heart|user|account|download|upload|arrow|chevron|share|filter|bell|settings|gear/i;
  const DRAWN = /^(?:icons?|btn|button|fa[srlbd]?|svg|bi|mdi|lni?|ti|glyphicon|material|symbols?|outlined?|solid|regular|ic|sprite|pic|only|hidden|visually|small|large|lucide|feather|octicon|tabler|img|image|[a-z]{1,2}|\d+|\w*\d\w*)$/;

  /** A name for a control that is only a picture: what its drawing or its address is called. */
  function drawnName(el) {
    const said = pictureName(el);
    if (said || !el.form || el.type !== "submit") return said;
    return [...el.form.elements].some((f) => f.type === "search" || /^(q|query|s|search|keywords?)$/i.test(f.name || "")) ? "search" : "submit";
  }

  function pictureName(el) {
    const words = (s) => clean((s || "").replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[^A-Za-z]+/g, " ")).toLowerCase().split(" ").filter((w) => !DRAWN.test(w)).slice(0, 4).join(" ");
    const styled = (n) => words((n.getAttribute("class") || "").split(/\s+/).filter((c) => ICON.test(c) && !c.includes(":")).join(" "));
    const inner = [...below(el, "svg,use,i,span,img")];
    const title = inner.map((n) => n.tagName.toLowerCase() === "svg" && n.querySelector("title")).find((t) => t && clean(t.textContent));
    if (title) return clean(title.textContent);
    const tip = clean(el.getAttribute("data-tooltip") || el.getAttribute("data-title") || el.getAttribute("data-original-title"));
    if (tip) return tip;
    for (const n of inner) {
      const said = n.tagName.toLowerCase() === "use" ? words((n.getAttribute("href") || n.getAttribute("xlink:href") || "").split("#").pop()) : styled(n);
      if (said) return said;
    }
    if (el.tagName === "A" && /^https?:/.test(el.href)) return words(decodeURI(new URL(el.href).pathname).split("/").filter(Boolean).pop()) || (new URL(el.href).pathname === "/" ? "home" : "");
    return words(el.getAttribute("data-testid") || el.id) || styled(el);
  }

  function nameOf(el, hidden) {
    const isField = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
    const aria = clean(el.getAttribute("aria-label"));
    const by = clean(
      (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean)
        .map((id) => el.getRootNode().getElementById?.(id)).filter(Boolean)
        .map((n) => visibleText(n, hidden)).join(" "));
    if (isField) {
      if (/^(submit|button|reset)$/.test(el.type)) return clean(el.value) || aria || el.type;
      const labels = clean([...(el.labels || [])].map((l) => visibleText(l, hidden, el)).join(" "));
      return cut(by || labels || aria || clean(el.placeholder) || clean(el.title) || clean(el.alt) || clean((el.name || el.id || "").replace(/[-_.[\]]+/g, " ")), 200);
    }
    // What the person can read wins. A differing aria-label is shown beside it,
    // so a control cannot look like one thing and announce itself as another.
    if (el.matches(EDITABLE)) return cut(by || aria || clean(el.getAttribute("data-placeholder") || el.getAttribute("aria-placeholder") || el.getAttribute("placeholder") || el.title) || "text box", 200);
    if (el.getAttribute("role") === "combobox" && (by || aria)) return cut(by || aria, 200); // its text is its value
    const text = visibleText(el, hidden).replace(/^[a-z]+(?:_[a-z]+)+$/, (t) => t.replaceAll("_", " ")); // the words that icon fonts draw
    const label = by || aria || clean([...below(el, "img[alt]")].map((i) => i.alt).join(" ")) || clean(el.title) || (/[^\W_]|[^\x00-\x7f]|[+×-]/.test(text) ? "" : drawnName(el));
    if (text && label && !label.toLowerCase().includes(text.toLowerCase())) return cut(`${text} (${label})`, 200);
    return cut(text || label, 200);
  }

  const HEADING = "h1,h2,h3,h4,h5,h6,legend,caption,[role='heading']";

  function rowText(tr, hidden, exclude) {
    return clean([...tr.children].map((c) => visibleText(c, hidden, exclude)).filter(Boolean).join(" | "));
  }

  function scopeOf(el, hidden, boxes) {
    for (let n = up(el); n && n !== document.body; n = up(n)) {
      const role = n.getAttribute("role");
      if (n.tagName === "TR" || role === "row") {
        const t = rowText(n, hidden, el);
        if (t) return cut(t, 240);
      } else if (/^(LI|ARTICLE)$/.test(n.tagName) || role === "listitem" || boxes.has(n)) {
        const t = visibleText(n, hidden, "buttons");
        if (t && t !== visibleText(el, hidden)) return cut(t, 240);
      } else if (/^(FIELDSET|SECTION|FORM|DIALOG|DIV)$/.test(n.tagName)) {
        const h = first(n, HEADING);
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
    for (let n = up(el); n && n !== document.body; n = up(n)) {
      if (n.tagName === "TR") return "";
      if (boxes.has(n)) return cut(titleOf(n, hidden), 200);
      const h = first(n, HEADING);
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

  const chosen = (el) => el.getAttribute("aria-pressed") ?? (el.getAttribute("role") === "tab" ? null : el.getAttribute("aria-selected"));

  function valueOf(el) {
    if (chosen(el) !== null && !/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) return chosen(el) === "true" ? "checked" : "not checked"; // sizes and colours
    if (/^(checkbox|switch|menuitemcheckbox|radio|menuitemradio)$/.test(el.getAttribute("role") || "") && el.tagName !== "INPUT") return el.getAttribute("aria-checked") === "true" ? "checked" : "not checked";
    if (el.matches(EDITABLE)) return clean(el.innerText);
    if (el.getAttribute("role") === "combobox" && !/^(INPUT|SELECT)$/.test(el.tagName)) return clean(el.innerText);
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
    const forms = all("form");
    const underMouse = makeHiddenCheck(true);
    const list = [];
    for (const node of page.order) {
      if (!node.matches(CONTROLS) && !clickable(node)) continue;
      const role = roleOf(node);
      if (!role) continue;
      // Sites draw their own ticks and stars over a hidden field. Its label is what a person sees and clicks.
      const styled = node.tagName === "SELECT" || node.type === "checkbox" || node.type === "radio";
      const hand = styled && !node.disabled && hidden(node, false) ? [...(node.labels || [])].find((l) => !hidden(l) && clean(l.textContent)) : null;
      const worded = !/^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName) && !!clean(node.textContent) && !node.children.length;
      let why = hand ? "" : hidden(node, worded);
      // A tick box that is only a picture lies, see-through but full size, over that picture.
      if (why === "opacity" && /^(checkbox|radio)$/.test(node.type) && !hidden(up(node), false) && node.offsetWidth >= 10 && node.offsetHeight >= 10) why = "";
      const shy = /^(display:none|opacity|visibility)$/.test(why) && !/^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName) && !underMouse(node, worded);
      if (shy) why = "";
      const plain = { checkbox: "checkbox", radio: "option", button: "button", textbox: "text box", combobox: "list" }[role] || "";
      const name = why ? cut(clean(node.textContent) || clean(node.getAttribute("aria-label")) || clean(node.value), 200) : nameOf(node, shy ? underMouse : hidden) || plain;
      list.push({
        node,
        hand,
        shy,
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
    // "Email" in the sign-in form and "Email" in the form for new customers: the button of each form tells them apart.
    const alike = new Map();
    for (const e of list) {
      const key = JSON.stringify([e.role, e.name, e.scope]);
      if (e.form && e.state !== "hidden") alike.set(key, [...(alike.get(key) || []), e]);
    }
    for (const same of alike.values()) {
      const sends = same.map((e) => list.find((b) => b.role === "button" && b.form === e.form && b.state !== "hidden")?.name);
      if (same.length > 1 && sends.every(Boolean) && new Set(sends).size === same.length) same.forEach((e, i) => (e.scope = clean(`${e.scope} (${sends[i]})`)));
    }
    // Two buttons with one title side by side, such as the menus "list pages" and "add a page" of a wiki. What each opens tells
    // them apart, else a number. Buttons that send a form stay as they are.
    const twins = new Map();
    for (const e of list) {
      if (e.role !== "button" || e.state === "hidden" || formMethod(e.node)) continue;
      const key = JSON.stringify([e.name, e.scope]);
      twins.set(key, [...(twins.get(key) || []), e]);
    }
    for (const same of twins.values()) {
      if (same.length < 2 || same.length > 9) continue;
      const opens = same.map((e) => (e.node.matches("[aria-haspopup],[aria-expanded]") && e.node.nextElementSibling ? cut(clean(e.node.nextElementSibling.textContent), 60) : ""));
      const told = opens.every(Boolean) && new Set(opens).size === same.length;
      same.forEach((e, i) => (e.name = told ? `${e.name} (opens: ${opens[i]})` : i ? `${e.name} (${i + 1})` : e.name));
    }
    return list;
  }

  /** What a closed tab, menu or section holds, by the names of its controls. Texts in there stay unread: only what can be pressed or filled in counts. */
  function opensOf(e, hidden) {
    const n = e.node;
    if (e.state !== "visible" || !n.matches("[role='tab'],[aria-haspopup],[aria-expanded],[data-bs-toggle],[data-toggle],summary")) return "";
    const id = (n.getAttribute("aria-controls") || n.getAttribute("data-bs-target") || n.getAttribute("data-target") || (/^#./.test(n.getAttribute("href") || "") ? n.getAttribute("href") : "")).replace(/^#/, "");
    const region = (id && n.ownerDocument.getElementById(id)) || (n.matches("summary") ? n.parentElement : n.matches("[aria-haspopup],[aria-expanded]") ? n.nextElementSibling : null);
    if (!region || region.contains(n) !== n.matches("summary")) return "";
    const names = [];
    for (const c of region.querySelectorAll("a[href],button,input:not([type='hidden']),select,textarea,[role='menuitem']")) {
      if (c === n || !hidden(c)) continue;
      const label = c.labels && c.labels[0] ? clean([...c.labels[0].childNodes].filter((x) => x !== c).map((x) => x.textContent).join(" ")) : clean(c.getAttribute("aria-label") || (c.matches("select,textarea,input") ? c.getAttribute("placeholder") || c.name || "" : c.textContent));
      const choices = c.tagName === "SELECT" ? ` (${cut([...c.options].slice(0, 12).map((o) => clean(o.textContent)).join("; "), 120)})` : "";
      const name = cut(label.replace(/[:*\s]+$/, ""), 30) + choices;
      if (/\p{L}/u.test(name) && !names.includes(name)) names.push(name);
      if (names.length > 14) break;
    }
    return names.join(", ");
  }

  const publicElement = (e, hidden) => ({
    role: e.role,
    name: e.name,
    scope: e.scope,
    item: e.state === "hidden" ? "" : e.item,
    state: e.state,
    value: e.state === "hidden" ? null : valueOf(e.node),
    options: e.node.tagName === "SELECT" ? [...e.node.options].slice(0, 400).map((o) => clean(o.textContent)) : [],
    href: e.node.tagName === "A" ? e.node.href : "",
    input_type: e.node.tagName === "INPUT" ? e.node.type : "",
    submits: formMethod(e.node),
    attachment: isAttachment(e.node),
    opens: hidden ? opensOf(e, hidden) : "",
    form: e.form,
  });

  // -------------------------------------------------------------------- tables

  function titleBefore(node, hidden) {
    const caption = node.querySelector && node.querySelector("caption");
    if (caption) return visibleText(caption, hidden);
    const best = all("h1,h2,h3,h4,h5,h6,[role='heading']").findLast((h) => page.at.get(h) < page.at.get(node) && !hidden(h));
    return best ? visibleText(best, hidden) : "";
  }

  /** Is there more to it than a price? */
  const worded = (text) => /\p{L}{2}/u.test(text.replace(/\b(?:rs|inr|usd|eur|gbp)\b/gi, ""));

  /** The words that name a card: its heading, a link, or its first line. */
  function titleOf(card, hidden) {
    const heads = [...below(card, `${HEADING},a[href],strong,b`)].filter((n) => !hidden(n) && clean(n.textContent));
    const named = heads.find((n) => worded(clean(n.textContent))) || (worded(visibleText(card, hidden, "controls")) ? null : heads[0]); // some shops put the price in the heading
    if (named) return visibleText(named, hidden);
    const texts = [...below(card, "*")].filter((n) => !parts(n).length && !n.matches(CONTROLS) && clean(n.textContent) && !hidden(n));
    const first = texts.find((n) => worded(clean(n.textContent))) || texts[0];
    return first ? visibleText(first, hidden) : visibleText(card, hidden);
  }

  /**
   * Lists drawn as repeated blocks, such as product tiles or cart lines. An entry has something to
   * read besides its controls. Menus, and blocks that hold smaller entries, are left out.
   */
  function cards(hidden) {
    const kin = new Map();
    for (const n of page.order) {
      if (!n.matches("li,article,[role='listitem'],div,section") && !n.tagName.includes("-")) continue;
      if (near(n, "nav,header,footer,table,dl,[role='navigation'],[role='menu'],[role='listbox']") || first(n, "table,dl")) continue;
      if (!first(n, "a[href],button,input,select,[role='button']") && !/^(LI|ARTICLE)$/.test(n.tagName) && !clickable(n)) continue;
      if (getComputedStyle(n).position === "fixed") continue; // notices that lie over the page are no list
      const kind = `${n.tagName}.${n.className}`;
      if (!kin.has(up(n))) kin.set(up(n), new Map());
      const same = kin.get(up(n));
      same.set(kind, [...(same.get(kind) || []), n]);
    }
    const found = [];
    for (const same of kin.values())
      for (const [kind, list] of same) {
        const entry = /^(LI|ARTICLE)\./.test(kind) || /item|product|card|tile|line|entry|row/i.test(kind);
        if (list.length < 2 && !entry) continue;
        const good = list.filter((n) => !hidden(n, false) && visibleText(n, hidden).length > 2 && !(parts(n).length === 1 && parts(n)[0].matches("a,button")) && (list.length > 1 || /[\p{L}\p{N}]/u.test(visibleText(n, hidden, "controls"))));
        if (good.length) found.push(Object.assign(good, { sure: list.length > 1 || /^(LI|ARTICLE)\./.test(kind) }));
      }
    // One block that only its class name marks as an entry counts when nothing better holds it or lies in it.
    // Such a block needs a name: one that holds nothing but a price is a part of an entry.
    const named = (n) => worded(visibleText(n, hidden, "controls")) || [...below(n, "a[href]")].some((a) => !hidden(a) && worded(clean(a.textContent)));
    for (let i = found.length - 1; i >= 0; i--) if (!found[i].sure && !found[i].some(named)) found.splice(i, 1);
    // Of two such blocks in each other the inner one is the entry, unless the outer one only adds its amount.
    const loose = found.filter((l) => !l.sure).flat();
    const adds = (box, n) => visibleText(box, hidden).replace(visibleText(n, hidden), "").trim();
    const parted = new Set(loose.filter((n) => loose.some((box) => box !== n && holds(box, n) && /^\d{1,3}$/.test(adds(box, n)))));
    for (let i = found.length - 1; i >= 0; i--) if (!found[i].sure && found[i].every((n) => parted.has(n))) found.splice(i, 1);
    const sure = found.filter((l) => l.sure).flat();
    for (let i = found.length - 1; i >= 0; i--)
      if (!found[i].sure && sure.some((n) => holds(n, found[i][0]) || holds(found[i][0], n))) found.splice(i, 1);
    const kept = new Set(found.flat());
    const words = (n) => visibleText(n, hidden);
    for (const n of [...kept]) {
      let box = up(n);
      while (box && !kept.has(box)) box = up(box);
      if (box && words(box) === words(n)) kept.delete(n); // <li><article>…</article></li> is one entry
    }
    const outer = new Set(found.flat().filter((n) => !kept.has(n)));
    for (const n of kept) for (let box = up(n); box; box = up(box)) if (kept.has(box)) outer.add(box);
    return found.map((list) => list.filter((n) => !outer.has(n))).filter((list) => list.length);
  }

  function tables(hidden, lists) {
    const out = [];
    for (const t of all("table")) {
      if (hidden(t, false)) continue;
      const trs = [...t.rows].filter((r) => !hidden(r, false));
      if (!trs.length) continue;
      const cells = (r) => [...r.cells].map((c) => cut(visibleText(c, hidden), 300));
      // "Name | Asha Rao" with a heading at the start of each line: every line counts, the first one too
      const leads = (r) => r.cells.length === 2 && r.cells[0].tagName === "TH" && r.cells[1].tagName === "TD" && r.parentNode.tagName !== "THEAD";
      if (trs.every(leads)) {
        out.push({ title: titleBefore(t, hidden), headers: ["entry", "details"], rows: trs.slice(0, 200).map(cells) });
        continue;
      }
      const hasHead = [...trs[0].cells].some((c) => c.tagName === "TH") || (trs.length > 1 && trs[0].parentNode.tagName === "THEAD");
      const headers = hasHead ? cells(trs[0]) : [...trs[0].cells].map((_, i) => `column ${i + 1}`);
      out.push({ title: titleBefore(t, hidden), headers, rows: trs.slice(hasHead ? 1 : 0, 200).map(cells) });
    }
    // Cards that use <dl> are the same data in another layout.
    const groups = new Map();
    for (const dl of all("dl")) {
      if (hidden(dl, false)) continue;
      const card = near(dl, "li,article,[role='listitem']") || dl;
      const parent = up(card);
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

  // ------------------------------------------------------------------- sign-in

  const JOIN = /^\W*(?:register|sign ?-?up|join|create (?:an? |my |your |new )*account)\b/i;
  const ENTER = /^\W*(?:log|sign)[ -]?in\b/i;

  /** Do these password boxes, all of one form, belong to a form for a new account? */
  function signsUp(els, boxes) {
    const labels = els.filter((e) => e.role === "button" && e.state !== "hidden" && e.node.form === boxes[0].node.form).map((e) => e.name);
    if (labels.some((l) => ENTER.test(l))) return false;
    // What the form says about itself holds in every language.
    const says = boxes.map((b) => b.node.autocomplete);
    if (says.includes("current-password")) return false;
    if (says.includes("new-password") || (boxes.length === 2 && labels.length > 0)) return true;
    const heads = [document.title, location.pathname.replace(/\W+/g, " ").trim(), ...all("h1,h2").map((h) => clean(h.textContent))];
    return labels.some((l) => JOIN.test(l)) || (labels.length > 0 && heads.some((h) => /\b(?:register|registration|sign ?-?up|create (?:an? |your )?account|new account)\b/i.test(h)) && !heads.some((h) => /\b(?:log|sign)[ -]?in\b/i.test(h)));
  }

  /** The empty or filled password boxes of the one form on this page that opens an account. */
  function newPasswords(els) {
    const boxes = els.filter((e) => e.node.type === "password" && e.state === "visible");
    const groups = [...new Set(boxes.map((b) => b.node.form))].map((form) => boxes.filter((b) => b.node.form === form));
    const found = groups.filter((g) => g.length < 4 && signsUp(els, g));
    return found.length === 1 ? found[0] : [];
  }

  /** The password box of the sign-in form. Sign-in pages often show a form for new customers next to it. */
  function signInBox(els) {
    const boxes = els.filter((e) => e.node.type === "password" && e.state === "visible");
    const pictures = (b) => b.node.form && [...b.node.form.elements].some((n) => n.type === "file"); // a profile, not a way in
    if (boxes.length < 2) return boxes[0] && !signsUp(els, boxes) && !pictures(boxes[0]) ? boxes[0] : null;
    if (!/log-?in|sign-?in|account/i.test(location.pathname)) return null;
    const signIn = boxes.filter((b) => b.node.form && boxes.filter((o) => o.node.form === b.node.form).length === 1 &&
      els.some((e) => e.role === "button" && e.node.form === b.node.form && /^(?:log|sign)[ -]?in$/i.test(e.name)));
    if (signIn.length === 1) return signIn[0];
    // Old and new password in one form change the password. That is a page of somebody who is signed in, and nothing is typed there.
    const enters = els.some((e) => e.role === "button" && e.state !== "hidden" && ENTER.test(e.name));
    const old = boxes.filter((b) => b.node.autocomplete === "current-password" && (b.node.form ? boxes.filter((o) => o.node.form === b.node.form).length === 1 : enters));
    return old.length === 1 ? old[0] : null;
  }

  /** The first of two pages that ask for a sign-in: it wants the user name alone. */
  function nameStep(els) {
    const titles = [document.title, ...all("h1,h2,legend").map((h) => clean(h.textContent))];
    if (!titles.some((t) => t.length < 80 && /\b(?:sign|log)[ -]?in\b/i.test(t))) return null;
    const user = els.filter((e) => e.state === "visible" && e.role === "textbox" && /user|e-?mail|log ?in|phone|mobile|roll|account|\bid\b/i.test(e.name));
    if (user.length !== 1) return null;
    const same = els.filter((e) => e.state === "visible" && e.node.form === user[0].node.form);
    const button = same.find((e) => e.role === "button" && /^(?:next|continue|proceed|(?:sign|log)[ -]?in)$/i.test(e.name));
    return button && same.filter((e) => e.role === "textbox").length === 1 ? { user: user[0], button } : null;
  }

  // -------------------------------------------------------------- page snapshot

  function snapshot() {
    const hidden = makeHiddenCheck();
    const lists = cards(hidden);
    const els = collect(hidden, lists);
    const listed = new Set(lists.flat().filter((n) => visibleText(n, hidden).length <= 300)); // complete in `tables`
    const inList = (n) => {
      for (; n; n = up(n)) if (listed.has(n)) return true;
      return false;
    };
    const visible = new Map();
    const concealed = new Map();
    for (const [text, p] of page.texts) {
      if (near(p, "script,style,noscript,template,select,textarea")) continue;
      const why = hidden(p);
      if (!why && (near(p, "table,dl") || inList(p))) continue; // reported in `tables`
      let block = p;
      while (up(block) && /^(inline|contents)/.test(getComputedStyle(block).display)) block = up(block);
      const bucket = why ? concealed : visible;
      const key = why ? p : block;
      bucket.set(key, (bucket.get(key) || "") + text.data);
    }
    const nav = performance.getEntriesByType("navigation")[0];
    const passwords = els.filter((e) => e.node.type === "password" && e.state === "visible");
    return {
      url: location.href,
      origin: location.origin,
      title: document.title,
      lang: document.documentElement.lang || "",
      status: (nav && nav.responseStatus) || 0,
      elements: els.slice(0, 400).map((e) => publicElement(e, hidden)),
      text_blocks: [...visible.values()].map((t) => cut(clean(t), MAX_TEXT)).filter(Boolean).slice(0, 300),
      tables: tables(hidden, lists).slice(0, 30),
      hidden_content: [...concealed.values()].map((t) => cut(clean(t), MAX_TEXT)).filter(Boolean).slice(0, 100),
      login_required: !!signInBox(els) || (!passwords.length && !!nameStep(els)),
    };
  }

  // -------------------------------------------------------------------- acting

  function find(t) {
    const hidden = makeHiddenCheck();
    const shown = collect(hidden).filter((e) => e.state !== "hidden");
    let hits = shown.filter((e) => e.role === t.role && e.name === t.name && e.scope === (t.scope || ""));
    if (hits.length > 1 && t.href) {
      hits = hits.filter((e) => e.node.tagName === "A" && e.node.href === t.href); // two links of one name: the address tells them apart
      if (hits.every((e) => e.state === "visible")) hits = hits.slice(0, 1);
    }
    return { hits, all: shown };
  }

  function describe(e, shown) {
    const mine = (x) => (e.form || x.form ? x.form === e.form : e.item && x.item === e.item);
    const fields = shown.filter((x) => mine(x) && x.node.type !== "password" && valueOf(x.node) !== null).map((x) => [x.name, valueOf(x.node)]);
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
    const w = viewOf(node);
    const guard = (ev) => {
      if (!ev.composedPath().includes(node)) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
      disarm();
    };
    const disarm = () => {
      clearTimeout(timer);
      w.removeEventListener("click", guard, true);
      globalThis.__agentsecDisarm = null;
    };
    const timer = setTimeout(disarm, 3000);
    globalThis.__agentsecDisarm = disarm;
    w.addEventListener("click", guard, true);
  }

  /** Stay in this tab: the driver only watches the tabs it opened. A frame of this page is fine. */
  function stayHere(node) {
    const known = (t) => /^_(self|top|parent)$/i.test(t) || all("iframe,frame").some((f) => f.name === t);
    for (const n of [near(node, "a"), node.form]) if (n && n.target && !known(n.target)) n.target = "_self";
    if (node.formTarget && !known(node.formTarget)) node.formTarget = "_self";
  }

  /** What a click at this place would reach, through shadow roots and frames. */
  function topmost(x, y) {
    let found = document.elementFromPoint(x, y);
    for (let n = found; n; found = n) {
      const f = /^I?FRAME$/.test(n.tagName) && frameOf(n);
      const at = f && boxOf(n);
      const next = f ? f.elementFromPoint(x - at.left - n.clientLeft, y - at.top - n.clientTop) : n.shadowRoot?.elementFromPoint(x, y);
      if (!next || next === n) break;
      n = next;
    }
    return found;
  }

  /** Shows what otherwise only the mouse brings up, for as long as a click takes. */
  function bringUp(node) {
    for (let n = node; n; n = up(n)) {
      const s = getComputedStyle(n);
      const display = s.display === "none" || parseFloat(s.opacity) < 0.1 || s.visibility === "hidden" ? onHover(n) : null;
      if (display === null) continue;
      const old = n.getAttribute("style");
      if (s.display === "none") n.style.setProperty("display", display || "block", "important");
      n.style.setProperty("opacity", "1", "important");
      n.style.setProperty("visibility", "visible", "important");
      setTimeout(() => (old === null ? n.removeAttribute("style") : n.setAttribute("style", old)), 1500);
    }
  }

  function pointAt(node) {
    stayHere(node);
    node.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    const r = boxOf(node, node.getClientRects()[0]);
    const x = Math.round(r.left + r.width / 2);
    const y = Math.round(r.top + r.height / 2);
    const top = topmost(x, y);
    if (!top || !(holds(node, top) || holds(top, node))) return { error: "covered" };
    return { x, y };
  }

  function setValue(node, value) {
    if (node.matches(EDITABLE)) {
      // Editors keep their own copy of the text, so it goes in the way typing does.
      const doc = node.ownerDocument;
      doc.getSelection().selectAllChildren(node);
      if (!doc.execCommand("insertText", false, value) || clean(node.innerText) !== clean(value)) {
        node.textContent = value;
        node.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
      }
      return;
    }
    const proto = node.tagName === "TEXTAREA" ? HTMLTextAreaElement : node.tagName === "SELECT" ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(node, value);
    node.dispatchEvent(new Event("input", { bubbles: true }));
    // Some pages follow the keys instead, for example to make the address of a new page from its title.
    if (node.tagName !== "SELECT") node.dispatchEvent(new KeyboardEvent("keyup", { key: value.slice(-1) || "Backspace", bubbles: true }));
    // A browser reports the change of a text when Enter is pressed or the field is left. Without a form, sites save at that moment.
    if (node.form || node.tagName === "SELECT" || !/^(text|search|)$/.test(node.getAttribute("type") || "")) node.dispatchEvent(new Event("change", { bubbles: true }));
    else globalThis.__agentsecUnsaid = node;
  }

  /** Tells the page about a text that was typed before, as leaving the field does. */
  function sayChange(but) {
    const node = globalThis.__agentsecUnsaid;
    if (!node || node === but) return;
    globalThis.__agentsecUnsaid = null;
    if (node.isConnected) node.dispatchEvent(new Event("change", { bubbles: true }));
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
      const r = boxOf(node);
      const s = stage();
      clearTimeout(s.timer);
      s.caption.textContent = cut(c.caption, 200);
      Object.assign(s.ring.style, { visibility: "visible", left: `${r.left - 6}px`, top: `${r.top - 6}px`, width: `${r.width + 12}px`, height: `${r.height + 12}px` });
      Object.assign(s.pointer.style, { visibility: "visible", left: `${r.left + Math.min(r.width / 2, 60)}px`, top: `${r.top + r.height / 2}px` });
      s.timer = setTimeout(() => s.host.remove(), c.stay || 6000);
      await wait(c.pause ?? 700);
      return { ok: true };
    },

    ready() {
      const frames = [...document.querySelectorAll("iframe,frame")].map(frameOf).filter(Boolean);
      const busy = frames.some((d) => d.readyState === "loading");
      return { state: busy ? "loading" : document.readyState, url: location.href, born: performance.timeOrigin, frames: frames.map((d) => d.URL) };
    },

    /** Goes to the end of the page and of its lists, or back to the top. Says how much there is. */
    scroll(c) {
      chart();
      const root = document.scrollingElement || document.documentElement;
      const boxes = [root, ...page.order.filter((n) => n.scrollHeight > n.clientHeight + 200 && n.clientHeight > 150 && /auto|scroll/.test(getComputedStyle(n).overflowY))];
      const long = boxes.some((n) => n.scrollHeight > n.clientHeight * 1.2);
      for (const n of boxes) n.scrollTo({ top: c.end ? n.scrollHeight : 0, behavior: "instant" });
      return { long, size: page.order.length };
    },

    inspect(c) {
      const f = only(c.target);
      return f.error ? f : { element: describe(f.hit, f.all) };
    },

    /** Closes a menu that was left open over the page, as Escape does. A dialog stays: it wants an answer. */
    escape() {
      const open = [...document.querySelectorAll("dialog[open],[aria-modal='true'],[role='dialog'],[role='alertdialog']")].some((n) => n.getClientRects().length && getComputedStyle(n).visibility !== "hidden" && !n.matches("[role='dialog']:not([aria-modal='true'])"));
      if (open) return { closed: false };
      const at = document.activeElement || document.body;
      for (const type of ["keydown", "keyup"]) at.dispatchEvent(new KeyboardEvent(type, { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }));
      return { closed: true };
    },
    point(c) {
      const f = only(c.target);
      if (f.error) return f;
      sayChange(f.hit.node);
      if (f.hit.shy) bringUp(f.hit.node);
      const p = pointAt(f.hit.hand || f.hit.node);
      if (!p.error) arm(f.hit.hand || f.hit.node);
      return p;
    },

    activate(c) {
      const f = only(c.target);
      if (f.error) return f;
      sayChange(f.hit.node);
      if (f.hit.shy) bringUp(f.hit.node);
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
      sayChange(f.hit.node);
      f.hit.node.focus();
      if (c.slow) await typeSlowly(f.hit.node, c.value);
      setValue(f.hit.node, c.value);
      return (f.hit.node.matches(EDITABLE) ? clean(f.hit.node.innerText) === clean(c.value) : f.hit.node.value === c.value) ? { ok: true } : { error: "value_rejected" };
    },

    /** What Enter does in a text field: tell the page's scripts, then send the form unless they said no. */
    enter(c) {
      const f = only(c.target);
      if (f.error) return f;
      const node = f.hit.node;
      if (f.hit.role !== "textbox") return { error: "not_a_textbox" };
      stayHere(node);
      node.focus();
      const key = (type) => node.dispatchEvent(new KeyboardEvent(type, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true }));
      const goOn = key("keydown") && key("keypress");
      sayChange();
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
      const pw = signInBox(els);
      const alone = els.some((e) => e.node.type === "password") ? null : nameStep(els);
      if (!pw && !alone) return { error: "no_login_form" };
      const form = (alone ? alone.user : pw).node.form;
      if (form && new URL(form.action || location.href, location.href).origin !== c.origin) return { error: "form_posts_elsewhere" };
      const same = els.filter((e) => e.node.form === form);
      const before = same.slice(0, same.indexOf(pw));
      const user = alone ? alone.user : before.filter((e) => e.role === "textbox").pop();
      const button = alone ? alone.button : same.find((e) => formMethod(e.node)) || same.find((e) => e.role === "button");
      if (!button || (!user && !c.second)) return { error: "no_login_form" };
      if (user) setValue(user.node, c.username);
      if (!alone) setValue(pw.node, c.password);
      const step = alone ? "name" : "password";
      if (c.activate) {
        button.node.click();
        return { ok: true, step };
      }
      const p = pointAt(button.node);
      if (!p.error) arm(button.node);
      return { ...p, step };
    },

    /** Privileged: puts the password of a new account into its form. It presses nothing. */
    new_password(c) {
      if (location.origin !== c.origin) return { error: "wrong_origin" };
      const boxes = newPasswords(collect(makeHiddenCheck()));
      const form = boxes[0]?.node.form;
      if (form && new URL(form.action || location.href, location.href).origin !== c.origin) return { error: "form_posts_elsewhere" };
      for (const b of boxes) if (b.node.value !== c.password) setValue(b.node, c.password);
      return { ok: true, boxes: boxes.length };
    },

    /** Holds back what the page sends over live connections (see hold.js), and tells how much was held back since the last call. */
    hold(c) {
      let held = 0;
      const hear = (e) => (held += Number(e.detail) || 0);
      for (const d of [document, ...[...document.querySelectorAll("iframe,frame")].map(frameOf).filter(Boolean)]) {
        d.addEventListener("agentsec:held", hear);
        d.dispatchEvent(new CustomEvent("agentsec:hold", { detail: c.on === undefined ? "" : c.on ? "on" : "off" }));
        d.removeEventListener("agentsec:held", hear);
      }
      return { held };
    },

    /** What this tab alone remembers of the site. Some shops keep the number of the cart there, so a second tab sees an empty one. */
    kept() {
      try {
        const all = JSON.stringify({ ...sessionStorage });
        return { origin: location.origin, all: all.length < 1e6 ? all : "{}" };
      } catch {
        return { origin: location.origin, all: "{}" }; // storage is switched off
      }
    },

    keep(c) {
      if (location.origin !== c.origin) return { ok: false };
      try {
        sessionStorage.clear();
        for (const [name, value] of Object.entries(JSON.parse(c.all))) sessionStorage.setItem(name, value);
        return { ok: true };
      } catch {
        return { ok: false };
      }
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
