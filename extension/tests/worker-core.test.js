import test from "node:test";
import assert from "node:assert/strict";
import { createWorker } from "../lib/worker.js";

const TOKEN = "myna_" + "a".repeat(43);
const SETTINGS = { serverUrl: "http://127.0.0.1:8000", model: "large-v3-turbo", language: "auto", expectedSpeakers: 0 };

// The same shape lib/store.js gives the worker, but in memory. A new worker
// built from this map is the "worker restarted, IndexedDB survived" case.
function memoryStore(initial = []) {
  const recordings = new Map();
  const chunks = new Map();
  for (const rec of initial) {
    const list = rec.chunks || [];
    recordings.set(rec.id, { ...rec, chunks: undefined });
    chunks.set(rec.id, list.map((chunk) => ({
      index: chunk.index,
      size: chunk.bytes.byteLength,
      sha256: chunk.sha256 || null,
      acked: Boolean(chunk.acked),
      bytes: chunk.bytes,
    })));
  }
  return {
    recordings,
    async putRecording(recording) { recordings.set(recording.id, { ...recording }); },
    async getRecording(id) { return recordings.get(id) || null; },
    async updateRecording(id, patch) {
      const current = recordings.get(id);
      if (!current) return null;
      const next = { ...current, ...patch };
      recordings.set(id, next);
      return next;
    },
    async listRecordings() {
      return [...recordings.values()].sort((a, b) => String(b.createdAt || "").localeCompare(String(a.createdAt || "")));
    },
    async deleteRecording(id) { recordings.delete(id); chunks.delete(id); },
    async listChunks(id) {
      return (chunks.get(id) || []).map((chunk) => ({ index: chunk.index, size: chunk.size, acked: chunk.acked, sha256: chunk.sha256 }));
    },
    async chunkStats(id) {
      const list = chunks.get(id) || [];
      const acked = list.filter((chunk) => chunk.acked).length;
      return { total: list.length, acked, pending: list.length - acked, bytes: list.reduce((sum, chunk) => sum + chunk.size, 0) };
    },
    async readChunk(id, index) {
      const chunk = (chunks.get(id) || []).find((entry) => entry.index === index);
      if (!chunk) throw new Error("Part " + index + " is missing");
      return chunk.bytes;
    },
    async markAcked(id, index, sha256) {
      const chunk = (chunks.get(id) || []).find((entry) => entry.index === index);
      if (chunk) {
        chunk.acked = true;
        if (sha256) chunk.sha256 = sha256;
      }
      return true;
    },
    async addChunk() {},
    async assembleBlob() { return new Blob([]); },
  };
}
function fakeChrome(options = {}) {
  const storage = new Map();
  const badge = { text: "", title: "", color: "" };
  const state = { offscreen: options.offscreenExists !== false, recording: options.offscreenRecording === undefined ? null : options.offscreenRecording };
  const alarmCalls = [];
  const alarmClears = [];
  const chrome = {
    storage: {
      local: {
        async get(defaults) {
          const out = {};
          for (const [key, fallback] of Object.entries(defaults)) out[key] = storage.has(key) ? storage.get(key) : fallback;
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
      onMessage: { addListener() {} },
      onInstalled: { addListener() {} },
      onStartup: { addListener() {} },
      async getContexts() { return state.offscreen ? [{ contextType: "OFFSCREEN_DOCUMENT" }] : []; },
      sendMessage(message, callback) {
        let reply = { ok: false, error: "unknown" };
        if (message.type === "state") reply = { ok: true, recording: state.recording };
        if (message.type === "stop") reply = { ok: true, chunks: 0, bytes: 0 };
        if (message.type === "start") reply = { ok: true };
        const delay = message.type === "stop" ? Number(options.stopDelayMs) || 0 : 0;
        setTimeout(() => callback(reply), delay);
      },
      lastError: undefined,
    },
    tabs: { onRemoved: { addListener() {} }, onUpdated: { addListener() {} } },
    permissions: { async contains() { return true; } },
    offscreen: {
      async hasDocument() { return state.offscreen; },
      async createDocument() { state.offscreen = true; },
      async closeDocument() { state.offscreen = false; },
    },
    tabCapture: { async getMediaStreamId() { return "stream-id"; } },
    alarms: {
      async create(name, info) { alarmCalls.push({ name, ...info }); },
      async clear(name) { alarmClears.push(name); },
      onAlarm: { addListener() {} },
    },
  };
  return { chrome, storage, badge, state, alarmCalls, alarmClears };
}
function seed(storage, extra = {}) {
  storage.set("token", TOKEN);
  storage.set("settings", { ...SETTINGS });
  storage.set("consent", { accepted: true, at: new Date().toISOString() });
  for (const [key, value] of Object.entries(extra)) storage.set(key, value);
}

function bytes(text) {
  return new TextEncoder().encode(text).buffer;
}

function jsonResponse(body, status = 200) {
  return new Response(body === undefined ? "" : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function apiFetch(options = {}) {
  const calls = { create: 0, get: 0, put: [], complete: [] };
  const impl = async (url, init = {}) => {
    const method = init.method || "GET";
    if (url.endsWith("/complete") && method === "POST") {
      calls.complete.push(JSON.parse(init.body));
      return jsonResponse({ job_id: "job1" });
    }
    if (url.includes("/chunks/") && method === "PUT") {
      calls.put.push(Number(url.slice(url.lastIndexOf("/") + 1)));
      if (options.putStatus) return jsonResponse({ detail: "refused" }, options.putStatus);
      return jsonResponse({ ok: true });
    }
    if (url.endsWith("/api/uploads") && method === "POST") {
      calls.create += 1;
      if (options.createStatus) return jsonResponse({ detail: "refused" }, options.createStatus);
      return jsonResponse(options.create || { id: "u1", max_chunks: 2000, max_chunk_bytes: 1000000 }, 201);
    }
    if (url.includes("/api/uploads/") && method === "GET") {
      calls.get += 1;
      if (options.getStatus) return jsonResponse({ detail: "refused" }, options.getStatus);
      return jsonResponse({ received: options.received || [] });
    }
    return jsonResponse({});
  };
  impl.calls = calls;
  return impl;
}

function activeRecording(patch = {}) {
  return {
    recordingId: "rec1",
    uploadId: "u1",
    serverUrl: SETTINGS.serverUrl,
    tabId: 7,
    title: "Lecture",
    startedAt: Date.now() - 5000,
    state: "recording",
    jobId: null,
    error: null,
    chunksSeen: 1,
    chunksAcked: 0,
    maxChunks: 2000,
    maxChunkBytes: 1000000,
    ...patch,
  };
}

function stoppedRecording() {
  return {
    id: "rec1",
    title: "Lecture",
    createdAt: new Date().toISOString(),
    stopped: true,
    uploadId: "u1",
    serverUrl: SETTINGS.serverUrl,
    jobId: null,
    error: null,
    maxChunks: 2000,
    chunks: [{ index: 0, bytes: bytes("hello world") }],
  };
}
test("status and stop answer while an upload is hanging", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([stoppedRecording()]);
  h.storage.set("active", activeRecording({ state: "uploading", chunksSeen: 1, chunksAcked: 0 }));
  const worker = createWorker({ chrome: h.chrome, store, apiTimeoutMs: 25, fetchImpl: () => new Promise(() => {}) });

  const flush = worker.scheduleFlush();
  const started = Date.now();
  const status = await worker.handleMessage({ type: "status" });
  const stop = await worker.handleMessage({ type: "stop" });
  const elapsed = Date.now() - started;

  assert.equal(status.ok, true);
  assert.equal(stop.ok, true);
  assert.ok(elapsed < 200, "control messages waited " + elapsed + "ms behind the upload");
  await flush;
});

test("a permanent upload error stops capture instead of going dark on a live recorder", async () => {
  for (const status of [404, 409, 413, 422]) {
    const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
    seed(h.storage);
    const store = memoryStore([{ ...stoppedRecording(), stopped: false }]);
    h.storage.set("active", activeRecording({ chunksSeen: 1, chunksAcked: 0 }));
    const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch({ getStatus: status }) });

    await worker.scheduleFlush();
    const active = h.storage.get("active");
    assert.equal(h.badge.text, "", "badge must clear once capture is ended (HTTP " + status + ")");
    assert.equal(h.state.offscreen, false, "the offscreen document must be closed (HTTP " + status + ")");
    assert.equal(active.state, "error", "state must not look like success (HTTP " + status + ")");
    assert.ok(active.error, "the reason must be shown (HTTP " + status + ")");
    assert.equal(store.recordings.get("rec1").abandoned, true);
  }
});
test("a stale recording after a crash is marked interrupted and Start is allowed", async () => {
  const h = fakeChrome({ offscreenExists: false, offscreenRecording: null });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false, chunks: [] }]);
  h.storage.set("active", activeRecording({ state: "recording" }));
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  await worker.onStartup();
  const active = h.storage.get("active");
  assert.equal(active.state, "uploading");
  assert.match(active.error, /Chrome closed/);
  assert.equal(store.recordings.get("rec1").stopped, true);
  assert.equal(store.recordings.get("rec1").interrupted, true);
  assert.equal(h.badge.text, "");

  await worker.scheduleFlush();
  const started = await worker.startRecording({ source: "popup", tabId: 8, title: "New lecture", url: "https://meet.google.com/x" });
  assert.equal(started.ok, true);
  assert.equal(h.storage.get("active").state, "recording");
});

