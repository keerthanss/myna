import test from "node:test";
import assert from "node:assert/strict";

import {
  chunkBounds,
  chunkCount,
  missingIndices,
  receivedBytes,
  toHex,
  uploadChunkSize,
} from "../../server/web/js/plan.js";

test("chunkCount rounds up and rejects bad input", () => {
  assert.equal(chunkCount(0, 10), 0);
  assert.equal(chunkCount(1, 10), 1);
  assert.equal(chunkCount(10, 10), 1);
  assert.equal(chunkCount(11, 10), 2);
  assert.throws(() => chunkCount(-1, 10), RangeError);
  assert.throws(() => chunkCount(10, 0), RangeError);
});

test("chunkBounds covers the tail chunk exactly", () => {
  assert.deepEqual(chunkBounds(0, 25, 10), { start: 0, end: 10 });
  assert.deepEqual(chunkBounds(2, 25, 10), { start: 20, end: 25 });
  assert.deepEqual(chunkBounds(3, 25, 10), { start: 30, end: 25 });
});

test("missingIndices returns what the server does not have", () => {
  assert.deepEqual(missingIndices([], 3), [0, 1, 2]);
  assert.deepEqual(missingIndices([0, 2], 4), [1, 3]);
  assert.deepEqual(missingIndices([0, 1, 2, 3], 4), []);
});

test("receivedBytes counts only stored chunks", () => {
  assert.equal(receivedBytes([], 25, 10), 0);
  assert.equal(receivedBytes([0, 1], 25, 10), 20);
  assert.equal(receivedBytes([0, 1, 2], 25, 10), 25);
});

test("uploadChunkSize caps at four megabytes", () => {
  assert.equal(uploadChunkSize(16 * 1024 * 1024), 4 * 1024 * 1024);
  assert.equal(uploadChunkSize(1024), 1024);
  assert.equal(uploadChunkSize(0), 4 * 1024 * 1024);
});

test("toHex formats SHA-256 style digests", () => {
  assert.equal(toHex(new Uint8Array([0, 1, 15, 16, 255])), "00010f10ff");
  assert.equal(
    toHex(new Uint8Array([0xde, 0xad, 0xbe, 0xef])),
    "deadbeef",
  );
});