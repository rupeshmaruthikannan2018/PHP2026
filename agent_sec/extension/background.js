// Opens the panel, and lifts the write block if the panel goes away mid-run.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;

if (api.sidePanel) api.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
else api.action.onClicked.addListener(() => api.sidebarAction.open());

async function dropRules() {
  const rules = await api.declarativeNetRequest.getSessionRules();
  if (rules.length) await api.declarativeNetRequest.updateSessionRules({ removeRuleIds: rules.map((r) => r.id) });
}

api.runtime.onConnect.addListener((port) => {
  if (port.name === "panel") port.onDisconnect.addListener(dropRules);
});
