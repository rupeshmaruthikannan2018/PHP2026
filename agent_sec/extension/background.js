// Opens the panel, and lifts the write block if the panel goes away mid-run.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;

if (api.sidePanel) api.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
else api.action.onClicked.addListener((tab) => {
  if (api.sidebarAction?.open) return api.sidebarAction.open();
  // Browsers without a side panel, on phones too: a small window, or else a tab.
  const url = api.runtime.getURL(`panel.html?tab=${tab.id}`);
  return api.windows?.create ? api.windows.create({ type: "popup", width: 420, height: 760, url }) : api.tabs.create({ url });
});

// The build that needs no program opens its panel once, so that nobody has to look for it.
api.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === "install" && !api.runtime.getManifest().permissions.includes("nativeMessaging")) api.tabs.create({ url: api.runtime.getURL("panel.html?welcome=1") });
});

async function dropRules() {
  const rules = await api.declarativeNetRequest.getSessionRules();
  if (rules.length) await api.declarativeNetRequest.updateSessionRules({ removeRuleIds: rules.map((r) => r.id) });
}

api.runtime.onConnect.addListener((port) => {
  if (port.name === "panel") port.onDisconnect.addListener(dropRules);
});
