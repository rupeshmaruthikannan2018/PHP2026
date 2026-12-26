// Runs the Python agent in this worker. The page that started it passes messages on.
import { loadPyodide } from "./runtime/pyodide.mjs";

const post = (to, data) => self.postMessage({ to, ...data });
const waiting = new Map();
let calls = 0;
let agent = null;
const early = [];

self.onmessage = async ({ data: m }) => {
  if (m.type === "boot") return boot(m);
  if (m.type === "http_result") {
    waiting.get(m.id)?.(m.reply);
    waiting.delete(m.id);
  } else if (agent) agent.receive(JSON.stringify(m));
  else early.push(m);
};

async function boot({ logins, hasKey }) {
  try {
    const base = new URL("./runtime/", import.meta.url).href;
    const { wheels } = await (await fetch(`${base}files.json`)).json();
    const [py, ...parts] = await Promise.all([loadPyodide({ indexURL: base }), ...wheels.map(async (w) => (await fetch(base + w)).arrayBuffer())]);
    for (const p of parts) py.unpackArchive(p, "wheel");
    const { FS } = py;
    const sync = (load) => new Promise((ok, no) => FS.syncfs(load, (e) => (e ? no(e) : ok())));
    FS.mkdirTree("/agent");
    FS.mount(FS.filesystems.IDBFS, {}, "/agent");
    await sync(true);
    let last = Promise.resolve();
    const bridge = {
      post: (text) => post("panel", { message: JSON.parse(text) }),
      // One at a time: a write that starts while another runs must not be lost.
      persist: () => (last = last.catch(() => {}).then(() => sync(false))),
      http: (method, path, body, timeout) => new Promise((ok) => {
        waiting.set(++calls, ok);
        post("http", { id: calls, method, path, body, timeout });
      }),
      keep_logins: (text) => post("logins", { text }),
      save_file: (name, bytes) => post("file", { name, data: bytes.toJs() }),
    };
    agent = py.pyimport("agentsec.embedded").Agent(bridge, "/agent", logins, hasKey);
    await agent.ready();
    for (const m of early.splice(0)) agent.receive(JSON.stringify(m));
  } catch (e) {
    post("failed", { text: String(e.message || e).trim().split("\n").pop() });
  }
}
