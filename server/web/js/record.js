/* Room recorder: microphone -> MediaRecorder -> resumable session upload. */

import { apiFetch, ApiError } from "./api.js";
import { formatBytes, formatClock, formatDateTime } from "./format.js";
import { clearLocalAudio } from "./local-audio.js";
import { toHex, uploadChunkSize } from "./plan.js";
import {
  CHUNK_MS,
  completionCount,
  defaultTitle,
  preferredMimeType,
  recordingFilename,
  resplitChunks,
  retryDelayMs,
  splitBlob,
} from "./record-plan.js";
import { recoveryIndices, UploadQueue } from "./record-queue.js";
import { addOverflowConsent } from "./overflow-consent.js";
import {
  findUnfinished,
  listRecordings,
  loadRecording,
  newRecordingId,
  recordingsSupported,
  recordingBlob,
  recordingBytes,
  removeRecording,
  saveRecording,
} from "./record-store.js";

const titleInput = document.getElementById("title");
const modelSelect = document.getElementById("model");
const languageSelect = document.getElementById("language");
const speakersInput = document.getElementById("speakers");
const form = document.getElementById("record-form");
const startButton = document.getElementById("start");
const startStatus = document.getElementById("start-status");
const secureNote = document.getElementById("secure-note");
const setupSection = document.getElementById("setup");
const liveSection = document.getElementById("live");
const finishedSection = document.getElementById("finished");
const elapsedNode = document.getElementById("elapsed");
const levelNode = document.getElementById("level");
const meterStatus = document.getElementById("meter-status");
const uploadStatus = document.getElementById("upload-status");
const connectionStatus = document.getElementById("connection-status");
const wakeStatus = document.getElementById("wake-status");
const stopButton = document.getElementById("stop");
const finishedStatus = document.getElementById("finished-status");
const saveCopyButton = document.getElementById("save-copy");
const transcriptLink = document.getElementById("transcript-link");
const recoverySection = document.getElementById("recovery");
const recoveryMeta = document.getElementById("recovery-meta");
const recoveryStatus = document.getElementById("recovery-status");
const recoveryFinish = document.getElementById("recovery-finish");
const recoveryDownload = document.getElementById("recovery-download");
const recoveryRemove = document.getElementById("recovery-remove");
const copiesList = document.getElementById("copies-list");
const copiesStatus = document.getElementById("copies-status");
const overflowConsent = addOverflowConsent(form);

let session = null;
let pumpPromise = null;
let finishedRecord = null;
let lastError = "";

function setStatus(node, message, isError = false) {
  node.textContent = message || "";
  node.classList.toggle("error", Boolean(isError));
}

function sleep(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

function isOnline() {
  return navigator.onLine !== false;
}

function microphoneAvailable() {
  return (
    window.isSecureContext
    && navigator.mediaDevices
    && typeof navigator.mediaDevices.getUserMedia === "function"
  );
}

function bindModelLanguage(model, language) {
  const auto = language.querySelector("option[value='auto']");
  const apply = () => {
    const englishOnly = model.value === "distil-large-v3";
    if (auto) {
      auto.disabled = englishOnly;
    }
    if (englishOnly && language.value !== "en") {
      language.value = "en";
    }
  };
  model.addEventListener("change", apply);
  apply();
}

async function persist(record) {
  try {
    await saveRecording(record);
    return true;
  } catch (error) {
    setStatus(
      copiesStatus,
      "This browser cannot keep a local copy. If the page closes, the unsent audio is lost.",
      true,
    );
    return false;
  }
}

async function sendChunk(uploadId, index, blob) {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  const digest = toHex(await crypto.subtle.digest("SHA-256", bytes));
  await apiFetch(`/api/uploads/${encodeURIComponent(uploadId)}/chunks/${index}`, {
    method: "PUT",
    body: bytes,
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Chunk-SHA256": digest,
    },
  });
}

function isFatal(error) {
  return (
    error instanceof ApiError
    && error.status >= 400
    && error.status < 500
  );
}
function elapsedSeconds() {
  if (!session || !session.startedAt) {
    return 0;
  }
  return Math.max(0, (performance.now() - session.startedAt) / 1000);
}

function updateElapsed() {
  if (!session) {
    return;
  }
  elapsedNode.textContent = formatClock(elapsedSeconds());
}

