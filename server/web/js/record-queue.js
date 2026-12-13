/* Upload queue and IndexedDB recovery decisions for a live recording. */

import {
  CHUNK_MS,
  retryDelayMs,
  uploadedThroughSeconds,
} from "./record-plan.js";

export class UploadQueue {
  constructor(chunkMs = CHUNK_MS) {
    this.chunkMs = chunkMs;
    this.indices = [];
    this.sent = new Set();
    this.failures = new Map();
    this.ends = new Map();
  }

  add(index, seconds) {
    const value = Number(index);
    if (!Number.isInteger(value) || value < 0) {
      throw new RangeError("index must be a non-negative integer");
    }
    const end = Number(seconds);
    if (Number.isFinite(end) && end >= 0) {
      this.ends.set(value, end);
    }
    if (!this.indices.includes(value)) {
      this.indices.push(value);
      this.indices.sort((left, right) => left - right);
    }
  }

  markSent(index) {
    this.sent.add(Number(index));
    this.failures.delete(Number(index));
  }

  markFailed(index) {
    const value = Number(index);
    this.failures.set(value, (this.failures.get(value) || 0) + 1);
  }

  retryDelay(index) {
    return retryDelayMs(this.failures.get(Number(index)) || 0);
  }

  get size() {
    return this.indices.length;
  }

  get sentCount() {
    return this.sent.size;
  }

  pending() {
    return this.indices.filter((index) => !this.sent.has(index));
  }

  next() {
    const pending = this.pending();
    return pending.length > 0 ? pending[0] : null;
  }

  uploadedSeconds() {
    let last = -1;
    while (this.sent.has(last + 1)) {
      last += 1;
    }
    if (last < 0) {
      return 0;
    }
    const end = this.ends.get(last);
    if (Number.isFinite(end)) {
      return end;
    }
    return uploadedThroughSeconds([...this.sent], this.chunkMs);
  }

  complete() {
    return this.indices.every((index) => this.sent.has(index));
  }
}

export function recoveryIndices(localIndices, received) {
  const already = new Set((received || []).map(Number));
  return (localIndices || [])
    .map(Number)
    .filter((index) => Number.isInteger(index) && index >= 0)
    .filter((index) => !already.has(index));
}