test("the worker refuses to start without the stored acknowledgement", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: null });
  seed(h.storage);
  h.storage.delete("consent");
  const worker = createWorker({ chrome: h.chrome, store: memoryStore(), fetchImpl: apiFetch() });

  const refused = await worker.startRecording({ source: "popup", tabId: 7, title: "Lecture", url: "https://meet.google.com/x" });
  assert.equal(refused.ok, false);
  assert.match(refused.error, /Tick the box/);

  await worker.handleMessage({ type: "consent" });
  const started = await worker.startRecording({ source: "popup", tabId: 7, title: "Lecture", url: "https://meet.google.com/x" });
  assert.equal(started.ok, true);
});
test("an alarm after a worker restart resumes uploads from the stored chunks", async () => {
  const h = fakeChrome({ offscreenExists: false });
  seed(h.storage);
  const store = memoryStore([stoppedRecording()]);
  const fetchImpl = apiFetch();
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl });

  await worker.onAlarm({ name: "myna-upload-retry" });
  assert.deepEqual(fetchImpl.calls.put, [0]);
  assert.deepEqual(fetchImpl.calls.complete, [{ chunks: 1 }]);
  assert.equal(store.recordings.get("rec1").jobId, "job1");
});

test("stop resolves only after the offscreen recorder answered", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1", stopDelayMs: 30 });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false }]);
  h.storage.set("active", activeRecording());
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  const pending = worker.handleMessage({ type: "stop" });
  await new Promise((resolve) => setTimeout(resolve, 5));
  assert.equal(store.recordings.get("rec1").stopped, false, "the recording is not stopped until the recorder answers");
  await pending;
  assert.equal(store.recordings.get("rec1").stopped, true);
  assert.equal(h.badge.text, "");
});
test("retry alarms follow the exponential schedule up to the 60 s cap", async () => {
  const h = fakeChrome({ offscreenExists: false });
  seed(h.storage);
  const store = memoryStore([stoppedRecording()]);
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch({ getStatus: 503 }), now: () => 1000000 });

  const delays = [];
  for (let attempt = 0; attempt < 7; attempt += 1) {
    await worker.scheduleFlush();
    delays.push(h.alarmCalls[h.alarmCalls.length - 1].when - 1000000);
  }
  assert.deepEqual(delays, [1000, 2000, 4000, 8000, 16000, 32000, 60000]);
});

