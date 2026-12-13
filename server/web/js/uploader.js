/* Resumable chunked upload against the existing upload API. */

import { apiFetch, ApiError } from "./api.js";
import {
  chunkBounds,
  chunkCount,
  missingIndices,
  receivedBytes,
  toHex,
  uploadChunkSize,
} from "./plan.js";

const CHUNK_ATTEMPTS = 3;
const RESUME_ROUNDS = 3;

function sleep(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

async function putChunk(uploadId, index, file, chunkSize) {
  const bounds = chunkBounds(index, file.size, chunkSize);
  const blob = file.slice(bounds.start, bounds.end);
  const bytes = new Uint8Array(await blob.arrayBuffer());
  const digest = toHex(await crypto.subtle.digest("SHA-256", bytes));
  let lastError = null;
  for (let attempt = 0; attempt < CHUNK_ATTEMPTS; attempt += 1) {
    try {
      await apiFetch(`/api/uploads/${uploadId}/chunks/${index}`, {
        method: "PUT",
        body: bytes,
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Chunk-SHA256": digest,
        },
      });
      return;
    } catch (error) {
      lastError = error;
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
        throw error;
      }
      await sleep(500 * 2 ** attempt);
    }
  }
  throw lastError;
}
export async function uploadFile(file, options, onProgress) {
  if (
    typeof crypto === "undefined"
    || !crypto.subtle
    || typeof crypto.subtle.digest !== "function"
  ) {
    throw new Error(
      "Uploading needs a secure connection (https or localhost).",
    );
  }
  const started = await apiFetch("/api/uploads", {
    method: "POST",
    body: {
      source: options.source || "file",
      title: options.title || "",
      model: options.model,
      language: options.language || "auto",
      expected_speakers: Number(options.expected_speakers) || 0,
    },
  });
  const chunkSize = uploadChunkSize(started.max_chunk_bytes);
  const total = chunkCount(file.size, chunkSize);
  if (total === 0) {
    throw new Error("This file is empty.");
  }
  let received = new Set();
  const report = () => {
    onProgress({
      uploadedBytes: receivedBytes(received, file.size, chunkSize),
      totalBytes: file.size,
    });
  };
  report();
  let rounds = 0;
  while (received.size < total) {
    const pending = missingIndices([...received], total);
    let failure = null;
    for (const index of pending) {
      try {
        await putChunk(started.id, index, file, chunkSize);
        received.add(index);
        report();
      } catch (error) {
        failure = error;
        break;
      }
    }
    if (failure === null) {
      continue;
    }
    if (
      failure instanceof ApiError
      && failure.status >= 400
      && failure.status < 500
    ) {
      throw failure;
    }
    if (rounds >= RESUME_ROUNDS) {
      throw failure;
    }
    rounds += 1;
    await sleep(1000 * rounds);
    const info = await apiFetch(`/api/uploads/${started.id}`);
    received = new Set(info.received || []);
    report();
  }
  const completed = await apiFetch(`/api/uploads/${started.id}/complete`, {
    method: "POST",
    body: { chunks: total },
  });
  return completed.job_id;
}