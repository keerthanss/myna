import test from "node:test";
import assert from "node:assert/strict";
import { uploadPendingChunks } from "../lib/uploader.js";

const SHA_HELLO = "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9";

function fakeStore(chunks, options = {}) {
  const states = chunks.map((chunk) => ({ acked: false, ...chunk }));
  const recording = {
    id: "rec1",
    uploadId: "u1",
    serverUrl: "http://127.0.0.1:8000",
    title: "Lecture",
    stopped: options.stopped !== false,
    jobId: null,
  };
  return {
    recording,
    states,
    async getRecording() { return recording; },
    async listChunks() { return states.map((chunk) => ({ index: chunk.index, size: chunk.body.length, acked: chunk.acked })); },
    async readChunk(recordingId, index) {
      const chunk = states.find((entry) => entry.index === index);
      return new TextEncoder().encode(chunk.body).buffer;
    },
    async markAcked(recordingId, index) {
      states.find((entry) => entry.index === index).acked = true;
      return true;
    },
    async chunkStats() {
      const acked = states.filter((chunk) => chunk.acked).length;
      return { total: states.length, acked, pending: states.length - acked, bytes: 0 };
    },
    async updateRecording(recordingId, patch) { Object.assign(recording, patch); },
  };
}

function fakeApi(serverReceived) {
  const calls = { chunks: [], complete: [], get: 0 };
  return {
    calls,
    async getUpload() { calls.get += 1; return { id: "u1", received: [...serverReceived] }; },
    async putChunk(uploadId, index, bytes, sha256) { calls.chunks.push({ index, sha256 }); },
    async complete(uploadId, chunks) { calls.complete.push({ uploadId, chunks }); return { job_id: "job1" }; },
  };
}

test("a resumed upload sends only the parts the server lacks", async () => {
  const store = fakeStore([
    { index: 0, body: "hello world" },
    { index: 1, body: "middle" },
    { index: 2, body: "hello world" },
    { index: 3, body: "last" },
  ]);
  const api = fakeApi([0, 2]);
  const result = await uploadPendingChunks({ api, store, recordingId: "rec1", sleep: async () => {} });
  assert.deepEqual(api.calls.chunks.map((chunk) => chunk.index), [1, 3]);
  assert.equal(api.calls.get, 1);
  assert.equal(api.calls.complete.length, 1);
  assert.deepEqual(api.calls.complete[0], { uploadId: "u1", chunks: 4 });
  assert.equal(result.jobId, "job1");
  assert.equal(api.calls.complete.length, 1);
});
test("the SHA-256 sent with a part matches its bytes", async () => {
  const store = fakeStore([{ index: 0, body: "hello world" }]);
  const api = fakeApi([]);
  await uploadPendingChunks({ api, store, recordingId: "rec1", sleep: async () => {} });
  assert.equal(api.calls.chunks[0].sha256, SHA_HELLO);
});

test("nothing is completed while the recording is still running", async () => {
  const store = fakeStore([{ index: 0, body: "a" }], { stopped: false });
  const api = fakeApi([]);
  const result = await uploadPendingChunks({ api, store, recordingId: "rec1", sleep: async () => {} });
  assert.equal(api.calls.complete.length, 0);
  assert.equal(result.jobId, null);
  assert.equal(result.acked, 1);
});

test("a failed part is retried with the backoff schedule", async () => {
  const store = fakeStore([{ index: 0, body: "hello world" }]);
  const sent = [];
  let failures = 2;
  const flaky = {
    async getUpload() { return { received: [] }; },
    async putChunk(uploadId, index, bytes, sha256) {
      if (failures > 0) {
        failures -= 1;
        throw Object.assign(new Error("busy"), { status: 503, retryable: true });
      }
      sent.push({ index, sha256 });
    },
    async complete() { return { job_id: "job1" }; },
  };
  const delays = [];
  await uploadPendingChunks({ api: flaky, store, recordingId: "rec1", sleep: async (ms) => { delays.push(ms); }, maxAttempts: 5 });
  assert.deepEqual(delays, [1000, 2000]);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].sha256, SHA_HELLO);
});

test("a missing local recording is reported in plain words", async () => {
  const store = { async getRecording() { return null; } };
  await assert.rejects(
    () => uploadPendingChunks({ api: {}, store, recordingId: "gone" }),
    /isn't on this computer/,
  );
});

test("a gap in the parts is reported instead of declaring a broken completion", async () => {
  const store = fakeStore([{ index: 0, body: "a" }, { index: 2, body: "c" }]);
  const api = fakeApi([]);
  await assert.rejects(
    () => uploadPendingChunks({ api, store, recordingId: "rec1", sleep: async () => {} }),
    /missing on this computer/,
  );
  assert.equal(api.calls.complete.length, 0);
});

test("a part past the server's chunk limit is refused before it is sent", async () => {
  const store = fakeStore([{ index: 0, body: "a" }, { index: 1, body: "b" }, { index: 2, body: "c" }]);
  store.recording.maxChunks = 2;
  const api = fakeApi([]);
  await assert.rejects(
    () => uploadPendingChunks({ api, store, recordingId: "rec1", sleep: async () => {} }),
    /server won't accept/,
  );
  assert.equal(api.calls.chunks.length, 0);
});