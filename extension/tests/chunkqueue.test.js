import test from "node:test";
import assert from "node:assert/strict";
import { ChunkQueue, planResume } from "../lib/chunkqueue.js";

test("resume sends only what the server is missing", () => {
  const plan = planResume([0, 1, 2, 3], [0, 2]);
  assert.deepEqual(plan.send, [1, 3]);
  assert.deepEqual(plan.alreadyHave, [0, 2]);
  assert.deepEqual(plan.serverOnly, []);
});

test("resume copes with an empty or unknown server answer", () => {
  assert.deepEqual(planResume([0, 1], []).send, [0, 1]);
  assert.deepEqual(planResume([0, 1], undefined).send, [0, 1]);
  assert.deepEqual(planResume([0, 1], [0, 1, 2]).serverOnly, [2]);
});

test("duplicates and non-indices are ignored", () => {
  assert.deepEqual(planResume([1, 1, "2", -3, "x", 0.5], []).send, [1, 2]);
});

test("the queue tracks acknowledgement and pending parts", () => {
  const queue = new ChunkQueue({ maxChunks: 10 });
  queue.add({ index: 0, size: 10 });
  queue.add({ index: 1, size: 10 });
  queue.add({ index: 2, size: 10 });
  assert.deepEqual(queue.pending, [0, 1, 2]);
  queue.ack(1).ack(0);
  assert.deepEqual(queue.pending, [2]);
  assert.deepEqual(queue.counts, { total: 3, acked: 2, pending: 1 });
  assert.equal(queue.allAcked(), false);
  queue.ack(2);
  assert.equal(queue.allAcked(), true);
});

test("the server list wins over local guesses", () => {
  const queue = new ChunkQueue();
  queue.add({ index: 0 });
  queue.add({ index: 1 });
  queue.add({ index: 2 });
  queue.reconcile([0, 2]);
  assert.deepEqual(queue.pending, [1]);
  assert.equal(queue.isAcked(2), true);
});

test("completion needs every declared part", () => {
  const queue = new ChunkQueue();
  queue.add({ index: 0 }).ack(0).add({ index: 1 }).ack(1);
  assert.equal(queue.isComplete(2), true);
  assert.equal(queue.isComplete(3), false);
  assert.equal(queue.isComplete(0), false);
});

test("a chunk past the limit or with a bad index is refused", () => {
  const queue = new ChunkQueue({ maxChunks: 4 });
  assert.throws(() => queue.add({ index: 4 }), /past the server limit/);
  assert.throws(() => queue.add({ index: -1 }), /whole number/);
});

test("the same part twice with different bytes is refused", () => {
  const queue = new ChunkQueue();
  queue.add({ index: 0, sha256: "aa" });
  assert.throws(() => queue.add({ index: 0, sha256: "bb" }), /changed after it was recorded/);
  queue.add({ index: 0, sha256: "aa" });
});

test("coverage is the contiguous total from zero, or null for a gap", () => {
  const queue = new ChunkQueue();
  queue.add({ index: 0 }).add({ index: 2 });
  assert.equal(queue.coverage([]), null);
  assert.equal(queue.coverage([1]), 3);
  const full = new ChunkQueue();
  full.add({ index: 0 }).add({ index: 1 });
  assert.equal(full.coverage([]), 2);
  assert.equal(new ChunkQueue().coverage([]), 0);
});