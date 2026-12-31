// Runs the memory in this worker: Python, its database and the small language model. Nothing here uses the network.
import { loadPyodide } from "./runtime/pyodide.mjs";

const base = new URL("./runtime/", import.meta.url).href;
const get = async (name) => {
  const reply = await fetch(base + name);
  if (!reply.ok) throw new Error(`${name} is missing from the app`);
  return reply;
};

// Python waits for the model, which needs a browser that can pause WebAssembly. An older one gets the word rules.
async function model() {
  if (!("Suspending" in WebAssembly)) return null;
  const ort = await import("./runtime/ort.wasm.min.mjs");
  ort.env.wasm.numThreads = 1;
  ort.env.wasm.wasmPaths = base;
  const session = await ort.InferenceSession.create(new Uint8Array(await (await get("model.onnx")).arrayBuffer()));
  return async (ids, mask, rows, wide) => {
    const make = (bytes) => new ort.Tensor("int64", new BigInt64Array(bytes.toJs().slice().buffer), [rows, wide]);
    const given = { input_ids: make(ids), attention_mask: make(mask) };
    given.token_type_ids = new ort.Tensor("int64", new BigInt64Array(rows * wide), [rows, wide]);
    const out = (await session.run(given))[session.outputNames[0]].data;
    return new Uint8Array(out.buffer, out.byteOffset, out.byteLength);
  };
}

async function open() {
  const files = await (await get("files.json")).json();
  const [py, run, ...parts] = await Promise.all([loadPyodide({ indexURL: base }), model().catch(() => null),
    ...files.map(async (f) => (await get(f)).arrayBuffer())]);
  for (const p of parts) py.unpackArchive(p, "wheel");
  py.FS.mkdirTree("/memory");
  let save;
  try {
    const kept = await py.mountNativeFS("/memory", await (await navigator.storage.getDirectory()).getDirectoryHandle("memory", { create: true }));
    save = () => kept.syncfs();
  } catch {
    const sync = (load) => new Promise((ok, no) => py.FS.syncfs(load, (e) => (e ? no(e) : ok())));
    py.FS.mount(py.FS.filesystems.IDBFS, {}, "/memory");
    await sync(true);
    save = () => sync(false);
  }
  const phone = py.pyimport("second_memory.phone");
  let ready = null;
  if (run) {
    const { run_sync } = py.pyimport("pyodide.ffi");
    const [words, known] = await Promise.all(["words.json", "known.json"].map(async (f) => (await get(f)).text()));
    ready = phone.PhoneModel.shipped(words, known, py.runPython("lambda run, wait: lambda *a: wait(run(*a)).to_bytes()")(run, run_sync));
  }
  const app = phone.App.callKwargs("/memory", { model: ready });
  await save(); // the key exists before the first memory does
  // Only a browser that can pause WebAssembly has the first way, and only the model needs it.
  const ask = (name, ...given) => (ready ? app[name].callPromising(...given) : app[name](...given));
  return { ask, save };
}

const opened = open();
opened.then(() => postMessage({ ready: true }), (e) => postMessage({ failed: String(e.message || e).trim().split("\n").pop() }));

// One request at a time, and the answer goes out only after the change is saved.
let last = Promise.resolve();
let cold = true;
onmessage = ({ data }) => {
  last = last.then(async () => {
    try {
      const { ask, save } = await opened;
      const [status, reply] = JSON.parse(await ask("call", data.method, data.path, data.body || "{}"));
      if (data.method === "POST") await save();
      postMessage({ id: data.id, status, reply });
    } catch (e) {
      postMessage({ id: data.id, status: 500, reply: { error: String(e.message || e).trim().split("\n").pop() } });
    }
  });
  if (cold) { // the page shows first, then the model reads its examples
    cold = false;
    last = last.then(async () => (await opened).ask("warm_up")).catch(() => {});
  }
};
