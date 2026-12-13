import test from "node:test";
import assert from "node:assert/strict";

import {
  countSpeakers,
  findSegmentIndex,
  groupSegments,
  transcriptHref,
} from "../../server/web/js/segments.js";

const SEGMENTS = [
  { start: 0, end: 2, text: "one", speaker: "Speaker 1" },
  { start: 2, end: 4, text: "two", speaker: "Speaker 1" },
  { start: 4, end: 6, text: "three", speaker: "Speaker 2" },
  { start: 6, end: 8, text: "four", speaker: null },
  { start: 8, end: 9, text: "five", speaker: null },
];

test("groupSegments joins consecutive lines by the same speaker", () => {
  const groups = groupSegments(SEGMENTS);
  assert.equal(groups.length, 3);
  assert.equal(groups[0].speaker, "Speaker 1");
  assert.deepEqual(groups[0].segments.map((segment) => segment.index), [0, 1]);
  assert.equal(groups[1].speaker, "Speaker 2");
  assert.deepEqual(groups[1].segments.map((segment) => segment.index), [2]);
  assert.equal(groups[2].speaker, "");
  assert.deepEqual(groups[2].segments.map((segment) => segment.index), [3, 4]);
});

test("groupSegments handles empty input", () => {
  assert.deepEqual(groupSegments([]), []);
  assert.deepEqual(groupSegments(null), []);
});

test("findSegmentIndex returns the line being spoken", () => {
  assert.equal(findSegmentIndex(SEGMENTS, 0), 0);
  assert.equal(findSegmentIndex(SEGMENTS, 3), 1);
  assert.equal(findSegmentIndex(SEGMENTS, 5.5), 2);
  assert.equal(findSegmentIndex(SEGMENTS, 100), 4);
  assert.equal(findSegmentIndex(SEGMENTS, -3), 0);
  assert.equal(findSegmentIndex([], 5), -1);
});

test("countSpeakers ignores unnamed lines", () => {
  assert.equal(countSpeakers(SEGMENTS), 2);
  assert.equal(countSpeakers([]), 0);
});

test("transcriptHref keeps a fractional start so the right line is found", () => {
  const lecture = [
    { start: 0, end: 12, text: "intro", speaker: null },
    { start: 12.5, end: 15, text: "mitochondria", speaker: "Speaker 1" },
    { start: 15, end: 18, text: "chloroplasts", speaker: "Speaker 2" },
  ];
  const href = transcriptHref("a".repeat(32), 12.5);
  assert.equal(href, `/jobs/${"a".repeat(32)}#t=12.5`);
  assert.equal(findSegmentIndex(lecture, 12.5), 1);
});

test("transcriptHref clamps junk and encodes the job id", () => {
  assert.equal(transcriptHref("abc", "oops"), "/jobs/abc#t=0");
  assert.equal(transcriptHref("abc", -4), "/jobs/abc#t=0");
  assert.equal(transcriptHref("a/b", 12.5), "/jobs/a%2Fb#t=12.5");
});