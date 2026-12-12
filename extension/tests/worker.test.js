import test from "node:test";
import assert from "node:assert/strict";

// The service worker is driven through a fake chrome.* so its wiring is covered
// without a browser. IndexedDB is never touched on these paths.

function fakeChrome() {
  const storage = new Map();
  const listeners = { message: null, removed: null, updated: null, installed: null, startup: null };
  const badge = { text: "", title: "", color: "" };
  const chrome = {
    storage: {
      local: {
        async get(defaults) {
          const out = {};
          for (const [key, fallback] of Object.entries(defaults)) {
            out[key] = storage.has(key) ? storage.get(key) : fallback;
          }
          return out;
        },
        async set(values) {
          for (const [key, value] of Object.entries(values)) storage.set(key, value);
        },
      },
    },
    action: {
      async setBadgeBackgroundColor({ color }) { badge.color = color; },
      async setBadgeText({ text }) { badge.text = text; },
      async setTitle({ title }) { badge.title = title; },
    },
    runtime: {
      onMessage: { addListener(fn) { listeners.message = fn; } },
      onInstalled: { addListener(fn) { listeners.installed = fn; } },
      onStartup: { addListener(fn) { listeners.startup = fn; } },
      async sendMessage() { return { ok: false, error: "no offscreen document in this test" }; },
      lastError: undefined,
    },
    tabs: {
      onRemoved: { addListener(fn) { listeners.removed = fn; } },
      onUpdated: { addListener(fn) { listeners.updated = fn; } },
    },
    permissions: { async contains() { return true; } },
    offscreen: { async hasDocument() { return false; }, async createDocument() {} },
  };
  return { chrome, storage, listeners, badge };
}

const harness = fakeChrome();
globalThis.chrome = harness.chrome;
await import("../background.js");

function ask(message) {
  return new Promise((resolve) => {
    const keep = harness.listeners.message({ target: "worker", ...message }, {}, resolve);
    assert.equal(keep, true);
  });
}
test("the worker answers a status request before anything is recorded", async () => {
  const status = await ask({ type: "status" });
  assert.equal(status.ok, true);
  assert.equal(status.state, "idle");
  assert.equal(status.hasToken, false);
  assert.equal(status.consentAccepted, false);
  assert.equal(status.jobPage, null);
});

test("recording without a token is refused in plain words", async () => {
  const reply = await ask({ type: "start", tabId: 7, title: "Lecture", url: "https://meet.google.com/abc-defg" });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /token/);
});

test("consent is remembered once given", async () => {
  assert.equal((await ask({ type: "consent" })).ok, true);
  const status = await ask({ type: "status" });
  assert.equal(status.consentAccepted, true);
});

test("a chrome:// tab is refused before any server call", async () => {
  harness.storage.set("token", "myna_" + "a".repeat(43));
  const reply = await ask({ type: "start", tabId: 7, title: "Settings", url: "chrome://settings" });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /Chrome won't let extensions record/);
});

test("unknown requests are reported, not thrown", async () => {
  const reply = await ask({ type: "nonsense" });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /Unknown request/);
});

test("messages meant for the offscreen document are ignored here", async () => {
  const keep = harness.listeners.message({ target: "offscreen", type: "start" }, {}, () => {});
  assert.equal(keep, false);
});
