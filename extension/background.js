// Wires the real Chrome globals to the worker factory. All logic lives in
// lib/worker.js so it can be driven by tests.

import { createWorker } from "./lib/worker.js";
import * as store from "./lib/store.js";

const worker = createWorker({ chrome, store });

chrome.runtime.onMessage.addListener(worker.onMessage);
// Saving a new token (or server address) in Options resumes a paused upload
// straight away instead of waiting for the next retry alarm.
if (chrome.storage && chrome.storage.onChanged) {
  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName !== "local" || !changes) return;
    if (changes.token || changes.settings) void worker.onSettingsChanged();
  });
}
chrome.runtime.onInstalled.addListener(() => {
  void worker.onInstalled();
});
chrome.runtime.onStartup.addListener(() => {
  void worker.onStartup();
});
chrome.tabs.onRemoved.addListener((tabId) => {
  void worker.onTabRemoved(tabId);
});
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  void worker.onTabUpdated(tabId, changeInfo);
});
if (chrome.alarms && chrome.alarms.onAlarm) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    void worker.onAlarm(alarm);
  });
}