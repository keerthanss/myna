/* Chunk planning for resumable uploads. Pure functions only. */

export function chunkCount(size, chunkSize) {
  if (!Number.isFinite(size) || size < 0) {
    throw new RangeError("size must be a non-negative number");
  }
  if (!Number.isFinite(chunkSize) || chunkSize <= 0) {
    throw new RangeError("chunkSize must be a positive number");
  }
  return Math.ceil(size / chunkSize);
}

export function chunkBounds(index, size, chunkSize) {
  if (!Number.isInteger(index) || index < 0) {
    throw new RangeError("index must be a non-negative integer");
  }
  const start = index * chunkSize;
  return { start, end: Math.min(size, start + chunkSize) };
}

export function missingIndices(received, count) {
  const have = new Set(received);
  const missing = [];
  for (let index = 0; index < count; index += 1) {
    if (!have.has(index)) {
      missing.push(index);
    }
  }
  return missing;
}

export function receivedBytes(received, size, chunkSize) {
  let total = 0;
  for (const index of received) {
    const bounds = chunkBounds(index, size, chunkSize);
    total += Math.max(0, bounds.end - bounds.start);
  }
  return total;
}

export function uploadChunkSize(maxChunkBytes) {
  const limit = Number(maxChunkBytes);
  if (!Number.isFinite(limit) || limit <= 0) {
    return 4 * 1024 * 1024;
  }
  return Math.max(1, Math.min(limit, 4 * 1024 * 1024));
}

export function toHex(bytes) {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let out = "";
  for (const byte of view) {
    out += byte.toString(16).padStart(2, "0");
  }
  return out;
}