function updateUploadStatus(message = "", isError = false) {
  if (!session) {
    return;
  }
  const queue = session.queue;
  const total = queue.size;
  const sent = queue.sentCount;
  const uploaded = formatClock(queue.uploadedSeconds());
  const recorded = formatClock(elapsedSeconds());
  let text = `Uploaded up to ${uploaded} of ${recorded} · ${sent} of ${total} pieces safe on the server.`;
  if (queue.complete() && total > 0) {
    text = `Uploaded up to ${uploaded} of ${recorded} · every piece is safe on the server.`;
  }
  if (!isOnline()) {
    text += " This device is offline; the waiting pieces stay on the phone.";
  }
  if (message) {
    text = `${message} ${text}`;
  }
  setStatus(uploadStatus, text, isError);
}

function updateConnection() {
  if (!session) {
    return;
  }
  if (isOnline()) {
    setStatus(connectionStatus, "Connected. Uploading while you record.");
  } else {
    setStatus(
      connectionStatus,
      "Offline. Recording continues and the waiting pieces stay on this device; they upload when the connection returns.",
      true,
    );
  }
}

function markOnline() {
  updateConnection();
  if (session) {
    updateUploadStatus();
    pump();
  }
}
function createAudioContext() {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) {
    return null;
  }
  try {
    return new AudioContextClass();
  } catch (error) {
    return null;
  }
}

function closeAudioContext(context) {
  if (context && typeof context.close === "function") {
    context.close().catch(() => {});
  }
}

function meterUnavailable(message) {
  levelNode.value = 0;
  if (meterStatus) {
    meterStatus.textContent = message;
    meterStatus.hidden = false;
  }
}


async function startLevelMeter(stream, context) {
  if (!context || !stream) {
    meterUnavailable(
      "The microphone level meter is unavailable in this browser; recording continues.",
    );
    return null;
  }
  try {
    if (context.state === "suspended") {
      const resumed = context.resume();
      resumed.catch(() => {});
      await Promise.race([resumed, sleep(1000)]);
    }
    if (context.state !== "running") {
      closeAudioContext(context);
      meterUnavailable(
        "The microphone level meter is unavailable; recording continues.",
      );
      return null;
    }
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let frame = 0;
    const tick = () => {
      if (!session) {
        return;
      }
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const sample of samples) {
        sum += sample * sample;
      }
      const rms = Math.sqrt(sum / samples.length);
      levelNode.value = Math.min(100, Math.round(rms * 320));
      frame = window.requestAnimationFrame(tick);
    };
    frame = window.requestAnimationFrame(tick);
    return { context, frame };
  } catch (error) {
    closeAudioContext(context);
    meterUnavailable(
      "The microphone level meter is unavailable; recording continues.",
    );
    return null;
  }
}

function stopLevelMeter(meter) {
  if (!meter) {
    return;
  }
  window.cancelAnimationFrame(meter.frame);
  closeAudioContext(meter.context);
  levelNode.value = 0;
}


async function acquireWakeLock() {
  if (!session) {
    return;
  }
  if (!("wakeLock" in navigator)) {
    wakeStatus.textContent =
      "This browser cannot keep the screen awake. Keep this page open and the phone's screen on.";
    return;
  }
  const current = session;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (session !== current) {
      lock.release().catch(() => {});
      return;
    }
    current.wakeLock = lock;
    wakeStatus.textContent =
      "Screen wake lock is on; the phone will stay awake while recording.";
    lock.addEventListener("release", () => {
      current.wakeLock = null;
      if (session === current && !current.stopping) {
        wakeStatus.textContent =
          "The screen wake lock was released. Keep this page open and the screen on.";
      }
    });
  } catch (error) {
    wakeStatus.textContent =
      "The browser refused the screen wake lock. Keep this page open and the phone's screen on.";
  }
}

function releaseWakeLock() {
  if (session && session.wakeLock) {
    session.wakeLock.release().catch(() => {});
    session.wakeLock = null;
  }
}
async function runPump() {
  while (session && !session.fatal) {
    const index = session.queue.next();
    if (index === null) {
      return;
    }
    const piece = session.record.chunks.find((chunk) => chunk.index === index);
    if (!piece) {
      session.queue.markSent(index);
      continue;
    }
    try {
      await sendChunk(session.record.upload_id, index, piece.blob);
      session.queue.markSent(index);
      piece.sent = true;
      lastError = "";
      await persist(session.record);
      updateUploadStatus();
    } catch (error) {
      if (isFatal(error)) {
        session.fatal = error;
        setStatus(
          uploadStatus,
          `The server refused a piece: ${error.message}`,
          true,
        );
        return;
      }
      lastError = error.message || "the connection dropped";
      session.queue.markFailed(index);
      updateUploadStatus(
        `Connection trouble (${lastError}). Retrying; the waiting pieces are safe on this device.`,
        true,
      );
      await sleep(session.queue.retryDelay(index));
    }
  }
}

