// Moves recorded parts from this computer to the server, in order, picking up
// whatever the server already holds. Network, storage and sleeping are injected
// so the resume rules can be tested without either.

import { defaultSleep, withRetry } from "./backoff.js";
import { ChunkQueue, planResume } from "./chunkqueue.js";
import { sha256Hex } from "./sha256.js";

// The worker calls this with one attempt per flush and its alarm schedule is the
// retry path. maxAttempts stays injectable for the unit tests.
export async function uploadPendingChunks(options = {}) {
  const { api, store, recordingId, sleep = defaultSleep, maxAttempts = 1, onProgress = () => {} } = options;
  if (!api) throw new Error("uploadPendingChunks needs an api");
  if (!store) throw new Error("uploadPendingChunks needs a store");

  const recording = await store.getRecording(recordingId);
  if (!recording) throw new Error("That recording isn't on this computer any more.");
  if (!recording.uploadId) throw new Error("This recording has no upload on the server.");
  const chunks = await store.listChunks(recordingId);
  const queue = new ChunkQueue({ maxChunks: recording.maxChunks });
  for (const chunk of chunks) {
    try {
      queue.add({ index: chunk.index, size: chunk.size, sha256: chunk.sha256 });
    } catch (error) {
      throw new Error("This recording has a part the server won't accept: " + (error && error.message ? error.message : "unknown part"));
    }
  }

  const remote = await withRetry(() => api.getUpload(recording.uploadId), { sleep, maxAttempts });
  const received = (remote && remote.received) || [];
  const plan = planResume([...queue.entries.keys()], received);
  onProgress({ stage: "resume", total: chunks.length, received: plan.alreadyHave.length, toSend: plan.send.length });
  queue.reconcile(received);
  for (const index of plan.alreadyHave) await store.markAcked(recordingId, index);
  let sent = 0;
  for (const index of plan.send) {
    await withRetry(async () => {
      const bytes = await store.readChunk(recordingId, index);
      const sha256 = await sha256Hex(bytes);
      await api.putChunk(recording.uploadId, index, bytes, sha256);
      await store.markAcked(recordingId, index, sha256);
      queue.ack(index);
    }, { sleep, maxAttempts, onRetry: (retry) => onProgress({ stage: "retry", index, attempt: retry.attempt, delayMs: retry.delayMs }) });
    sent += 1;
    onProgress({ stage: "sent", index, sent, toSend: plan.send.length });
  }
  const stats = await store.chunkStats(recordingId);
  const result = { uploadId: recording.uploadId, total: stats.total, acked: stats.acked, pending: stats.pending, jobId: recording.jobId || null };

  if (recording.stopped && !recording.jobId && stats.total > 0 && stats.pending === 0 && queue.allAcked()) {
    const total = queue.coverage(received);
    if (total === null) {
      throw new Error("Part of this recording is missing on this computer, so Myna can't ask the server to transcribe it. Play or save what is here, then record the tab again.");
    }
    const completed = await withRetry(() => api.complete(recording.uploadId, total), { sleep, maxAttempts });
    const jobId = completed && completed.job_id;
    if (jobId) {
      await store.updateRecording(recordingId, { jobId });
      result.jobId = jobId;
    }
  }

  return result;
}