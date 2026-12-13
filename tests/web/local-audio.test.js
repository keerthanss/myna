import test from "node:test";
import assert from "node:assert/strict";

import { audioTypeFor } from "../../server/web/js/local-audio.js";

test("audioTypeFor keeps the browser type when it knows one", () => {
  assert.equal(audioTypeFor("lecture.webm", "audio/webm"), "audio/webm");
});

test("audioTypeFor guesses from the file name", () => {
  assert.equal(audioTypeFor("LECTURE.WEBM", ""), "audio/webm");
  assert.equal(audioTypeFor("talk.mp3", ""), "audio/mpeg");
  assert.equal(audioTypeFor("voice.m4a", ""), "audio/mp4");
  assert.equal(audioTypeFor("clip.wav", ""), "audio/wav");
});

test("audioTypeFor falls back for unknown files", () => {
  assert.equal(audioTypeFor("recording", ""), "application/octet-stream");
  assert.equal(audioTypeFor(undefined, ""), "application/octet-stream");
});