// The service worker logic, built as a factory so the Node suite can drive it
// with a fake chrome.* and a fake IndexedDB-backed store. background.js only
// wires the real globals to these handlers.

import { MynaApi } from "./api.js";
import { sanitizeTitle } from "./sanitize.js";
import { permissionPatternFor, validateSettings, validateToken } from "./settings.js";
import { isCapturableUrl } from "./tabs.js";
import { uploadPendingChunks } from "./uploader.js";
import { backoffDelay } from "./backoff.js";
import * as states from "./state.js";

const ACTION_TITLE = "Myna - record this tab";
const RECORDING_TITLE = "Myna is recording this tab";
const OFFSCREEN_URL = "offscreen.html";
const OFFSCREEN_JUSTIFICATION = "Record the audio of the tab the student chose, and let them keep hearing it.";
const ALARM_NAME = "myna-upload-retry";
const HEARTBEAT_ALARM = "myna-heartbeat";
const HEARTBEAT_STALE_MS = 30000;
const PERMANENT_STATUSES = [404, 409, 413, 422];
const DEFAULT_MAX_CHUNKS = 2000;

export function createWorker(options) {
  const { chrome, store } = options;
  const fetchImpl = options.fetchImpl || ((url, init) => globalThis.fetch(url, init));
  const now = options.now || (() => Date.now());
  const apiTimeoutMs = Number(options.apiTimeoutMs) > 0 ? Number(options.apiTimeoutMs) : 0;

  let chain = Promise.resolve();
  let flushPromise = null;
  let flushQueued = false;

  function serial(task) {
    const run = chain.then(task, task);
    chain = run.then(() => undefined, () => undefined);
    return run;
  }

  function readCore() {
    return chrome.storage.local.get({ settings: null, token: "", consent: null, active: null, retry: null, heartbeat: null });
  }

  function messageFor(error) {
    if (error && typeof error.message === "string" && error.message) return error.message;
    return "Something went wrong in the extension. Press Stop, then try again.";
  }

  function apiFor(baseUrl, token) {
    const settings = { baseUrl, token };
    if (fetchImpl) settings.fetchImpl = fetchImpl;
    if (apiTimeoutMs) settings.timeoutMs = apiTimeoutMs;
    return new MynaApi(settings);
  }

  // Which failures are worth retrying. A refused token is fixable by the
  // student; only a handful of per-upload answers are truly permanent.
  function classifyFailure(error) {
    const status = Number(error && error.status) || 0;
    if (status === 401 || status === 403) return "auth";
    if (PERMANENT_STATUSES.includes(status)) return "permanent";
    if (status === 400) {
      const detail = String((error && (error.detail || error.message)) || "");
      if (/chunk index|index must be below|part index/i.test(detail)) return "permanent";
    }
    return "retry";
  }

  async function readySettings() {
    const { settings, token } = await readCore();
    const tokenCheck = validateToken(token);
    if (!tokenCheck.ok) {
      return { error: "Add your personal Myna token in Options first: the extension can't sign in without it." };
    }
    const checked = validateSettings(settings || {});
    if (!checked.ok) return { error: "Myna's settings need fixing: " + Object.values(checked.errors)[0] };
    return { settings: checked.settings, token: tokenCheck.token };
  }

  async function setRecordingBadge(on) {
    await chrome.action.setBadgeBackgroundColor({ color: "#C62828" });
    await chrome.action.setBadgeText({ text: on ? "REC" : "" });
    await chrome.action.setTitle({ title: on ? RECORDING_TITLE : ACTION_TITLE });
  }

  // The offscreen document says "still here" every few seconds. If those stop,
  // an alarm notices even with the popup closed and ends the recording honestly.
  async function armHeartbeat() {
    if (!chrome.alarms || !chrome.alarms.create) return;
    try {
      await chrome.alarms.create(HEARTBEAT_ALARM, { periodInMinutes: 1 });
    } catch {
      // the alarm is a backstop; the popup still reconciles on open
    }
  }

  async function clearHeartbeat() {
    if (chrome.alarms && chrome.alarms.clear) {
      try {
        await chrome.alarms.clear(HEARTBEAT_ALARM);
      } catch {
        // nothing to clear
      }
    }
    const { heartbeat } = await readCore();
    if (heartbeat) await chrome.storage.local.set({ heartbeat: null });
  }

  async function patchActive(patch) {
    const { active } = await readCore();
    if (!active) return null;
    const next = { ...active, ...patch };
    await chrome.storage.local.set({ active: next });
    return next;
  }

  function nextState(current, event, detail = {}) {
    try {
      return states.transition({ name: current || states.IDLE }, event, detail).name;
    } catch {
      return models[event] || current;
    }
  }

  const models = {
    start: states.STARTING,
    "capture-ready": states.RECORDING,
    stop: states.UPLOADING,
    "uploads-finished": states.COMPLETING,
    complete: states.DONE,
    fail: states.ERROR,
  };
  async function ensureOffscreen() {
    if (chrome.offscreen && chrome.offscreen.hasDocument) {
      const existing = await chrome.offscreen.hasDocument();
      if (existing) return;
    }
    await chrome.offscreen.createDocument({
      url: OFFSCREEN_URL,
      reasons: ["USER_MEDIA"],
      justification: OFFSCREEN_JUSTIFICATION,
    });
  }

  function sendToOffscreen(message, timeoutMs = 15000) {
    return new Promise((resolve) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        resolve({ ok: false, error: "The recording page didn't answer in time." });
      }, timeoutMs);
      chrome.runtime.sendMessage({ target: "offscreen", ...message }, (reply) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: "The recording page isn't open." });
          return;
        }
        resolve(reply || { ok: false, error: "The recording page didn't answer." });
      });
    });
  }
  async function offscreenExists() {
    if (chrome.runtime && typeof chrome.runtime.getContexts === "function") {
      try {
        const contexts = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
        if (Array.isArray(contexts)) return contexts.length > 0;
      } catch {
        // fall through to hasDocument
      }
    }
    if (chrome.offscreen && typeof chrome.offscreen.hasDocument === "function") {
      try {
        return Boolean(await chrome.offscreen.hasDocument());
      } catch {
        return false;
      }
    }
    return false;
  }

  async function recorderAlive(recordingId) {
    if (!(await offscreenExists())) return false;
    const reply = await sendToOffscreen({ type: "state" }, 2000);
    if (!reply || !reply.ok) return false;
    return recordingId ? reply.recording === recordingId : Boolean(reply.recording);
  }

  // Sending stop is not enough on its own: a recorder that failed to reply must
  // still be ended before the badge goes dark. Closing the offscreen document
  // guarantees capture stops.
  async function endCapture() {
    const reply = await sendToOffscreen({ type: "stop" }, 20000);
    let closed = false;
    if (chrome.offscreen && chrome.offscreen.closeDocument) {
      try {
        await chrome.offscreen.closeDocument();
        closed = true;
      } catch {
        // no document was open
      }
    }
    if ((reply && reply.ok) || closed) {
      await setRecordingBadge(false);
      return { ok: true, forced: !(reply && reply.ok) };
    }
    // Capture could neither confirm nor be closed: keep the indicator on.
    await setRecordingBadge(true);
    return { ok: false, error: "Myna couldn't confirm that recording stopped. Press Stop again." };
  }
  async function startRecording(message) {
    const gate = await readySettings();
    if (gate.error) return { ok: false, error: gate.error };
    const { settings, token } = gate;

    if (!message || !Number.isInteger(message.tabId)) {
      return { ok: false, error: "Myna couldn't tell which tab to record. Open the lecture tab, click the Myna icon and press Start." };
    }
    const urlCheck = isCapturableUrl(message.url);
    if (!urlCheck.ok) return { ok: false, error: urlCheck.reason };
    if (message.source !== "popup") {
      return { ok: false, error: "Myna only starts recording from the Start button in its popup." };
    }

    const { consent, active } = await readCore();
    if (!consent || consent.accepted !== true) {
      return { ok: false, error: "Tick the box to confirm you will follow your course's recording policy before Myna records." };
    }
    if (active && (active.state === states.RECORDING || active.state === states.STARTING)) {
      return { ok: false, error: "Myna is already recording a tab. Press Stop before starting another." };
    }

    let granted = false;
    try {
      granted = await chrome.permissions.contains({ origins: [permissionPatternFor(settings.serverUrl)] });
    } catch {
      granted = false;
    }
    if (!granted) {
      return { ok: false, error: "Myna needs permission to talk to " + settings.serverUrl + ". Open Options from the popup, check the address and press Save." };
    }
    const api = apiFor(settings.serverUrl, token);
    const title = sanitizeTitle(message.title || "Tab recording");
    let session;
    try {
      session = await api.createUpload({
        title,
        model: settings.model,
        language: settings.language,
        expectedSpeakers: settings.expectedSpeakers,
      });
    } catch (error) {
      return { ok: false, error: messageFor(error) };
    }
    if (!session || !session.id) {
      return { ok: false, error: "Myna's server didn't send an upload id. Check that the server is up to date." };
    }
    const maxChunks = Number(session.max_chunks) > 0 ? Number(session.max_chunks) : DEFAULT_MAX_CHUNKS;
    const maxChunkBytes = Number(session.max_chunk_bytes) > 0 ? Number(session.max_chunk_bytes) : 0;
    const recordingId = crypto.randomUUID();
    const createdAt = new Date().toISOString();
    await store.putRecording({
      id: recordingId,
      title,
      createdAt,
      stoppedAt: null,
      stopped: false,
      uploadId: session.id,
      serverUrl: settings.serverUrl,
      model: settings.model,
      language: settings.language,
      expectedSpeakers: settings.expectedSpeakers,
      maxChunks,
      maxChunkBytes,
      jobId: null,
      error: null,
    });
    let streamId;
    try {
      streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: message.tabId });
    } catch {
      await store.updateRecording(recordingId, { stopped: true, abandoned: true, stoppedAt: new Date().toISOString() });
      return { ok: false, error: "Chrome wouldn't let Myna capture this tab. Reload the lecture tab, open Myna from the toolbar and press Start again." };
    }

    try {
      await ensureOffscreen();
    } catch {
      await store.updateRecording(recordingId, { stopped: true, abandoned: true, stoppedAt: new Date().toISOString() });
      return { ok: false, error: "Myna couldn't open its recording helper. Reload the extension in chrome://extensions and try again." };
    }

    const started = await sendToOffscreen({ type: "start", streamId, recordingId, maxChunks, maxChunkBytes }, 20000);
    if (!started.ok) {
      if (chrome.offscreen && chrome.offscreen.closeDocument) {
        try {
          await chrome.offscreen.closeDocument();
        } catch {
          // already gone
        }
      }
      await store.updateRecording(recordingId, { stopped: true, abandoned: true, stoppedAt: new Date().toISOString(), error: started.error });
      return { ok: false, error: started.error || "Myna couldn't start recording this tab." };
    }

    await chrome.storage.local.set({
      active: {
        recordingId,
        uploadId: session.id,
        serverUrl: settings.serverUrl,
        tabId: message.tabId,
        title,
        startedAt: now(),
        state: nextState(nextState(null, "start"), "capture-ready"),
        jobId: null,
        error: null,
        chunksSeen: 0,
        chunksAcked: 0,
        maxChunks,
        maxChunkBytes,
      },
    });
    await setRecordingBadge(true);
    await chrome.storage.local.set({ heartbeat: { recordingId, at: now() } });
    await armHeartbeat();
    return { ok: true, recordingId };
  }
  async function stopRecording(reason = "") {
    const { active } = await readCore();
    if (!active) return { ok: true };
    if (active.state === states.RECORDING || active.state === states.STARTING) {
      const ended = await endCapture();
      if (!ended.ok) {
        await patchActive({ error: ended.error });
        return { ok: false, error: ended.error };
      }
      await store.updateRecording(active.recordingId, { stopped: true, stoppedAt: new Date().toISOString() });
      await patchActive({ state: nextState(active.state, "stop"), stoppedReason: reason || null });
    }
    await clearHeartbeat();
    scheduleFlush();
    return { ok: true };
  }

  async function onChunkReady(message) {
    const { active } = await readCore();
    if (!active || active.recordingId !== message.recordingId) return { ok: true };
    const seen = Math.max(active.chunksSeen || 0, Number(message.index) + 1);
    await patchActive({ chunksSeen: seen });
    scheduleFlush();
    return { ok: true };
  }

  async function onRecorderError(message) {
    const reason = message.message || "Myna's recorder stopped unexpectedly.";
    const { active } = await readCore();
    if (!active || (message.recordingId && active.recordingId !== message.recordingId)) return { ok: false, error: reason };
    if (active.state === states.RECORDING || active.state === states.STARTING) {
      await patchActive({ error: reason });
      return stopRecording(reason);
    }
    await patchActive({ error: reason });
    return { ok: false, error: reason };
  }

  async function onHeartbeat(message) {
    const { active } = await readCore();
    if (!active || !message.recordingId || active.recordingId !== message.recordingId) return { ok: true };
    await chrome.storage.local.set({ heartbeat: { recordingId: message.recordingId, at: now() } });
    return { ok: true };
  }

  function scheduleFlush() {
    if (flushPromise) {
      flushQueued = true;
      return flushPromise;
    }
    flushPromise = (async () => {
      let result;
      do {
        flushQueued = false;
        result = await flushOnce();
      } while (flushQueued);
      return result;
    })().finally(() => {
      flushPromise = null;
    });
    return flushPromise;
  }

  async function pendingRecordings() {
    const { active } = await readCore();
    const recordings = await store.listRecordings();
    return recordings.filter((recording) => {
      if (!recording.uploadId || recording.jobId || recording.abandoned) return false;
      if (recording.stopped) return true;
      return Boolean(active && active.recordingId === recording.id && (active.state === states.RECORDING || active.state === states.STARTING));
    });
  }

  async function flushOnce() {
    const { token } = await readCore();
    const pending = await pendingRecordings();
    if (pending.length === 0) {
      await clearRetryAlarm();
      return { ok: true, nothingToDo: true };
    }
    const tokenCheck = validateToken(token);
    if (!tokenCheck.ok) {
      const error = "Add your personal Myna token in Options so the recording can be sent.";
      await patchActive({ error });
      await scheduleRetryAlarm();
      return { ok: false, error };
    }

    let retry = false;
    for (const recording of pending) {
      try {
        const result = await uploadPendingChunks({ api: apiFor(recording.serverUrl, tokenCheck.token), store, recordingId: recording.id });
        if (result.pending > 0) retry = true;
        await applyResult(recording, result);
      } catch (error) {
        const message = messageFor(error);
        const kind = classifyFailure(error);
        if (kind === "permanent") {
          await handlePermanentFailure(recording.id, message);
        } else {
          retry = true;
          if (kind === "auth") await pauseUploads(recording.id);
          else await noteRetry(recording.id, message);
        }
      }
    }
    if (retry) await scheduleRetryAlarm();
    else await clearRetryAlarm();
    return { ok: true, retry };
  }
  async function applyResult(recording, result) {
    if (recording.uploadPaused || recording.error) {
      await store.updateRecording(recording.id, { uploadPaused: false, error: null });
    }
    const { active } = await readCore();
    const isActive = Boolean(active && active.recordingId === recording.id);
    if (result.jobId) {
      await store.updateRecording(recording.id, { jobId: result.jobId, error: null });
      if (isActive) {
        await patchActive({ state: nextState(active.state, "complete"), jobId: result.jobId, chunksSeen: result.total, chunksAcked: result.acked, error: null });
        await setRecordingBadge(false);
      }
      return;
    }
    if (result.total === 0 && recording.stopped) {
      const message = "That recording had no audio in it, so there was nothing to send. Record the tab again and start the lecture first.";
      await store.updateRecording(recording.id, { abandoned: true, error: message });
      if (isActive) {
        await patchActive({ state: nextState(active.state, "fail"), error: message });
        await setRecordingBadge(false);
      }
      return;
    }
    if (isActive) {
      await patchActive({
        chunksSeen: Math.max(active.chunksSeen || 0, result.total),
        chunksAcked: Math.max(active.chunksAcked || 0, result.acked),
        error: null,
      });
    }
  }

  async function noteRetry(recordingId, message) {
    const { active } = await readCore();
    if (active && active.recordingId === recordingId) await patchActive({ error: message });
  }

  // A refused token is fixable: keep capturing, keep the parts, and show the
  // student what to do. Only the message changes; the recording state does not.
  async function pauseUploads(recordingId) {
    const { active } = await readCore();
    const live = Boolean(active && active.recordingId === recordingId && (active.state === states.RECORDING || active.state === states.STARTING));
    const message = live
      ? "Myna can't upload: your token was refused. Recording continues on this computer; fix the token in Options and the upload resumes."
      : "Myna can't upload: your token was refused. The recording is safe on this computer; fix the token in Options and the upload resumes.";
    await store.updateRecording(recordingId, { uploadPaused: true, error: message });
    if (active && active.recordingId === recordingId) await patchActive({ error: message, uploadPaused: true });
  }

  async function handlePermanentFailure(recordingId, message) {
    const { active } = await readCore();
    const isActive = Boolean(active && active.recordingId === recordingId);
    const live = isActive && (active.state === states.RECORDING || active.state === states.STARTING);
    if (live) {
      // Stop capture first, then go dark: never leave the recorder running
      // with the indicator off.
      const ended = await endCapture();
      if (!ended.ok) {
        await patchActive({ error: message + " " + ended.error });
        await setRecordingBadge(true);
        return;
      }
      await store.updateRecording(recordingId, { stopped: true, stoppedAt: new Date().toISOString(), abandoned: true, error: message });
      await patchActive({ state: nextState(active.state, "fail"), error: message });
      await clearHeartbeat();
      await setRecordingBadge(false);
      return;
    }
    // Only this recording failed. Another recording may be capturing right
    // now: its badge, its capture and its state must not be touched.
    await store.updateRecording(recordingId, { abandoned: true, error: message });
    if (isActive) await patchActive({ state: nextState(active.state, "fail"), error: message });
  }
  async function scheduleRetryAlarm() {
    const { retry } = await readCore();
    const attempt = Math.max(1, Number(retry && retry.attempt) || 1);
    const delayMs = backoffDelay(attempt);
    await chrome.storage.local.set({ retry: { attempt: attempt + 1, delayMs } });
    if (chrome.alarms && chrome.alarms.create) {
      try {
        await chrome.alarms.create(ALARM_NAME, { when: now() + delayMs });
      } catch {
        // alarms are unavailable; the next chunk or popup open retries
      }
    }
    return delayMs;
  }

  async function clearRetryAlarm() {
    if (chrome.alarms && chrome.alarms.clear) {
      try {
        await chrome.alarms.clear(ALARM_NAME);
      } catch {
        // nothing to clear
      }
    }
    const { retry } = await readCore();
    if (retry) await chrome.storage.local.set({ retry: null });
  }

  async function reconcile() {
    const { active } = await readCore();
    if (!active) {
      await clearHeartbeat();
      await setRecordingBadge(false);
      const pending = await pendingRecordings();
      if (pending.length) scheduleFlush();
      return;
    }
    if (active.state === states.RECORDING || active.state === states.STARTING) {
      if (!(await recorderAlive(active.recordingId))) {
        const message = "Chrome closed while Myna was recording, so recording stopped. The part before that is being sent.";
        await store.updateRecording(active.recordingId, { stopped: true, stoppedAt: new Date().toISOString(), interrupted: true });
        await patchActive({ state: nextState(active.state, "stop"), error: message });
        await clearHeartbeat();
        await setRecordingBadge(false);
      } else {
        await setRecordingBadge(true);
        await armHeartbeat();
        scheduleFlush();
        return;
      }
    } else {
      await clearHeartbeat();
      await setRecordingBadge(false);
    }
    if (!active.jobId && active.state !== states.DONE) scheduleFlush();
  }
  // Runs on the heartbeat alarm. A live recorder keeps writing a timestamp; a
  // dead one leaves it stale, and the recording becomes honestly interrupted.
  async function checkHeartbeat() {
    const { active, heartbeat } = await readCore();
    if (!active || (active.state !== states.RECORDING && active.state !== states.STARTING)) {
      await clearHeartbeat();
      return { ok: true, idle: true };
    }
    const at = Number(heartbeat && heartbeat.at);
    const same = Boolean(heartbeat && heartbeat.recordingId === active.recordingId);
    if (same && Number.isFinite(at) && now() - at < HEARTBEAT_STALE_MS) {
      await setRecordingBadge(true);
      return { ok: true, live: true };
    }
    await endCapture();
    const message = "Myna's recording helper stopped answering, so recording stopped. The part before that is being sent.";
    await store.updateRecording(active.recordingId, { stopped: true, stoppedAt: new Date().toISOString(), interrupted: true });
    await patchActive({ state: nextState(active.state, "stop"), error: message });
    await clearHeartbeat();
    await setRecordingBadge(false);
    scheduleFlush();
    return { ok: false, error: message };
  }

  async function onSettingsChanged() {
    return scheduleFlush();
  }

  async function getStatus() {
    const { settings, token, consent, active, retry } = await readCore();
    const checked = validateSettings(settings || {});
    const serverUrl = (active && active.serverUrl) || checked.settings.serverUrl;
    const state = active ? active.state : states.IDLE;
    return {
      ok: true,
      state,
      hasToken: validateToken(token).ok,
      consentAccepted: Boolean(consent && consent.accepted),
      settings: checked.settings,
      settingsError: checked.ok ? null : Object.values(checked.errors)[0],
      title: active ? active.title : "",
      startedAt: active ? active.startedAt : null,
      elapsedMs: active && state === states.RECORDING ? now() - active.startedAt : 0,
      seen: active ? active.chunksSeen || 0 : 0,
      uploaded: active ? active.chunksAcked || 0 : 0,
      jobId: active ? active.jobId || null : null,
      jobPage: active && active.jobId ? String(serverUrl).replace(/\/+$/, "") + "/jobs/" + encodeURIComponent(active.jobId) : null,
      error: active ? active.error || null : null,
      recordingId: active ? active.recordingId : null,
      retrying: Boolean(retry),
    };
  }

  async function jobStatus(jobId) {
    if (!jobId) return { ok: true, job: null };
    const { settings, token, active } = await readCore();
    const tokenCheck = validateToken(token);
    if (!tokenCheck.ok) return { ok: false, error: "Add your personal Myna token in Options first." };
    const checked = validateSettings(settings || {});
    const baseUrl = (active && active.serverUrl) || checked.settings.serverUrl;
    try {
      return { ok: true, job: await apiFor(baseUrl, tokenCheck.token).getJob(jobId) };
    } catch (error) {
      return { ok: false, error: messageFor(error) };
    }
  }
  async function activeCanBeRemoved(active) {
    if (!active) return true;
    if (active.state === states.DONE) return true;
    // Removing a stopped-but-unsent recording is how the student cancels the
    // retries the brief says continue until they cancel.
    if (active.state === states.UPLOADING || active.state === states.COMPLETING) return true;
    if (active.state === states.ERROR) return !(await recorderAlive(active.recordingId));
    return false;
  }

  async function forgetRecording(recordingId) {
    const { active } = await readCore();
    const isActive = Boolean(active && active.recordingId === recordingId);
    if (isActive && !(await activeCanBeRemoved(active))) {
      return { ok: false, error: "Myna can't remove the recording while it is being captured. Press Stop first." };
    }
    await store.deleteRecording(recordingId);
    if (isActive) {
      await chrome.storage.local.set({ active: null });
      await setRecordingBadge(false);
    }
    const remaining = await pendingRecordings();
    if (remaining.length) scheduleFlush();
    else await clearRetryAlarm();
    return { ok: true };
  }

  async function pruneOlderThan(days) {
    const cutoff = now() - Math.max(1, Number(days) || 30) * 24 * 60 * 60 * 1000;
    const { active } = await readCore();
    const recordings = await store.listRecordings();
    let removed = 0;
    for (const recording of recordings) {
      const created = Date.parse(recording.createdAt);
      if (!Number.isFinite(created) || created >= cutoff) continue;
      if (active && active.recordingId === recording.id) continue;
      await store.deleteRecording(recording.id);
      removed += 1;
    }
    return { ok: true, removed };
  }
  async function handleMessage(message) {
    switch (message.type) {
      case "status":
        return getStatus();
      case "resume":
        await serial(reconcile);
        return getStatus();
      case "start":
        return serial(() => startRecording(message));
      case "stop":
        return serial(() => stopRecording(message.reason || ""));
      case "chunk-ready":
        return serial(() => onChunkReady(message));
      case "capture-ended":
        return serial(() => stopRecording(message.reason || "The audio from that tab stopped, so Myna stopped recording."));
      case "recorder-error":
        return serial(() => onRecorderError(message));
      case "recorder-stopped":
        return { ok: true };
      case "heartbeat":
        return onHeartbeat(message);
      case "settings-changed":
        return onSettingsChanged();
      case "job":
        return jobStatus(message.jobId);
      case "consent":
        await chrome.storage.local.set({ consent: { accepted: true, at: new Date().toISOString() } });
        return { ok: true };
      case "forget-recording":
        return serial(() => forgetRecording(message.recordingId));
      case "prune-older-than":
        return serial(() => pruneOlderThan(message.days));
      default:
        return { ok: false, error: "Unknown request: " + message.type };
    }
  }
  function onMessage(message, sender, sendResponse) {
    if (!message || message.target !== "worker") return false;
    Promise.resolve(handleMessage(message, sender)).then(sendResponse, (error) => sendResponse({ ok: false, error: messageFor(error) }));
    return true;
  }

  async function onInstalled() {
    await serial(reconcile);
  }

  async function onStartup() {
    await serial(reconcile);
  }

  async function onTabRemoved(tabId) {
    return serial(async () => {
      const { active } = await readCore();
      if (active && active.tabId === tabId && (active.state === states.RECORDING || active.state === states.STARTING)) {
        await stopRecording("You closed the recorded tab, so recording stopped.");
      }
    });
  }

  async function onTabUpdated(tabId, changeInfo) {
    if (!changeInfo) return undefined;
    if (changeInfo.status !== "loading" && typeof changeInfo.url !== "string") return undefined;
    return serial(async () => {
      const { active } = await readCore();
      if (active && active.tabId === tabId && (active.state === states.RECORDING || active.state === states.STARTING)) {
        await stopRecording("You left the recorded tab, so recording stopped.");
      }
    });
  }

  function onAlarm(alarm) {
    if (!alarm) return undefined;
    if (alarm.name === HEARTBEAT_ALARM) return serial(checkHeartbeat);
    if (alarm.name !== ALARM_NAME) return undefined;
    return scheduleFlush();
  }

  return {
    handleMessage,
    onMessage,
    getStatus,
    startRecording,
    stopRecording,
    reconcile,
    scheduleFlush,
    flushOnce,
    pendingRecordings,
    onInstalled,
    onStartup,
    onTabRemoved,
    onTabUpdated,
    onAlarm,
    onSettingsChanged,
  };
}