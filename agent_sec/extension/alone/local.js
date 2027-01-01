/*
 * The extension without any program beside it: starts the agent in a worker of this
 * panel, keeps the NVIDIA key and the logins encrypted, and sends the model requests.
 */
"use strict";
(() => {
  const MODELS = "https://integrate.api.nvidia.com/v1";
  const PATHS = ["/models", "/chat/completions"];
  const store = chrome.storage.local;
  let worker = null;
  let key = "";

  // ------------------------------------------------------------- secrets

  /** A key that this browser profile can use but nobody can read out. */
  function lock() {
    return new Promise((ok, no) => {
      const open = indexedDB.open("secrets", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("keys");
      open.onerror = () => no(open.error);
      open.onsuccess = async () => {
        const db = open.result;
        const made = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
        const t = db.transaction("keys", "readwrite");
        const keys = t.objectStore("keys");
        const old = keys.get("main");
        old.onsuccess = () => old.result || keys.put(made, "main");
        t.onerror = () => no(t.error);
        t.oncomplete = () => {
          db.close();
          ok(old.result || made);
        };
      };
    });
  }

  async function keep(name, text) {
    if (!text) return store.remove(name);
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const data = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await lock(), new TextEncoder().encode(text));
    await store.set({ [name]: { iv: [...iv], data: [...new Uint8Array(data)] } });
  }

  async function read(name) {
    const { [name]: kept } = await store.get(name);
    if (!kept) return "";
    try {
      return new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: new Uint8Array(kept.iv) }, await lock(), new Uint8Array(kept.data)));
    } catch {
      return ""; // written by another profile: ask for it again
    }
  }

  // --------------------------------------------------------------- worker

  async function ask({ method, path, body, timeout }) {
    if (!PATHS.includes(path)) return { error: "unknown address" };
    try {
      const r = await fetch(MODELS + path, {
        method, body: body || undefined, redirect: "error", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(timeout * 1000),
        headers: { Authorization: `Bearer ${key}`, Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
      });
      return { status: r.status, body: r.status === 200 ? await r.text() : "" };
    } catch (e) {
      return { error: e.name === "TimeoutError" ? "no answer in time" : "no connection" };
    }
  }

  const handlers = {
    async http(m) {
      worker.postMessage({ type: "http_result", id: m.id, reply: JSON.stringify(await ask(m)) });
    },
    logins: ({ text }) => keep("logins", text),
    file({ name, data }) {
      const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([data])), download: name });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
    },
  };

  globalThis.agentInside = {
    send: (m) => worker?.postMessage(m),
    async connect(receive, failed) {
      await store.setAccessLevel?.({ accessLevel: "TRUSTED_CONTEXTS" }); // nothing that runs in a page may read it
      key = await read("key");
      worker = new Worker("agent.mjs", { type: "module" });
      worker.onerror = (e) => failed(e.message || "the agent could not be loaded");
      worker.onmessage = ({ data: m }) => {
        if (m.to === "panel") receive(m.message);
        else if (m.to === "failed") failed(m.text);
        else handlers[m.to](m);
      };
      worker.postMessage({ type: "boot", logins: await read("logins"), hasKey: Boolean(key) });
    },
    async setKey(text) {
      key = text;
      await keep("key", text);
      worker.postMessage({ type: "key", has: Boolean(text) });
    },
  };
})();
