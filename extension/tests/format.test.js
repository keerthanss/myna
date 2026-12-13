import test from "node:test";
import assert from "node:assert/strict";
import { formatBytes, formatElapsed, formatParts } from "../lib/format.js";

test("elapsed time reads like a recorder", () => {
  assert.equal(formatElapsed(0), "0:00");
  assert.equal(formatElapsed(59000), "0:59");
  assert.equal(formatElapsed(61000), "1:01");
  assert.equal(formatElapsed(3600000), "1:00:00");
  assert.equal(formatElapsed(-5), "0:00");
});

test("sizes and part counts are plain words", () => {
  assert.equal(formatBytes(500), "500 bytes");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatBytes(3 * 1024 * 1024), "3.0 MB");
  assert.equal(formatParts(2, 5), "2 of 5 parts sent");
  assert.equal(formatParts(0, 0), "no audio sent yet");
});
