// The popup is only a view: every action goes through the worker.

import { formatBytes, formatDate, formatElapsed, formatParts } from "./lib/format.js";
import { recordingFilename } from "./lib/sanitize.js";
import * as store from "./lib/store.js";

const el = (id) => document.getElementById(id);
const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;
let status = null;
let playerUrl = null;
let jobTimer = null;
let refreshing = false;

async function send(message) {
  try {
    const reply = await chrome.runtime.sendMessage({ target: "worker", ...message });
    return reply || { ok: false, error: "Myna's background worker didn't answer." };
  } catch {
    return { ok: false, error: "Myna's background worker isn't answering. Close this popup and open it again." };
  }
}

function setText(id, text) {
  const node = el(id);
  if (node) node.textContent = text;
}

function show(id, visible) {
  const node = el(id);
  if (node) node.hidden = !visible;
}

const STATE_TEXT = {
  starting: "Starting...",
  recording: "Recording this tab",
  uploading: "Sending the last parts",
  completing: "Finishing the transcript request",
  done: "Transcript requested",
  error: "Myna stopped - see below",
  idle: "Ready to record",
};
function render() {
  const s = status || {};
  const state = s.state || "idle";
  const starting = state === "starting";
  const recording = state === "recording";
  const waiting = state === "uploading" || state === "completing";
  const done = state === "done";
  const failed = state === "error";
  const needsSetup = !s.hasToken || Boolean(s.settingsError);
  const busy = recording || starting;

  el("dot").className = "dot" + (recording ? " live" : done ? " done" : waiting || starting ? " busy" : failed ? " error" : "");
  setText("state-line", STATE_TEXT[state] || STATE_TEXT.idle);

  show("timer-line", recording);
  if (recording) {
    setText("timer", formatElapsed(Date.now() - (s.startedAt || Date.now())));
    setText("audio-hint", s.seen ? "" : "Waiting for audio from the tab...");
  }

  const showUpload = recording || waiting || done;
  show("upload-line", showUpload);
  if (showUpload) {
    const parts = formatParts(s.uploaded || 0, s.seen || 0);
    setText("upload-line", done ? parts + " - all sent" : parts + " - sending in the background");
  }

  const error = s.error || s.settingsError;
  show("error-line", Boolean(error));
  if (error) setText("error-line", error);

  show("setup", needsSetup);
  if (needsSetup) {
    setText("setup-text", !s.hasToken
      ? "Myna needs a personal token before it can record. Create one on the web app's settings page."
      : "Myna's settings need fixing before it can record.");
  }

  const understand = el("understand");
  show("consent-row", !s.consentAccepted);
  const canStart = !needsSetup && !busy && (s.consentAccepted || Boolean(understand && understand.checked));
  el("start").hidden = busy;
  el("start").disabled = !canStart;
  el("stop").hidden = !recording;

  show("job-line", done && Boolean(s.jobPage));
  if (done && s.jobPage) el("job-link").href = s.jobPage;
}
async function pollJob() {
  const s = status || {};
  if (!s.jobId) return;
  const reply = await send({ type: "job", jobId: s.jobId });
  if (!reply.ok) {
    setText("job-state", reply.error || "");
    return;
  }
  const job = reply.job || {};
  const progress = typeof job.progress === "number" ? Math.round(job.progress * 100) : null;
  let text = "Queued for transcription";
  if (job.state === "running") text = "Transcribing" + (progress === null ? "..." : " - " + progress + "%");
  if (job.state === "done") text = "Transcript ready";
  if (job.state === "failed") text = "The server couldn't transcribe it: " + (job.message || "no reason given");
  if (job.state === "cancelled") text = "The job was cancelled";
  setText("job-state", text);
  if (job.state === "done" || job.state === "failed" || job.state === "cancelled") {
    if (jobTimer) clearInterval(jobTimer);
    jobTimer = null;
  }
}

function startJobPolling() {
  if (jobTimer) return;
  void pollJob();
  jobTimer = setInterval(pollJob, 5000);
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    status = await send({ type: "status" });
    render();
    if (status.state === "done" && status.jobId) startJobPolling();
  } finally {
    refreshing = false;
  }
}

async function onStart() {
  const understand = el("understand");
  if (!status || (!status.consentAccepted && !(understand && understand.checked))) {
    show("error-line", true);
    setText("error-line", "Tick the box to confirm you will follow your course's recording policy.");
    return;
  }
  if (!status.consentAccepted) await send({ type: "consent" });
  el("start").disabled = true;

  let tab = null;
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    tab = tabs && tabs[0] ? tabs[0] : null;
  } catch {
    tab = null;
  }

  const reply = await send({
    type: "start",
    source: "popup",
    tabId: tab ? tab.id : null,
    title: tab ? tab.title : "",
    url: tab ? tab.url : "",
  });
  if (!reply.ok) {
    show("error-line", true);
    setText("error-line", reply.error || "Myna couldn't start recording.");
  }
  await refresh();
}
async function onStop() {
  el("stop").disabled = true;
  const reply = await send({ type: "stop" });
  if (!reply.ok && reply.error) {
    show("error-line", true);
    setText("error-line", reply.error);
  }
  await refresh();
  await renderRecordings();
  el("stop").disabled = false;
}