function pump() {
  if (pumpPromise) {
    return pumpPromise;
  }
  pumpPromise = runPump().finally(() => {
    pumpPromise = null;
  });
  return pumpPromise;
}

async function addRecordingBlob(blob) {
  if (!session || !blob || !blob.size) {
    return;
  }
  const seconds = elapsedSeconds();
  for (const piece of splitBlob(blob, session.chunkSize)) {
    const index = session.record.chunks.length;
    session.record.chunks.push({ index, time: seconds, blob: piece, sent: false });
    session.queue.add(index, seconds);
  }
  await persist(session.record);
  updateUploadStatus();
  pump();
}
function describeMicrophoneError(error) {
  const name = error && error.name ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "The microphone permission was refused. Allow it in the browser's site settings and try again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found on this device.";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "The microphone is busy in another app. Close it and try again.";
  }
  return "The microphone could not be opened. Check the browser's permission and try again.";
}

async function startRecording(event) {
  event.preventDefault();
  if (session) {
    return;
  }
  if (!window.isSecureContext) {
    setStatus(
      startStatus,
      "Recording needs HTTPS on a phone. Open the HTTPS address printed by the server, or http://127.0.0.1 on this PC.",
      true,
    );
    return;
  }
  if (!microphoneAvailable()) {
    setStatus(startStatus, "This browser cannot record audio.", true);
    return;
  }
  if (typeof window.MediaRecorder !== "function") {
    setStatus(startStatus, "This browser cannot record audio.", true);
    return;
  }
  if (typeof crypto === "undefined" || !crypto.subtle) {
    setStatus(startStatus, "Recording needs a secure connection.", true);
    return;
  }

  startButton.disabled = true;
  setStatus(startStatus, "Asking for the microphone…");

  const audioContext = createAudioContext();
  let stream = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: true,
      },
    });
  } catch (error) {
    closeAudioContext(audioContext);
    startButton.disabled = false;
    setStatus(startStatus, describeMicrophoneError(error), true);
    return;
  }
  const title = titleInput.value.trim() || defaultTitle();
  const model = modelSelect.value;
  const language = languageSelect.value;
  const expected = Number(speakersInput.value) || 0;
  const overflowBox = await overflowConsent;

  const mime = preferredMimeType((type) => MediaRecorder.isTypeSupported(type));
  const options = { audioBitsPerSecond: 64000 };
  if (mime) {
    options.mimeType = mime;
  }
  let recorder;
  try {
    recorder = new MediaRecorder(stream, options);
  } catch (error) {
    try {
      recorder = new MediaRecorder(stream);
    } catch (secondError) {
      stream.getTracks().forEach((track) => track.stop());
      closeAudioContext(audioContext);
      startButton.disabled = false;
      setStatus(startStatus, "This browser cannot record audio.", true);
      return;
    }
  }

  let started;
  try {
    started = await apiFetch("/api/uploads", {
      method: "POST",
      body: {
        source: "room",
        title,
        model,
        language,
        expected_speakers: expected,
        allow_overflow: Boolean(overflowBox && overflowBox.checked),
      },
    });
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    closeAudioContext(audioContext);
    startButton.disabled = false;
    setStatus(startStatus, error.message || "Could not start the upload.", true);
    return;
  }

  const record = {
    id: newRecordingId(),
    upload_id: started.id,
    job_id: null,
    title,
    model,
    language,
    expected_speakers: expected,
    allow_overflow: Boolean(overflowBox && overflowBox.checked),
    mime: recorder.mimeType || mime || "audio/webm",
    chunk_bytes: uploadChunkSize(started.max_chunk_bytes),
    chunks: [],
    state: "recording",
    started_at: new Date().toISOString(),
  };
  session = {
    record,
    queue: new UploadQueue(CHUNK_MS),
    chunkSize: record.chunk_bytes,
    recorder,
    stream,
    startedAt: performance.now(),
    timer: null,
    meter: null,
    wakeLock: null,
    stopping: false,
    fatal: null,
  };
  const current = session;
  recorder.ondataavailable = (dataEvent) => {
    addRecordingBlob(dataEvent.data);
  };
  recorder.onerror = (recorderEvent) => {
    const message = recorderEvent.error ? recorderEvent.error.message : "";
    setStatus(
      uploadStatus,
      `The recorder stopped: ${message || "an unexpected error"}. Tap Stop to send what was recorded.`,
      true,
    );
  };
  recorder.onstop = () => {
    finalizeRecording();
  };

  try {
    recorder.start(CHUNK_MS);
  } catch (error) {
    try {
      recorder.start();
    } catch (secondError) {
      stream.getTracks().forEach((track) => track.stop());
      closeAudioContext(audioContext);
      session = null;
      startButton.disabled = false;
      setStatus(startStatus, "This browser could not start recording.", true);
      return;
    }
  }

  await persist(record);
  if (session !== current) {
    closeAudioContext(audioContext);
    return;
  }

  setupSection.hidden = true;
  finishedSection.hidden = true;
  recoverySection.hidden = true;
  liveSection.hidden = false;
  stopButton.disabled = false;
  startButton.disabled = false;
  elapsedNode.textContent = "0:00";
  levelNode.value = 0;
  setStatus(startStatus, "");
  setStatus(finishedStatus, "");
  updateConnection();
  updateUploadStatus("Recording. Waiting for the first piece.");
  current.timer = window.setInterval(updateElapsed, 500);
  if (meterStatus) {
    meterStatus.hidden = true;
    meterStatus.textContent = "";
  }
  const meter = await startLevelMeter(stream, audioContext);
  if (session !== current) {
    stopLevelMeter(meter);
    return;
  }
  current.meter = meter;
  acquireWakeLock();
}
function stopRecording() {
  if (!session || session.stopping) {
    return;
  }
  session.stopping = true;
  stopButton.disabled = true;
  setStatus(uploadStatus, "Stopping. Sending the last pieces…");
  releaseWakeLock();
  try {
    session.recorder.stop();
  } catch (error) {
    finalizeRecording();
  }
}

