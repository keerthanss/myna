import test from "node:test";
import assert from "node:assert/strict";
import { ensureAudible, limitProblem, playbackRunning, stopSession, storageErrorMessage } from "../lib/recorder.js";

test("playback that stays suspended stops capture and says why", async () => {
  let closed = false;
  const stopped = [];
  const track = { stop() { stopped.push("track"); } };
  const context = {
    state: "suspended",
    async resume() {},
    async close() { closed = true; },
  };
  const stream = { getTracks() { return [track]; } };
  const result = await ensureAudible(context, stream);
  assert.equal(result.ok, false);
  assert.match(result.error, /speakers/);
  assert.equal(closed, true);
  assert.deepEqual(stopped, ["track"]);
});

test("playback that runs keeps the capture alive", async () => {
  let closed = false;
  const context = {
    state: "suspended",
    async resume() { this.state = "running"; },
    async close() { closed = true; },
  };
  const stream = { getTracks() { return [{ stop() {} }]; } };
  const result = await ensureAudible(context, stream);
  assert.equal(result.ok, true);
  assert.equal(closed, false);
  assert.equal(playbackRunning(context), true);
});

test("a resume that throws is treated as a playback failure", async () => {
  let closed = false;
  const context = {
    state: "suspended",
    async resume() { throw new Error("no activation"); },
    async close() { closed = true; },
  };
  const stream = { getTracks() { return [{ stop() {} }]; } };
  const result = await ensureAudible(context, stream);
  assert.equal(result.ok, false);
  assert.equal(closed, true);
});
test("stop on an already inactive recorder waits for the final chunk", async () => {
  let resolveFinal;
  const stoppedPromise = new Promise((resolve) => { resolveFinal = resolve; });
  const session = {
    recordingId: "rec1",
    recorder: { state: "inactive", requestData() { throw new Error("inactive"); }, stop() { throw new Error("inactive"); } },
    stoppedPromise,
    chunkCount: 0,
    bytes: 0,
  };
  let settled = false;
  const pending = stopSession(session).then((value) => { settled = true; return value; });
  await Promise.resolve();
  assert.equal(settled, false, "stop must not resolve before onstop drains the write chain");
  resolveFinal({ ok: true, chunks: 3, bytes: 300 });
  const result = await pending;
  assert.equal(settled, true);
  assert.equal(result.chunks, 3);
});

test("stop asks an active recorder to stop and returns its promise", async () => {
  let requested = false;
  let stopped = false;
  let resolveFinal;
  const stoppedPromise = new Promise((resolve) => { resolveFinal = resolve; });
  const recorder = {
    state: "recording",
    requestData() { requested = true; },
    stop() { stopped = true; },
  };
  const session = { recorder, stoppedPromise, chunkCount: 0, bytes: 0 };
  const pending = stopSession(session);
  assert.equal(requested, true);
  assert.equal(stopped, true);
  resolveFinal({ ok: true, chunks: 1, bytes: 10 });
  assert.deepEqual(await pending, { ok: true, chunks: 1, bytes: 10 });
});

test("a part at the server limit is refused before it is written", () => {
  assert.match(limitProblem({ index: 20, size: 100, maxChunks: 20 }), /limit of 20 parts/);
  assert.equal(limitProblem({ index: 19, size: 100, maxChunks: 20 }), "");
  assert.match(limitProblem({ index: 0, size: 101, maxChunkBytes: 100 }), /bigger than the server accepts/);
  assert.equal(limitProblem({ index: 0, size: 100, maxChunkBytes: 100 }), "");
});

test("quota and storage failures are explained in plain words", () => {
  const quota = Object.assign(new Error("disk full"), { name: "QuotaExceededError" });
  assert.match(storageErrorMessage(quota), /ran out of space/);
  assert.match(storageErrorMessage(new Error("weird failure")), /couldn't save part/);
});
test("a resume that never settles times out, stops capture and says what to do", async () => {
  let closed = false;
  const stopped = [];
  const context = {
    state: "suspended",
    resume() { return new Promise(() => {}); },
    async close() { closed = true; },
  };
  const stream = { getTracks() { return [{ stop() { stopped.push("track"); } }]; } };
  const started = Date.now();
  const result = await ensureAudible(context, stream, { timeoutMs: 20 });
  assert.equal(result.ok, false);
  assert.match(result.error, /Press Start again/);
  assert.equal(closed, true);
  assert.deepEqual(stopped, ["track"]);
  assert.ok(Date.now() - started < 500, "the timeout must not hang the start");
});
