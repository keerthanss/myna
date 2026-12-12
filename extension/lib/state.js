// The recording lifecycle as an explicit state machine. Pure: no chrome.*, so
// the suite drives it directly.

export const IDLE = "idle";
export const STARTING = "starting";
export const RECORDING = "recording";
export const UPLOADING = "uploading";
export const COMPLETING = "completing";
export const DONE = "done";
export const ERROR = "error";

const RULES = {
  start: { from: [IDLE, DONE, ERROR], to: STARTING },
  "capture-ready": { from: [STARTING], to: RECORDING },
  stop: { from: [STARTING, RECORDING], to: UPLOADING },
  "uploads-finished": { from: [UPLOADING], to: COMPLETING },
  complete: { from: [COMPLETING], to: DONE },
  fail: { from: [IDLE, STARTING, RECORDING, UPLOADING, COMPLETING], to: ERROR },
  reset: { from: [IDLE, DONE, ERROR], to: IDLE },
};

export function initialRecordingState(extra = {}) {
  return { name: IDLE, message: "", ...extra };
}

export function canTransition(state, event) {
  const rule = RULES[event];
  return Boolean(rule && state && rule.from.includes(state.name));
}

export function transition(state, event, detail = {}) {
  const rule = RULES[event];
  if (!rule) throw new Error("unknown recording event: " + event);
  if (!state || !rule.from.includes(state.name)) {
    throw new Error("cannot " + event + " while " + (state && state.name));
  }
  return { name: rule.to, previous: state.name, message: "", ...detail };
}

export function isBusy(state) {
  return [STARTING, RECORDING, UPLOADING, COMPLETING].includes(state && state.name);
}

export function isFinished(state) {
  return [DONE, ERROR].includes(state && state.name);
}