async function finalizeRecording() {
  if (!session || session.finalized) {
    return;
  }
  session.finalized = true;
  const current = session;
  current.record.state = "uploading";
  await persist(current.record);

  while (!current.fatal) {
    await pump();
    if (current.queue.pending().length === 0) {
      break;
    }
  }

  if (current.timer) {
    window.clearInterval(current.timer);
  }
  stopLevelMeter(current.meter);
  releaseWakeLock();
  current.stream.getTracks().forEach((track) => track.stop());
  liveSection.hidden = true;
  setupSection.hidden = false;
  finishedSection.hidden = false;
  finishedRecord = current.record;
  session = null;
  if (current.fatal) {
    current.record.state = "uploading";
    await persist(current.record);
    setStatus(
      finishedStatus,
      `The server refused the upload: ${current.fatal.message}. The recording stays on this device; reopen this page to finish it.`,
      true,
    );
  } else {
    try {
      const total = current.record.chunks.length;
      const done = await apiFetch(
        `/api/uploads/${encodeURIComponent(current.record.upload_id)}/complete`,
        { method: "POST", body: { chunks: total } },
      );
      current.record.job_id = done.job_id;
      current.record.state = "complete";
      finishedStatus.textContent =
        "The upload is complete and the transcript is being prepared.";
      transcriptLink.href = `/jobs/${encodeURIComponent(done.job_id)}`;
      transcriptLink.hidden = false;
    } catch (error) {
      current.record.state = "uploading";
      setStatus(
        finishedStatus,
        `The upload could not be completed: ${error.message}. The recording stays on this device; reopen this page to finish it.`,
        true,
      );
    }
  }

  await persist(current.record);
  await refreshCopies();
}

window.addEventListener("beforeunload", (event) => {
  if (session && !session.stopping) {
    event.preventDefault();
    event.returnValue = "";
  }
});

window.addEventListener("online", markOnline);
window.addEventListener("offline", updateConnection);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && session && !session.stopping) {
    if (!session.wakeLock) {
      acquireWakeLock();
    }
  }
});
function downloadCopy(record) {
  if (!record || !Array.isArray(record.chunks) || record.chunks.length === 0) {
    setStatus(copiesStatus, "There is nothing to save yet.", true);
    return;
  }
  const blob = recordingBlob(record);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = recordingFilename(record.title, record.mime);
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60000);
}

