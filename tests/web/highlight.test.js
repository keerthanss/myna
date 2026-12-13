import test from "node:test";
import assert from "node:assert/strict";

import {
  findMatchRanges,
  matchTerms,
  snippetText,
} from "../../server/web/js/highlight.js";

test("matchTerms lowercases and splits on whitespace", () => {
  assert.deepEqual(matchTerms("  Cell   Biology "), ["cell", "biology"]);
  assert.deepEqual(matchTerms(""), []);
  assert.deepEqual(matchTerms(null), []);
});

test("findMatchRanges finds every case-insensitive occurrence", () => {
  assert.deepEqual(findMatchRanges("Cell and cell", "cell"), [
    { start: 0, end: 4 },
    { start: 9, end: 13 },
  ]);
  assert.deepEqual(findMatchRanges("nothing here", "cell"), []);
});

test("findMatchRanges merges overlapping terms", () => {
  assert.deepEqual(findMatchRanges("biology", "bio biology"), [
    { start: 0, end: 7 },
  ]);
  assert.deepEqual(findMatchRanges("aaaa", "aa"), [
    { start: 0, end: 4 },
  ]);
});

test("findMatchRanges leaves regex characters literal", () => {
  assert.deepEqual(findMatchRanges("a.b*c", "."), [
    { start: 1, end: 2 },
  ]);
  assert.deepEqual(findMatchRanges("x(y)z", "(y)"), [
    { start: 1, end: 4 },
  ]);
});

test("snippetText keeps short text untouched", () => {
  assert.equal(snippetText("short line", "line"), "short line");
  assert.equal(snippetText("", "line"), "");
});

test("snippetText windows long text around the first match", () => {
  const text = `${"filler ".repeat(40)}photosynthesis${" tail".repeat(40)}`;
  const snippet = snippetText(text, "photosynthesis", 80);
  assert.ok(snippet.includes("photosynthesis"));
  assert.ok(snippet.length <= 82);
  assert.ok(snippet.startsWith("…"));
  assert.ok(snippet.endsWith("…"));
});

test("snippetText starts at the beginning when the match is early", () => {
  const text = `photosynthesis ${"tail ".repeat(60)}`;
  const snippet = snippetText(text, "photosynthesis", 80);
  assert.ok(snippet.startsWith("photosynthesis"));
});