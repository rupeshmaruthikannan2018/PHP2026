// Opens the agent, as a small window of its own or beside the page, and lifts the write block if it goes away mid-run.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;
const PANEL = api.runtime.getURL("panel.html");

/** The user's choice in Settings. The browser opens its side panel itself, so it is told beforehand. */
async function settle() {
  const { home } = await api.storage.local.get("home");
  await api.sidePanel?.setPanelBehavior({ openPanelOnActionClick: home === "side" });
  return home;
}
settle();
let beside = false; // known before the click: Firefox opens its sidebar only straight after one
api.storage.local.get("home").then(({ home }) => (beside = home === "side"));
api.storage.onChanged.addListener((change) => {
  if (!change.home) return;
  beside = change.home.newValue === "side";
  settle();
});

let opening = null;
async function popup(tab) {
  if (!api.windows?.create) return api.tabs.create({ url: `${PANEL}?tab=${tab.id}` }); // on phones
  const [there] = await api.tabs.query({ url: `${PANEL}?popup=1*` });
  if (there) return api.windows.update(there.windowId, { focused: true, state: "normal" }); // it may be in the middle of a task
  const page = await api.windows.get(tab.windowId).catch(() => null);
  const size = { width: 420, height: Math.min(720, page?.height || 720) };
  const place = page?.width ? { left: Math.max(0, page.left + page.width - size.width - 24), top: Math.max(0, page.top + 72) } : {};
  const open = (more) => api.windows.create({ type: "popup", url: `${PANEL}?popup=1&window=${tab.windowId}`, ...size, ...more });
  return open(place).catch(() => open({})); // a browser may refuse a place that is partly off the screen
}

api.action.onClicked.addListener((tab) => {
  if (beside && api.sidebarAction?.open) return api.sidebarAction.open();
  opening ||= popup(tab).finally(() => (opening = null)); // a double click opens one window
});

// The build that needs no program opens its panel once, so that nobody has to look for it.
api.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === "install" && !api.runtime.getManifest().permissions.includes("nativeMessaging")) api.tabs.create({ url: `${PANEL}?welcome=1` });
});

async function dropRules() {
  const rules = await api.declarativeNetRequest.getSessionRules();
  if (rules.length) await api.declarativeNetRequest.updateSessionRules({ removeRuleIds: rules.map((r) => r.id) });
}

api.runtime.onConnect.addListener((port) => {
  if (port.name === "panel") port.onDisconnect.addListener(dropRules);
});