function copyMeta(record) {
  const parts = [formatDateTime(record.started_at)];
  const bytes = recordingBytes(record);
  if (bytes > 0) {
    parts.push(formatBytes(bytes));
  }
  if (record.state === "complete") {
    parts.push("Uploaded");
  } else {
    parts.push("Not finished uploading");
  }
  return parts.filter(Boolean).join(" · ");
}
function renderCopy(record) {
  const item = document.createElement("li");
  item.className = "token";
  const head = document.createElement("div");
  const name = document.createElement("span");
  name.className = "token-name";
  name.textContent = record.title || "Untitled recording";
  const meta = document.createElement("span");
  meta.className = "token-meta";
  meta.textContent = copyMeta(record);
  head.append(name);
  item.append(head, meta);

  const row = document.createElement("div");
  row.className = "token-row";
  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "Save a copy";
  save.addEventListener("click", () => downloadCopy(record));
  row.append(save);

  if (record.job_id) {
    const open = document.createElement("a");
    open.className = "button";
    open.href = `/jobs/${encodeURIComponent(record.job_id)}`;
    open.textContent = "Open transcript";
    row.append(open);
  } else if (record.state !== "complete") {
    const finish = document.createElement("button");
    finish.type = "button";
    finish.className = "primary";
    finish.textContent = "Finish uploading";
    finish.addEventListener("click", () => recover(record.id));
    row.append(finish);
  }

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger";
  remove.textContent = "Remove from this device";
  remove.addEventListener("click", async () => {
    const sure = window.confirm(
      "Remove this recording from this device? The server's transcript is not deleted, and audio cached for playback in this browser is cleared.",
    );
    if (!sure) {
      return;
    }
    try {
      await removeRecording(record.id);
      await clearLocalAudio();
      await refreshCopies();
    } catch (error) {
      setStatus(copiesStatus, "Could not remove that copy.", true);
    }
  });
  row.append(remove);
  item.append(row);
  return item;
}

async function refreshCopies() {
  try {
    const records = await listRecordings();
    copiesList.replaceChildren(...records.map(renderCopy));
    copiesStatus.textContent = records.length === 0
      ? "No recordings are kept on this device."
      : "";
  } catch (error) {
    copiesList.replaceChildren();
    setStatus(
      copiesStatus,
      "This browser cannot show the recordings kept on this device.",
      true,
    );
  }
}
let recoveryRecord = null;

