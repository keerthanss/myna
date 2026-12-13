// Which parts of a recording still have to go to the server. Pure: no chrome.*,
// no IndexedDB, no network, so the resume rules are tested directly.

export function compareIndex(a, b) {
  return a - b;
}

export function normalizeIndices(values) {
  const seen = new Set();
  for (const value of values || []) {
    const index = Number(value);
    if (Number.isInteger(index) && index >= 0) seen.add(index);
  }
  return [...seen].sort(compareIndex);
}

// The server is the authority: anything it already holds is not sent again.
export function planResume(localIndices, serverReceived) {
  const local = normalizeIndices(localIndices);
  const have = new Set(normalizeIndices(serverReceived));
  return {
    send: local.filter((index) => !have.has(index)),
    alreadyHave: local.filter((index) => have.has(index)),
    serverOnly: [...have].filter((index) => !local.includes(index)).sort(compareIndex),
  };
}

export class ChunkQueue {
  constructor(options = {}) {
    const limit = Number(options.maxChunks);
    this.maxChunks = limit > 0 ? limit : 2000;
    this.entries = new Map();
    this.acked = new Set();
  }

  add(entry) {
    const index = Number(entry && entry.index);
    if (!Number.isInteger(index) || index < 0) {
      throw new Error("a chunk index must be a whole number of zero or more");
    }
    if (index >= this.maxChunks) {
      throw new Error("chunk " + index + " is past the server limit of " + this.maxChunks);
    }
    if (this.acked.has(index)) return this;
    const previous = this.entries.get(index);
    const sha256 = entry.sha256 || (previous && previous.sha256) || null;
    if (previous && previous.sha256 && sha256 && previous.sha256 !== sha256) {
      throw new Error("chunk " + index + " changed after it was recorded");
    }
    this.entries.set(index, { index, size: Number(entry.size) || 0, sha256 });
    return this;
  }
  ack(index) {
    this.acked.add(Number(index));
    return this;
  }

  reconcile(serverReceived) {
    for (const index of normalizeIndices(serverReceived)) this.ack(index);
    return this;
  }

  isAcked(index) {
    return this.acked.has(Number(index));
  }

  get pending() {
    return [...this.entries.keys()].filter((index) => !this.acked.has(index)).sort(compareIndex);
  }

  get counts() {
    const total = this.entries.size;
    const acked = total - this.pending.length;
    return { total, acked, pending: total - acked };
  }

  allAcked() {
    return this.entries.size > 0 && this.pending.length === 0;
  }

  // Total the server needs declared so the file is contiguous from zero.
  // Returns null when the local copy and the server's list leave a gap.
  coverage(serverReceived = []) {
    const indices = new Set([...this.entries.keys(), ...normalizeIndices(serverReceived)]);
    if (indices.size === 0) return 0;
    let total = 0;
    while (indices.has(total)) total += 1;
    return total === indices.size ? total : null;
  }

  isComplete(declaredChunks) {
    const count = Number(declaredChunks);
    if (!Number.isInteger(count) || count <= 0) return false;
    for (let index = 0; index < count; index += 1) {
      if (!this.acked.has(index)) return false;
    }
    return true;
  }
}