test("a successful flush clears the retry alarm and its counter", async () => {
  const h = fakeChrome({ offscreenExists: false });
  seed(h.storage);
  h.storage.set("retry", { attempt: 4 });
  const store = memoryStore([stoppedRecording()]);
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  await worker.scheduleFlush();
  assert.ok(h.alarmClears.includes("myna-upload-retry"));
  assert.equal(h.storage.get("retry"), null);
});

test("a storage quota failure stops the live recording instead of dropping chunks", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false, uploadId: null }]);
  h.storage.set("active", activeRecording());
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  const message = "This computer ran out of space for the recording, so Myna stopped.";
  await worker.handleMessage({ type: "recorder-error", recordingId: "rec1", message });
  const active = h.storage.get("active");
  assert.equal(active.error, message);
  assert.equal(active.state, "uploading");
  assert.equal(store.recordings.get("rec1").stopped, true);
  assert.equal(h.badge.text, "");
});
test("the live recording cannot be removed while it is recording", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false }]);
  h.storage.set("active", activeRecording());
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  const reply = await worker.handleMessage({ type: "forget-recording", recordingId: "rec1" });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /being captured/);
  assert.ok(store.recordings.has("rec1"));
});
test("removing the active but stopped recording cancels its retries", async () => {
  const h = fakeChrome({ offscreenExists: false });
  seed(h.storage);
  h.storage.set("retry", { attempt: 3 });
  const store = memoryStore([stoppedRecording()]);
  h.storage.set("active", activeRecording({ state: "uploading" }));
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  const reply = await worker.handleMessage({ type: "forget-recording", recordingId: "rec1" });
  assert.equal(reply.ok, true);
  assert.equal(store.recordings.has("rec1"), false);
  assert.equal(h.storage.get("active"), null);
  assert.ok(h.alarmClears.includes("myna-upload-retry"));
});
test("Stop ends a live recording while its upload is hanging", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false }]);
  h.storage.set("active", activeRecording());
  const worker = createWorker({ chrome: h.chrome, store, apiTimeoutMs: 25, fetchImpl: () => new Promise(() => {}) });

  const flush = worker.scheduleFlush();
  const started = Date.now();
  const reply = await worker.handleMessage({ type: "stop" });
  const elapsed = Date.now() - started;

  assert.equal(reply.ok, true);
  assert.ok(elapsed < 200, "Stop waited " + elapsed + "ms behind the upload");
  assert.equal(store.recordings.get("rec1").stopped, true);
  assert.equal(h.storage.get("active").state, "uploading");
  assert.equal(h.badge.text, "");
  await flush;
});
test("a refused token pauses uploads and resumes when the token is fixed", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false }]);
  h.storage.set("active", activeRecording({ state: "recording", chunksSeen: 1, chunksAcked: 0 }));
  h.badge.text = "REC";

  let authorised = false;
  const putCalls = [];
  const fetchImpl = async (url, init = {}) => {
    const method = init.method || "GET";
    if (url.includes("/api/uploads/") && method === "GET") {
      if (!authorised) return jsonResponse({ detail: "Not authenticated" }, 401);
      return jsonResponse({ received: [] });
    }
    if (url.includes("/chunks/") && method === "PUT") {
      putCalls.push(Number(url.slice(url.lastIndexOf("/") + 1)));
      return jsonResponse({ ok: true });
    }
    if (url.endsWith("/complete") && method === "POST") return jsonResponse({ job_id: "job1" });
    return jsonResponse({});
  };
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl });

  await worker.scheduleFlush();
  let active = h.storage.get("active");
  assert.equal(active.state, "recording", "capture must keep going after a refused token");
  assert.match(active.error, /token was refused/);
  assert.equal(h.state.offscreen, true, "capture must not be stopped");
  assert.equal(h.badge.text, "REC", "the indicator must stay on while capture runs");
  assert.notEqual(store.recordings.get("rec1").abandoned, true, "the recording must stay resumable");
  assert.deepEqual(putCalls, []);

  authorised = true;
  h.storage.set("token", TOKEN.slice(0, -1) + "b");
  await worker.onSettingsChanged();
  assert.deepEqual(putCalls, [0], "a fixed token resumes the upload at once");
  active = h.storage.get("active");
  assert.equal(active.state, "recording");
  assert.equal(active.error, null);

  await worker.handleMessage({ type: "stop" });
  await worker.scheduleFlush();
  assert.equal(store.recordings.get("rec1").jobId, "job1");
  assert.equal(h.storage.get("active").state, "done");
});

