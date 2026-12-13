import test from "node:test";
import assert from "node:assert/strict";

import {
  recoveryIndices,
  UploadQueue,
} from "../../server/web/js/record-queue.js";

test("UploadQueue tracks pieces, duplicates and the next one to send", () => {
  const queue = new UploadQueue(15000);
  queue.add(0);
  queue.add(1);
  queue.add(1);
  queue.add(2);
  assert.equal(queue.size, 3);
  assert.equal(queue.next(), 0);
  assert.deepEqual(queue.pending(), [0, 1, 2]);
  assert.equal(queue.complete(), false);

  queue.markSent(0);
  assert.equal(queue.next(), 1);
  assert.deepEqual(queue.pending(), [1, 2]);
  assert.equal(queue.uploadedSeconds(), 15);
});

test("UploadQueue reports each piece's own end time, not index times", () => {
  const queue = new UploadQueue(15000);
  queue.add(0, 12.5);
  queue.add(1, 24.75);
  queue.add(2, 40);
  queue.markSent(0);
  assert.equal(queue.uploadedSeconds(), 12.5);
  queue.markSent(2);
  assert.equal(queue.uploadedSeconds(), 12.5);
  queue.markSent(1);
  assert.equal(queue.uploadedSeconds(), 40);
});

test("UploadQueue retries with growing delays and resets on success", () => {
  const queue = new UploadQueue();
  queue.add(4);
  queue.markFailed(4);
  assert.equal(queue.retryDelay(4), 2000);
  queue.markFailed(4);
  assert.equal(queue.retryDelay(4), 4000);
  queue.markSent(4);
  assert.equal(queue.retryDelay(4), 1000);
  assert.equal(queue.next(), null);
  assert.equal(queue.complete(), true);
});

test("UploadQueue rejects impossible indices", () => {
  const queue = new UploadQueue();
  assert.throws(() => queue.add(-1), RangeError);
  assert.throws(() => queue.add(1.5), RangeError);
  assert.equal(queue.size, 0);
});

test("recoveryIndices plans an IndexedDB resume from the server's list", () => {
  const local = [0, 1, 2, 3];
  assert.deepEqual(recoveryIndices(local, [0, 2]), [1, 3]);
  assert.deepEqual(recoveryIndices(local, [0, 1, 2, 3]), []);
  assert.deepEqual(recoveryIndices(local, null), [0, 1, 2, 3]);
  assert.deepEqual(recoveryIndices([], [0, 1]), []);
  assert.deepEqual(recoveryIndices([0, 1], []), [0, 1]);
});