async function loadRecovery() {
  try {
    const record = await findUnfinished();
    if (!record) {
      recoverySection.hidden = true;
      return;
    }
    recoveryRecord = record;
    recoverySection.hidden = false;
    recoveryMeta.textContent = [
      record.title || "Untitled recording",
      formatDateTime(record.started_at),
      formatBytes(recordingBytes(record)),
    ].filter(Boolean).join(" · ");
    recoveryStatus.textContent =
      "It has not finished uploading. Reopen this page when the connection is back, or finish it now.";
  } catch (error) {
    recoverySection.hidden = true;
  }
}
async function recover(recordId) {
  if (session) {
    setStatus(
      recoveryStatus,
      "Stop the current recording before finishing another one.",
      true,
    );
    return;
  }
  if (!window.isSecureContext) {
    setStatus(
      recoveryStatus,
      "Finishing an upload needs the HTTPS address or http://127.0.0.1.",
      true,
    );
    return;
  }
  recoveryFinish.disabled = true;
  setStatus(recoveryStatus, "Checking what the server already has…");

  try {
    const record = await loadRecording(recordId);
    if (!record || !Array.isArray(record.chunks) || record.chunks.length === 0) {
      throw new Error("that recording has no audio left");
    }
    let uploadId = record.upload_id;
    let received = [];
    let chunkSize = Number(record.chunk_bytes) || uploadChunkSize(4 * 1024 * 1024);

    if (uploadId) {
      try {
        const info = await apiFetch(`/api/uploads/${encodeURIComponent(uploadId)}`);
        if (info.state === "open") {
          received = Array.isArray(info.received) ? info.received : [];
        } else if (info.state === "complete") {
          if (info.job_id) {
            record.job_id = info.job_id;
          }
          record.state = "complete";
          await persist(record);
          await refreshCopies();
          setStatus(
            recoveryStatus,
            "That recording was already uploaded. Find it in your transcripts.",
          );
          return;
        } else {
          uploadId = null;
        }
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          uploadId = null;
        } else {
          throw error;
        }
      }
    }
    if (!uploadId) {
      const started = await apiFetch("/api/uploads", {
        method: "POST",
        body: {
          source: "room",
          title: record.title || "",
          model: record.model || "large-v3-turbo",
          language: record.language || "auto",
          expected_speakers: Number(record.expected_speakers) || 0,
          allow_overflow: Boolean(record.allow_overflow),
        },
      });
      uploadId = started.id;
      chunkSize = uploadChunkSize(started.max_chunk_bytes);
      record.chunks = resplitChunks(record.chunks, chunkSize, record.mime);
      record.chunk_bytes = chunkSize;
      received = [];
    }
    record.upload_id = uploadId;
    record.state = "uploading";
    await persist(record);

    const local = record.chunks
      .map((chunk) => Number(chunk.index))
      .filter((index) => Number.isInteger(index) && index >= 0)
      .sort((left, right) => left - right);
    const missing = recoveryIndices(local, received);

    for (let position = 0; position < missing.length; position += 1) {
      const index = missing[position];
      const piece = record.chunks.find((chunk) => Number(chunk.index) === index);
      if (!piece) {
        continue;
      }
      setStatus(
        recoveryStatus,
        `Uploading piece ${position + 1} of ${missing.length}…`,
      );
      let attempt = 0;
      while (true) {
        try {
          await sendChunk(uploadId, index, piece.blob);
          break;
        } catch (error) {
          if (isFatal(error)) {
            throw error;
          }
          attempt += 1;
          setStatus(
            recoveryStatus,
            `Connection trouble (${error.message}). Retrying; the recording stays on this device.`,
            true,
          );
          await sleep(retryDelayMs(attempt));
        }
      }
    }
    const completeCount = completionCount(local, received);
    if (completeCount < 1) {
      throw new Error("no complete piece was uploaded");
    }
    const done = await apiFetch(
      `/api/uploads/${encodeURIComponent(uploadId)}/complete`,
      { method: "POST", body: { chunks: completeCount } },
    );
    record.job_id = done.job_id;
    record.state = "complete";
    await persist(record);
    recoverySection.hidden = true;
    finishedRecord = record;
    finishedSection.hidden = false;
    finishedStatus.textContent =
      "The upload is complete and the transcript is being prepared.";
    transcriptLink.href = `/jobs/${encodeURIComponent(done.job_id)}`;
    transcriptLink.hidden = false;
    setStatus(recoveryStatus, "");
    await refreshCopies();
  } catch (error) {
    setStatus(
      recoveryStatus,
      `Could not finish the upload: ${error.message}. The recording stays on this device.`,
      true,
    );
  } finally {
    recoveryFinish.disabled = false;
  }
}
form.addEventListener("submit", startRecording);
stopButton.addEventListener("click", stopRecording);
saveCopyButton.addEventListener("click", () => {
  if (finishedRecord) {
    downloadCopy(finishedRecord);
  }
});
recoveryFinish.addEventListener("click", () => {
  if (recoveryRecord) {
    recover(recoveryRecord.id);
  }
});
recoveryDownload.addEventListener("click", () => {
  if (recoveryRecord) {
    downloadCopy(recoveryRecord);
  }
});
recoveryRemove.addEventListener("click", async () => {
  if (!recoveryRecord) {
    return;
  }
  const sure = window.confirm(
    "Remove this unfinished recording from this device? The server keeps only the pieces it already has.",
  );
  if (!sure) {
    return;
  }
  try {
    await removeRecording(recoveryRecord.id);
    recoveryRecord = null;
    recoverySection.hidden = true;
    await refreshCopies();
  } catch (error) {
    setStatus(recoveryStatus, "Could not remove that copy.", true);
  }
});

bindModelLanguage(modelSelect, languageSelect);
titleInput.value = defaultTitle();

if (!window.isSecureContext) {
  secureNote.textContent =
    "This page is not a secure origin. On a phone, install the local certificate and open the HTTPS address printed by the server.";
} else if (!microphoneAvailable()) {
  secureNote.textContent =
    "This browser does not expose a microphone to web pages.";
}
if (!recordingsSupported()) {
  setStatus(
    copiesStatus,
    "This browser cannot keep a local copy. If the page closes, the unsent audio is lost.",
    true,
  );
}

refreshCopies();
loadRecovery();