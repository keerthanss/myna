// Captures the chosen tab's audio, keeps it audible through the speakers, and
// writes each 10-second chunk to this computer before telling the worker.

import * as store from "./lib/store.js";
import { closeContext, ensureAudible, limitProblem, stopSession, stopTracks, storageErrorMessage } from "./lib/recorder.js";

const CHUNK_MS = 10000;
const BITS_PER_SECOND = 64000;
const MIME_TYPE = "audio/webm;codecs=opus";

let session = null;
let heartbeatTimer = null;

function post(message) {
  chrome.runtime.sendMessage({ target: "worker", ...message }).catch(() => {});
}

// A heartbeat lets the worker notice a dead recorder on its alarm instead of
// waiting for the popup to be opened.
function startHeartbeat(recordingId) {
  stopHeartbeat();
  post({ type: "heartbeat", recordingId });
  heartbeatTimer = setInterval(() => post({ type: "heartbeat", recordingId }), 5000);
}

function stopHeartbeat() {
  if (heartbeatTimer) clearInterval(heartbeatTimer);
  heartbeatTimer = null;
}

function recordingError(error) {
  const name = error && error.name ? error.name : "";
  if (name === "NotAllowedError") {
    return "Chrome wouldn't let Myna hear this tab. Reload the lecture tab, open Myna from the toolbar and press Start again.";
  }
  if (name === "NotFoundError" || name === "NotReadableError") {
    return "This tab isn't giving Myna any audio. Start the lecture playing, then press Start again.";
  }
  if (name === "NotSupportedError") {
    return "This copy of Chrome can't record WebM audio. Update Chrome and try again.";
  }
  return "Myna couldn't start recording this tab. Reload the lecture tab and try again.";
}

async function start(message) {
  if (session) return { ok: false, error: "Myna is already recording in this tab." };
  const streamId = message && message.streamId;
  const recordingId = message && message.recordingId;
  if (!streamId || !recordingId) return { ok: false, error: "Myna didn't get a tab to record. Press Start again." };

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: streamId } },
      video: false,
    });
  } catch (error) {
    return { ok: false, error: recordingError(error) };
  }

  const audioTrack = stream.getAudioTracks()[0];
  if (!audioTrack) {
    stopTracks(stream);
    return { ok: false, error: "This tab isn't playing any audio, so there is nothing to record. Start the lecture, then press Start again." };
  }

  // Tab capture mutes the tab, so the captured audio is played straight back out
  // and the student keeps hearing the lecture. If it cannot play, capture stops
  // rather than leaving the tab silently muted.
  const context = new AudioContext();
  context.createMediaStreamSource(stream).connect(context.destination);
  const audible = await ensureAudible(context, stream);
  if (!audible.ok) return audible;

  let recorder;
  try {
    recorder = new MediaRecorder(stream, { mimeType: MIME_TYPE, audioBitsPerSecond: BITS_PER_SECOND });
  } catch (error) {
    await closeContext(context);
    stopTracks(stream);
    return { ok: false, error: recordingError(error) };
  }

  let existing;
  try {
    existing = await store.chunkStats(recordingId);
  } catch (error) {
    await closeContext(context);
    stopTracks(stream);
    return { ok: false, error: storageErrorMessage(error) };
  }
  const current = {
    recordingId,
    recorder,
    context,
    stream,
    nextIndex: existing.total,
    chunkCount: 0,
    bytes: 0,
    writeChain: Promise.resolve(),
    stopped: false,
    failed: false,
    ended: false,
    limitReached: false,
    maxChunks: Number(message.maxChunks) || 0,
    maxChunkBytes: Number(message.maxChunkBytes) || 0,
  };
  current.stoppedPromise = new Promise((resolve) => {
    current.resolveStopped = resolve;
  });
  session = current;
  recorder.ondataavailable = (event) => {
    const blob = event.data;
    if (!blob || blob.size === 0) return;
    if (current.failed || current.limitReached) return;
    const index = current.nextIndex;
    const problem = limitProblem({ index, size: blob.size, maxChunks: current.maxChunks, maxChunkBytes: current.maxChunkBytes });
    if (problem) {
      current.limitReached = true;
      post({ type: "recorder-error", recordingId, message: problem });
      void stopSession(current);
      return;
    }
    current.nextIndex += 1;
    current.writeChain = current.writeChain
      .catch(() => {})
      .then(async () => {
        await store.addChunk(recordingId, index, blob);
        current.chunkCount += 1;
        current.bytes += blob.size;
        post({ type: "chunk-ready", recordingId, index, size: blob.size });
      })
      .catch((error) => {
        current.failed = true;
        post({ type: "recorder-error", recordingId, message: storageErrorMessage(error) });
        void stopSession(current);
      });
  };

  recorder.onerror = (event) => {
    const detail = event && event.error && event.error.message ? event.error.message : "unknown recorder error";
    post({ type: "recorder-error", recordingId, message: "Chrome's recorder stopped: " + detail });
  };

  recorder.onstop = async () => {
    stopHeartbeat();
    try {
      await current.writeChain;
    } catch {
      // the failure has already been reported
    }
    await closeContext(context);
    stopTracks(stream);
    current.stopped = true;
    if (session === current) session = null;
    post({ type: "recorder-stopped", recordingId, chunks: current.chunkCount, bytes: current.bytes });
    current.resolveStopped({ ok: true, chunks: current.chunkCount, bytes: current.bytes });
  };

  audioTrack.addEventListener("ended", () => {
    if (current.ended) return;
    current.ended = true;
    post({ type: "capture-ended", recordingId, reason: "The audio from that tab stopped, so Myna stopped recording." });
    void stopSession(current);
  });

  try {
    recorder.start(CHUNK_MS);
  } catch (error) {
    if (session === current) session = null;
    await closeContext(context);
    stopTracks(stream);
    return { ok: false, error: recordingError(error) };
  }
  startHeartbeat(recordingId);
  return { ok: true };
}
async function stop() {
  return stopSession(session);
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.target !== "offscreen") return false;
  if (message.type === "start") {
    start(message).then(sendResponse, (error) => sendResponse({ ok: false, error: error && error.message ? error.message : "Recording failed to start." }));
    return true;
  }
  if (message.type === "stop") {
    stop().then(sendResponse, () => sendResponse({ ok: false, error: "Myna couldn't stop the recording cleanly." }));
    return true;
  }
  if (message.type === "state") {
    sendResponse({ ok: true, recording: session ? session.recordingId : null });
    return false;
  }
  return false;
});