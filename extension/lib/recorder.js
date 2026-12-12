// Capture tweaks that used to live inline in the offscreen document. Kept in a
// small module so the stop-the-final-chunk and playback-failure rules can be
// tested without a browser.

export const PLAYBACK_ERROR = "Chrome didn't let Myna play this tab through your speakers, so recording didn't start and the tab will not be left muted. Press Start again.";
export const PLAYBACK_TIMEOUT_MS = 3000;

export function playbackRunning(context) {
  return Boolean(context && context.state === "running");
}

// resume() can stay pending indefinitely when playback is blocked. Give it a
// short window, then treat it as a failure so capture stops instead of hanging.
export async function startPlayback(context, options = {}) {
  if (!context) return false;
  const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : PLAYBACK_TIMEOUT_MS;
  let timer = null;
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => resolve(false), timeoutMs);
  });
  const resumed = Promise.resolve()
    .then(() => context.resume())
    .then(() => true, () => false);
  try {
    const ok = await Promise.race([resumed, timeout]);
    if (!ok) return false;
  } finally {
    if (timer) clearTimeout(timer);
  }
  return playbackRunning(context);
}

export async function closeContext(context) {
  if (!context) return;
  try {
    await context.close();
  } catch {
    // already closed
  }
}

export function stopTracks(stream) {
  if (!stream || typeof stream.getTracks !== "function") return;
  for (const track of stream.getTracks()) {
    try {
      track.stop();
    } catch {
      // already stopped
    }
  }
}

// If the captured audio cannot be played back, capture must stop: otherwise
// Chrome keeps the tab muted and the student hears nothing.
export async function ensureAudible(context, stream, options = {}) {
  if (await startPlayback(context, options)) return { ok: true };
  await closeContext(context);
  stopTracks(stream);
  return { ok: false, error: PLAYBACK_ERROR };
}// Stop only resolves once the recorder's final dataavailable has been written.
// When the recorder is already inactive (the tab closed), the promise is
// resolved by onstop after writeChain drains, so return that, never an early
// count.
export async function stopSession(session) {
  if (!session) return { ok: true, alreadyStopped: true, chunks: 0, bytes: 0 };
  const recorder = session.recorder;
  if (!recorder || recorder.state === "inactive") {
    if (session.stoppedPromise) return session.stoppedPromise;
    return { ok: true, alreadyStopped: true, chunks: session.chunkCount || 0, bytes: session.bytes || 0 };
  }
  try {
    recorder.requestData();
  } catch {
    // nothing buffered
  }
  try {
    recorder.stop();
  } catch {
    return { ok: true, chunks: session.chunkCount || 0, bytes: session.bytes || 0 };
  }
  return session.stoppedPromise;
}

// A chunk the server will refuse must never be written or sent: stop before
// the limit and say so in plain words.
export function limitProblem({ index, size, maxChunks, maxChunkBytes } = {}) {
  const chunkLimit = Number(maxChunks) || 0;
  if (chunkLimit > 0 && Number(index) >= chunkLimit) {
    return "Myna reached this server's limit of " + chunkLimit + " parts, so recording stopped. What was recorded so far will still be transcribed.";
  }
  const byteLimit = Number(maxChunkBytes) || 0;
  if (byteLimit > 0 && Number(size) > byteLimit) {
    return "A part of this recording is bigger than the server accepts, so Myna stopped. What was recorded so far will still be transcribed.";
  }
  return "";
}

export function storageErrorMessage(error) {
  const name = error && error.name ? String(error.name) : "";
  const text = error && error.message ? String(error.message) : "";
  if (name === "QuotaExceededError" || /quota/i.test(name) || /quota/i.test(text)) {
    return "This computer ran out of space for the recording, so Myna stopped. Free some space or remove old recordings, then press Start again.";
  }
  return "Myna couldn't save part of the recording on this computer: " + (text || "storage error") + ". Recording stopped so nothing is silently lost.";
}