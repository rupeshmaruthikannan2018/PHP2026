/*
 * The app's side of the panel: starts the agent in a worker and carries its
 * requests to the Android code (`Native`), which owns the key and the pages.
 */
"use strict";
(() => {
  const calls = new Map();
  let count = 0;
  let worker = null;

  const native = (method, params = {}) =>
    new Promise((ok, no) => {
      calls.set(++count, { ok, no });
      Native.call(count, method, JSON.stringify(params));
    });
  globalThis.__fromApp = (id, error, result) => {
    const c = calls.get(id);
    calls.delete(id);
    if (error) c?.no(new Error(error));
    else c?.ok(result);
  };

  const handlers = {
    async http({ id, method, path, body, timeout }) {
      const reply = await native("model", { method, path, body, timeout }).catch((e) => ({ error: e.message }));
      worker.postMessage({ type: "http_result", id, reply: JSON.stringify(reply) });
    },
    logins: ({ text }) => native("keep_logins", { text }),
    file({ name, data }) {
      let s = "";
      for (let i = 0; i < data.length; i += 8192) s += String.fromCharCode(...data.subarray(i, i + 8192));
      return native("save_file", { name, data: btoa(s) });
    },
  };

  globalThis.agentApp = {
    native,
    send: (m) => worker?.postMessage(m),
    async connect(receive, failed) {
      const saved = await native("saved");
      worker = new Worker("agent.mjs", { type: "module" });
      worker.onerror = (e) => failed(e.message || "the agent could not be loaded");
      worker.onmessage = ({ data: m }) => {
        if (m.to === "panel") receive(m.message);
        else if (m.to === "failed") failed(m.text);
        else handlers[m.to](m);
      };
      worker.postMessage({ type: "boot", logins: saved.logins, hasKey: saved.has_key });
    },
    async setKey(key) {
      await native("set_key", { key });
      worker.postMessage({ type: "key", has: Boolean(key) });
    },
  };
})();