function actionButton(label, handler) {
  const node = document.createElement("button");
  node.type = "button";
  node.className = "link";
  node.textContent = label;
  node.addEventListener("click", handler);
  return node;
}

async function renderRecordings() {
  const list = el("recordings");
  list.textContent = "";
  let recordings = [];
  try {
    recordings = await store.listRecordings();
  } catch {
    recordings = [];
  }
  show("no-recordings", recordings.length === 0);

  const activeId = status && status.recordingId;
  const activeCapturing = Boolean(status && (status.state === "recording" || status.state === "starting"));
  const cutoff = Date.now() - THIRTY_DAYS_MS;
  let totalBytes = 0;
  let hasOld = false;
  for (const recording of recordings) {
    let stats = { total: 0, bytes: 0 };
    try {
      stats = await store.chunkStats(recording.id);
    } catch {
      stats = { total: 0, bytes: 0 };
    }
    totalBytes += stats.bytes || 0;
    const created = Date.parse(recording.createdAt);
    if (Number.isFinite(created) && created < cutoff) hasOld = true;

    const item = document.createElement("li");
    const title = document.createElement("div");
    title.className = "rec-title";
    title.textContent = recording.title || "Tab recording";
    const meta = document.createElement("div");
    meta.className = "rec-meta";
    meta.textContent = formatDate(recording.createdAt) + " - " + formatBytes(stats.bytes);
    const actions = document.createElement("div");
    actions.className = "rec-actions";
    actions.append(actionButton("Play", () => play(recording)), actionButton("Save as file", () => save(recording)));
    const cannotRemove = activeId === recording.id && activeCapturing;
    if (!cannotRemove) actions.append(actionButton("Remove local copy", () => remove(recording.id)));
    item.append(title, meta, actions);
    list.append(item);
  }
  const storageLine = el("storage-line");
  if (storageLine) {
    storageLine.hidden = recordings.length === 0;
    let text = "Recordings on this computer use " + formatBytes(totalBytes) + ".";
    if (navigator.storage && typeof navigator.storage.estimate === "function") {
      try {
        const estimate = await navigator.storage.estimate();
        if (estimate && Number(estimate.quota) > 0) {
          text += " This browser allows about " + formatBytes(estimate.quota) + " for the extension.";
        }
      } catch {
        // the total we computed is enough
      }
    }
    storageLine.textContent = text;
  }
  show("prune", hasOld);
}
async function play(recording) {
  try {
    const blob = await store.assembleBlob(recording.id);
    if (playerUrl) URL.revokeObjectURL(playerUrl);
    playerUrl = URL.createObjectURL(blob);
    const player = el("player");
    player.src = playerUrl;
    player.hidden = false;
    await player.play().catch(() => {});
  } catch (error) {
    show("error-line", true);
    setText("error-line", "Myna couldn't play this recording: " + (error && error.message ? error.message : "unknown error"));
  }
}

async function save(recording) {
  const blob = await store.assembleBlob(recording.id);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = recordingFilename(recording.title, new Date(recording.createdAt || Date.now()));
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

async function remove(recordingId) {
  const sure = confirm("Remove this local copy? Once it is gone it can't be brought back. The server deletes its own audio after transcription.");
  if (!sure) return;
  const reply = await send({ type: "forget-recording", recordingId });
  if (!reply.ok) {
    show("error-line", true);
    setText("error-line", reply.error || "Myna couldn't remove that recording.");
    return;
  }
  if (playerUrl) {
    URL.revokeObjectURL(playerUrl);
    playerUrl = null;
  }
  const player = el("player");
  player.hidden = true;
  player.removeAttribute("src");
  await refresh();
  await renderRecordings();
}

async function pruneOld() {
  const sure = confirm("Remove every local copy recorded more than 30 days ago? This can't be undone. The server deletes its own audio after transcription.");
  if (!sure) return;
  const reply = await send({ type: "prune-older-than", days: 30 });
  if (!reply.ok) {
    show("error-line", true);
    setText("error-line", reply.error || "Myna couldn't remove the old copies.");
    return;
  }
  setText("error-line", "");
  show("error-line", false);
  await refresh();
  await renderRecordings();
}
el("start").addEventListener("click", onStart);
el("stop").addEventListener("click", onStop);
el("open-options").addEventListener("click", () => chrome.runtime.openOptionsPage());
el("prune").addEventListener("click", pruneOld);
el("understand").addEventListener("change", render);

void (async () => {
  await refresh();
  await renderRecordings();
  await send({ type: "resume" });
  await refresh();
  await renderRecordings();
})();

setInterval(() => {
  const state = status && status.state;
  if (state === "recording" || state === "uploading" || state === "completing" || state === "starting") void refresh();
}, 1500);