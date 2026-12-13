import test from "node:test";
import assert from "node:assert/strict";

import {
  completionCount,
  defaultTitle,
  preferredMimeType,
  recordingFilename,
  resplitChunks,
  retryDelayMs,
  uploadedThroughSeconds,
} from "../../server/web/js/record-plan.js";

test("preferredMimeType takes the first type the browser supports", () => {
  const supported = new Set(["audio/webm", "audio/mp4"]);
  assert.equal(
    preferredMimeType((type) => supported.has(type)),
    "audio/webm",
  );
  assert.equal(
    preferredMimeType((type) => type === "audio/mp4"),
    "audio/mp4",
  );
  assert.equal(preferredMimeType(() => false), "");
  assert.equal(preferredMimeType(undefined), "");
});

test("preferredMimeType survives isTypeSupported throwing", () => {
  const seen = [];
  const answer = preferredMimeType((type) => {
    seen.push(type);
    if (type.startsWith("audio/webm")) {
      throw new Error("unsupported query");
    }
    return type === "audio/mp4";
  });
  assert.equal(answer, "audio/mp4");
  assert.ok(seen.length >= 3);
});

test("retryDelayMs doubles and caps", () => {
  assert.equal(retryDelayMs(0), 1000);
  assert.equal(retryDelayMs(1), 2000);
  assert.equal(retryDelayMs(3), 8000);
  assert.equal(retryDelayMs(20), 60000);
  assert.equal(retryDelayMs(-2), 1000);
});

test("defaultTitle uses the local date and time", () => {
  const date = new Date(2026, 11, 13, 14, 5, 9);
  assert.equal(defaultTitle(date), "Lecture 2026-12-13 14:05");
  assert.equal(defaultTitle(new Date("nonsense")), "Lecture");
});

test("uploadedThroughSeconds counts only the contiguous prefix", () => {
  assert.equal(uploadedThroughSeconds([], 15000), 0);
  assert.equal(uploadedThroughSeconds([0], 15000), 15);
  assert.equal(uploadedThroughSeconds([0, 1, 3], 15000), 30);
  assert.equal(uploadedThroughSeconds([0, 2, 3], 15000), 15);
});

test("recordingFilename removes unsafe characters and picks a suffix", () => {
  assert.equal(
    recordingFilename("Lecture: 13/12 *notes*", "audio/webm;codecs=opus"),
    "Lecture-1312-notes.webm",
  );
  assert.equal(recordingFilename("", "audio/mp4"), "lecture.m4a");
  assert.equal(recordingFilename("Talk", "audio/aac"), "Talk.aac");
});

test("resplitChunks regroups stored pieces to a new chunk size", () => {
  const whole = new Blob([new Uint8Array(30)]);
  const chunks = [
    { index: 1, time: 20, blob: whole.slice(10, 20) },
    { index: 0, time: 10, blob: whole.slice(0, 10) },
    { index: 2, time: 30, blob: whole.slice(20, 30) },
  ];
  const pieces = resplitChunks(chunks, 7, "audio/webm");
  assert.deepEqual(pieces.map((piece) => piece.index), [0, 1, 2, 3, 4]);
  assert.deepEqual(pieces.map((piece) => piece.blob.size), [7, 7, 7, 7, 2]);
  assert.deepEqual(
    pieces.map((piece) => piece.time),
    [7, 14, 21, 28, 30],
  );
  assert.ok(pieces.every((piece) => piece.sent === false));
});

test("resplitChunks keeps one piece when it already fits", () => {
  const blob = new Blob([new Uint8Array(4)]);
  const pieces = resplitChunks([{ index: 0, time: 4, blob }], 100);
  assert.equal(pieces.length, 1);
  assert.equal(pieces[0].blob.size, 4);
  assert.equal(pieces[0].time, 4);
});

test("completionCount only counts a contiguous prefix the server holds", () => {
  assert.equal(completionCount([], []), 0);
  assert.equal(completionCount([0, 1, 2], []), 3);
  assert.equal(completionCount([0, 1, 2], [0, 1, 2, 3]), 4);
  assert.equal(completionCount([0, 1, 2], [2]), 3);
  assert.equal(completionCount([0, 2], [1]), 3);
  assert.equal(completionCount([0, 1, 2], [7]), 3);
});

test("resplit recovery completes with the resplit piece count", () => {
  const whole = new Blob([new Uint8Array(30)]);
  const chunks = [0, 1, 2].map((index) => ({
    index,
    time: (index + 1) * 10,
    blob: whole.slice(index * 10, index * 10 + 10),
  }));
  const pieces = resplitChunks(chunks, 7, "audio/webm");
  assert.equal(pieces.length, 5);
  const local = pieces.map((piece) => piece.index);
  assert.equal(completionCount(local, []), pieces.length);
});
