// Runs among the page's own scripts. A live connection (WebSocket, WebRTC, WebTransport) is no request, so the
// browser's write block does not see what a button sends over it. While `on`, such messages are held back and counted.
// It guards against a button that does more than it says, not against a site that attacks its own visitors:
// such a site needs no button.
"use strict";
(() => {
  const mark = Symbol.for("agentsec:hold");
  if (document[mark]) return;
  Object.defineProperty(document, mark, { value: true });
  let on = false;
  let held = 0;
  /** Signs of life that connections send on their own. */
  const beat = (d) => typeof d === "string" ? d.length < 3 || (d.length < 200 && /ping|pong|heart-?beat|keep-?alive/i.test(d)) : (d?.byteLength ?? d?.size ?? 9) < 3;
  const wrap = (kind, name, result) => {
    const real = globalThis[kind]?.prototype?.[name];
    if (typeof real !== "function") return;
    globalThis[kind].prototype[name] = function (...sent) {
      if (!on || (name === "send" && beat(sent[0]))) return Reflect.apply(real, this, sent);
      held++;
      return result?.();
    };
  };
  const no = () => Promise.reject(new DOMException("held back", "InvalidStateError"));
  wrap("WebSocket", "send");
  wrap("RTCDataChannel", "send");
  wrap("WebTransport", "createUnidirectionalStream", no);
  wrap("WebTransport", "createBidirectionalStream", no);
  document.addEventListener("agentsec:hold", (e) => {
    document.dispatchEvent(new CustomEvent("agentsec:held", { detail: String(held) }));
    held = 0;
    if (e.detail) on = e.detail === "on";
  });
})();