test("a permanent failure on an old recording leaves the live recording alone", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([stoppedRecording()]);
  const fetchImpl = async (url, init = {}) => {
    const method = init.method || "GET";
    if (url.endsWith("/api/uploads") && method === "POST") {
      return jsonResponse({ id: "u2", max_chunks: 2000, max_chunk_bytes: 1000000 }, 201);
    }
    if (url.includes("/api/uploads/u1") && method === "GET") return jsonResponse({ detail: "gone" }, 404);
    if (url.includes("/api/uploads/u2") && method === "GET") return jsonResponse({ received: [] });
    return jsonResponse({});
  };
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl });

  const started = await worker.startRecording({ source: "popup", tabId: 7, title: "Lecture 2", url: "https://meet.google.com/x" });
  assert.equal(started.ok, true);
  assert.equal(h.badge.text, "REC");

  await worker.scheduleFlush();
  const active = h.storage.get("active");
  assert.equal(store.recordings.get("rec1").abandoned, true, "the failed recording is the only one abandoned");
  assert.equal(active.recordingId, started.recordingId);
  assert.equal(active.state, "recording", "the live recording's state must not change");
  assert.equal(h.badge.text, "REC", "the live recording's badge must stay on");
  assert.equal(h.state.offscreen, true, "the live recording's capture must keep running");
});

test("a lost heartbeat marks the live recording interrupted and clears the badge", async () => {
  const h = fakeChrome({ offscreenExists: true, offscreenRecording: "rec1" });
  seed(h.storage);
  const store = memoryStore([{ ...stoppedRecording(), stopped: false, uploadId: null, chunks: [] }]);
  h.storage.set("active", activeRecording({ state: "recording" }));
  h.storage.set("heartbeat", { recordingId: "rec1", at: Date.now() - 60000 });
  h.badge.text = "REC";
  const worker = createWorker({ chrome: h.chrome, store, fetchImpl: apiFetch() });

  await worker.onAlarm({ name: "myna-heartbeat" });

  const active = h.storage.get("active");
  assert.equal(active.state, "uploading");
  assert.match(active.error, /helper stopped answering/);
  assert.equal(store.recordings.get("rec1").stopped, true);
  assert.equal(store.recordings.get("rec1").interrupted, true);
  assert.equal(h.badge.text, "", "the badge must not stay on for a dead recorder");
  assert.equal(h.state.offscreen, false, "capture must be ended");
});
