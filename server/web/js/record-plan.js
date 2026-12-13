/* Pure planning helpers for the room recorder. */

export const CHUNK_SECONDS = 15;
export const CHUNK_MS = CHUNK_SECONDS * 1000;
export const MAX_RETRY_MS = 60000;

const MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4;codecs=mp4a.40.2",
  "audio/mp4",
  "audio/aac",
];

export function preferredMimeType(isSupported) {
  if (typeof isSupported !== "function") {
    return "";
  }
  for (const type of MIME_CANDIDATES) {
    try {
      if (isSupported(type)) {
        return type;
      }
    } catch (error) {
      /* some browsers throw for unknown types; keep looking */
    }
  }
  return "";
}

export function retryDelayMs(attempt, base = 1000, maximum = MAX_RETRY_MS) {
  const step = Math.max(0, Math.min(30, Math.floor(Number(attempt) || 0)));
  return Math.min(maximum, base * 2 ** step);
}

function pad(value) {
  return String(value).padStart(2, "0");
}

export function defaultTitle(date = new Date()) {
  const moment = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(moment.getTime())) {
    return "Lecture";
  }
  return `Lecture ${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}`;
}

export function uploadedThroughSeconds(indices, chunkMs = CHUNK_MS) {
  const have = new Set((indices || []).map(Number));
  let last = -1;
  while (have.has(last + 1)) {
    last += 1;
  }
  return last < 0 ? 0 : ((last + 1) * Number(chunkMs)) / 1000;
}

export function fileExtensionFor(mime) {
  const value = String(mime || "").toLowerCase();
  if (value.includes("webm")) {
    return "webm";
  }
  if (value.includes("mp4")) {
    return "m4a";
  }
  if (value.includes("aac")) {
    return "aac";
  }
  return "audio";
}

export function recordingFilename(title, mime) {
  const base = String(title || "lecture")
    .trim()
    .replace(/[^A-Za-z0-9._ -]+/g, "")
    .replace(/\s+/g, "-")
    .slice(0, 80) || "lecture";
  return `${base}.${fileExtensionFor(mime)}`;
}
export function splitBlob(blob, chunkSize) {
  const size = Number(blob.size) || 0;
  const limit = Number(chunkSize) || 0;
  if (limit <= 0 || size <= limit) {
    return [blob];
  }
  const pieces = [];
  for (let start = 0; start < size; start += limit) {
    pieces.push(blob.slice(start, Math.min(size, start + limit)));
  }
  return pieces;
}

export function resplitChunks(chunks, chunkSize, mime = "") {
  const ordered = (chunks || [])
    .slice()
    .sort((left, right) => Number(left.index) - Number(right.index));
  const whole = new Blob(
    ordered.map((chunk) => chunk.blob),
    { type: mime || "application/octet-stream" },
  );
  const totalBytes = whole.size || 1;
  const endSeconds = ordered.reduce(
    (latest, chunk) => Math.max(latest, Number(chunk.time) || 0),
    0,
  );
  let consumed = 0;
  return splitBlob(whole, chunkSize).map((blob, index) => {
    consumed += blob.size;
    return {
      index,
      time: endSeconds > 0 ? (endSeconds * consumed) / totalBytes : 0,
      blob,
      sent: false,
    };
  });
}

export function completionCount(localIndices, received) {
  const have = new Set();
  for (const indices of [localIndices, received]) {
    for (const value of indices || []) {
      const index = Number(value);
      if (Number.isInteger(index) && index >= 0) {
        have.add(index);
      }
    }
  }
  let count = 0;
  while (have.has(count)) {
    count += 1;
  }
  return count;
}
