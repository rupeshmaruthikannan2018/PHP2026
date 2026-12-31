"use strict";
// Loaded before app.js: answers the page's requests from the worker instead of a web server.
(() => {
  history.replaceState(null, "", location.pathname + "#token=this-phone");
  const worker = new Worker("/worker.mjs", { type: "module" });
  const waiting = new Map();
  let calls = 0;
  const cover = document.getElementById("opening");
  worker.onmessage = ({ data }) => {
    if (data.ready) cover.remove();
    else if (data.failed) cover.textContent = "Your memory could not be opened: " + data.failed;
    else {
      waiting.get(data.id)({ ok: data.status === 200, status: data.status, json: async () => data.reply });
      waiting.delete(data.id);
    }
  };
  worker.onerror = () => { cover.textContent = "This phone's web viewer is too old. Update Android System WebView in the Play Store."; };
  window.fetch = (path, options = {}) => new Promise((ok) => {
    waiting.set(++calls, ok);
    worker.postMessage({ id: calls, method: options.method || "GET", path, body: options.body });
  });

  const phone = window.Phone; // the app's own bridge; missing when the page is tested in a browser
  if (!phone) return;
  const saving = new Map();
  window.Native = {
    save: (name, text) => new Promise((ok, no) => {
      saving.set(++calls, (done) => (done ? ok() : no(new Error("It was not saved."))));
      phone.save(calls, name, text);
    }),
    // Opens the phone's calendar with the entry filled in. Nothing is added until the owner saves it there.
    calendar: async (title, at, hasTime, every) => {
      if (!phone.calendar(title, String(at), hasTime, { week: "FREQ=WEEKLY", month: "FREQ=MONTHLY", year: "FREQ=YEARLY" }[every] || "")) {
        throw new Error("There is no calendar app on this phone.");
      }
    },
    // Asks for the phone's own screen lock whenever the app comes back. Android checks it; this app never sees it.
    locked: () => phone.locked(),
    lock: (on) => phone.lock(on),
  };
  window.onSaved = (id, done) => { saving.get(id)?.(done); saving.delete(id); };
  // Text that another app shared. It counts as outside text until the owner says otherwise.
  window.onShared = () => {
    const text = phone.shared();
    if (!text) return;
    document.querySelector("[data-view=home]").click();
    document.getElementById("text").value = text.slice(0, 20000);
    document.getElementById("origin").value = "web";
    document.querySelector("#box details").open = true;
  };
  window.onBack = () => {
    const open = document.querySelector("dialog[open]");
    if (open) open.close("no");
    else if (document.getElementById("home").hidden) document.querySelector("[data-view=home]").click();
    else phone.leave();
  };
  addEventListener("load", () => window.onShared());
})();
