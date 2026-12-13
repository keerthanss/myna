import test from "node:test";
import assert from "node:assert/strict";
import { canTransition, initialRecordingState, isBusy, isFinished, transition } from "../lib/state.js";

test("the happy path is idle, starting, recording, uploading, completing, done", () => {
  let state = initialRecordingState();
  assert.equal(state.name, "idle");
  state = transition(state, "start");
  assert.equal(state.name, "starting");
  state = transition(state, "capture-ready");
  assert.equal(state.name, "recording");
  state = transition(state, "stop");
  assert.equal(state.name, "uploading");
  state = transition(state, "uploads-finished");
  assert.equal(state.name, "completing");
  state = transition(state, "complete");
  assert.equal(state.name, "done");
  assert.equal(state.previous, "completing");
});

test("a failure is allowed from every working state and carries the message", () => {
  for (const name of ["idle", "starting", "recording", "uploading", "completing"]) {
    const next = transition({ name, message: "" }, "fail", { message: "the tab went away" });
    assert.equal(next.name, "error");
    assert.equal(next.message, "the tab went away");
  }
});

test("impossible moves are rejected", () => {
  assert.throws(() => transition(initialRecordingState(), "complete"), /cannot complete while idle/);
  assert.throws(() => transition({ name: "done" }, "fail"), /cannot fail while done/);
  assert.throws(() => transition(initialRecordingState(), "nonsense"), /unknown recording event/);
});

test("busy and finished states are reported for the UI", () => {
  assert.equal(isBusy({ name: "recording" }), true);
  assert.equal(isBusy({ name: "done" }), false);
  assert.equal(isFinished({ name: "done" }), true);
  assert.equal(isFinished({ name: "error" }), true);
  assert.equal(isFinished({ name: "idle" }), false);
});

test("canTransition answers without throwing", () => {
  assert.equal(canTransition({ name: "idle" }, "start"), true);
  assert.equal(canTransition({ name: "idle" }, "complete"), false);
  assert.equal(canTransition(null, "start"), false);
  assert.equal(canTransition({ name: "idle" }, "nope"), false);
});
