import test from "node:test";
import assert from "node:assert/strict";

import { parseRange } from "../../server/web/js/range.js";

test("parseRange reads an explicit byte range", () => {
  assert.deepEqual(parseRange("bytes=0-99", 1000), { start: 0, end: 99 });
  assert.deepEqual(parseRange("bytes=100-199", 1000), { start: 100, end: 199 });
});

test("parseRange handles open-ended and suffix ranges", () => {
  assert.deepEqual(parseRange("bytes=500-", 1000), { start: 500, end: 999 });
  assert.deepEqual(parseRange("bytes=-100", 1000), { start: 900, end: 999 });
});

test("parseRange clamps the end to the file size", () => {
  assert.deepEqual(parseRange("bytes=0-5000", 1000), { start: 0, end: 999 });
});

test("parseRange reports unsatisfiable ranges", () => {
  assert.equal(parseRange("bytes=1000-", 1000), "unsatisfiable");
  assert.equal(parseRange("bytes=200-100", 1000), "unsatisfiable");
  assert.equal(parseRange("bytes=-0", 1000), "unsatisfiable");
});

test("parseRange ignores absent or unreadable headers", () => {
  assert.equal(parseRange(null, 1000), null);
  assert.equal(parseRange("", 1000), null);
  assert.equal(parseRange("items=0-1", 1000), null);
  assert.equal(parseRange("bytes=0-1,5-9", 1000), null);
  assert.equal(parseRange("bytes=-", 1000), null);
});