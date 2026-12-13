import test from "node:test";
import assert from "node:assert/strict";

import {
  formatBytes,
  formatClock,
  formatDuration,
  formatPercent,
} from "../../server/web/js/format.js";

test("formatClock shows minutes and seconds under an hour", () => {
  assert.equal(formatClock(0), "0:00");
  assert.equal(formatClock(5), "0:05");
  assert.equal(formatClock(65), "1:05");
  assert.equal(formatClock(3599), "59:59");
});

test("formatClock adds hours when needed", () => {
  assert.equal(formatClock(3600), "1:00:00");
  assert.equal(formatClock(3725), "1:02:05");
  assert.equal(formatClock(12345), "3:25:45");
});

test("formatClock treats junk as zero and never goes negative", () => {
  assert.equal(formatClock(-5), "0:00");
  assert.equal(formatClock("oops"), "0:00");
  assert.equal(formatClock(undefined), "0:00");
  assert.equal(formatClock(1.9), "0:01");
});

test("formatDuration marks missing durations", () => {
  assert.equal(formatDuration(null), "—");
  assert.equal(formatDuration(0), "—");
  assert.equal(formatDuration(90), "1:30");
});

test("formatBytes uses readable units", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1023), "1023 B");
  assert.equal(formatBytes(1536), "2 KB");
  assert.equal(formatBytes(5 * 1024 ** 2), "5.0 MB");
  assert.equal(formatBytes(2.5 * 1024 ** 3), "2.50 GB");
});

test("formatPercent clamps and rounds", () => {
  assert.equal(formatPercent(0.42), "42%");
  assert.equal(formatPercent(1.7), "100%");
  assert.equal(formatPercent(-1), "0%");
  assert.equal(formatPercent("x"), "0%");
});