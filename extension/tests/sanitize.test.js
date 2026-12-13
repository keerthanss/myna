import test from "node:test";
import assert from "node:assert/strict";
import { recordingFilename, sanitizeFilename, sanitizeTitle, timestampSlug } from "../lib/sanitize.js";

test("separators and hostile characters are removed", () => {
  assert.equal(sanitizeTitle("  Week 3: Intro / Recap  "), "Week 3 Intro Recap");
  assert.equal(sanitizeTitle("a\\b:c*d?e\"f<g>h|i"), "a b c d e f g h i");
});

test("a path cannot survive as a title", () => {
  const title = sanitizeTitle("../../etc/passwd");
  assert.equal(title.includes("/"), false);
  assert.equal(title.includes(".."), false);
  assert.equal(title, "etc passwd");
});

test("control characters become spaces", () => {
  assert.equal(sanitizeTitle("Line\u0000One\u0007Two"), "Line One Two");
});

test("empty and oversized titles fall back and truncate", () => {
  assert.equal(sanitizeTitle("   "), "Tab recording");
  assert.equal(sanitizeTitle("", { fallback: "Lecture" }), "Lecture");
  assert.equal(sanitizeTitle("x".repeat(300)).length, 120);
});

test("filenames are safe and carry the extension", () => {
  assert.equal(sanitizeFilename("Lecture 4"), "Lecture 4.webm");
  assert.equal(sanitizeFilename(""), "myna-recording.webm");
  assert.equal(sanitizeFilename("CON"), "recording-CON.webm");
  assert.equal(sanitizeFilename("nul.txt"), "recording-nul.txt.webm");
});

test("a saved file name carries a timestamp", () => {
  const date = new Date(2026, 11, 12, 14, 5);
  assert.equal(timestampSlug(date), "2026-12-12-1405");
  assert.equal(recordingFilename("Lecture: Graphs", date), "Lecture Graphs 2026-12-12-1405.webm");
});
