/* Durable, local-only storage for room recordings in IndexedDB. */

const DB_NAME = "myna-recordings";
const STORE_NAME = "recordings";
const DB_VERSION = 1;

export function recordingsSupported(factory = globalThis.indexedDB) {
  return Boolean(factory && typeof factory.open === "function");
}

export function newRecordingId() {
  if (globalThis.crypto && typeof globalThis.crypto.randomUUID === "function") {
    return globalThis.crypto.randomUUID();
  }
  return `rec-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function openDatabase(factory = globalThis.indexedDB) {
  return new Promise((resolve, reject) => {
    if (!recordingsSupported(factory)) {
      reject(new Error("This browser cannot keep a local copy."));
      return;
    }
    const request = factory.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE_NAME)) {
        database.createObjectStore(STORE_NAME, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("storage failed"));
  });
}

function requestResult(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("storage failed"));
  });
}
async function withStore(mode, action, factory = globalThis.indexedDB) {
  const database = await openDatabase(factory);
  try {
    const transaction = database.transaction(STORE_NAME, mode);
    const store = transaction.objectStore(STORE_NAME);
    const result = await action(store);
    await new Promise((resolve, reject) => {
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error);
    });
    return result;
  } finally {
    database.close();
  }
}

export async function saveRecording(record, factory = globalThis.indexedDB) {
  if (!record || !record.id) {
    throw new Error("a recording needs an id");
  }
  const value = { ...record, updated_at: new Date().toISOString() };
  await withStore("readwrite", (store) => requestResult(store.put(value)), factory);
  return value;
}

export async function loadRecording(id, factory = globalThis.indexedDB) {
  return withStore("readonly", (store) => requestResult(store.get(id)), factory);
}

export async function listRecordings(factory = globalThis.indexedDB) {
  const values = await withStore(
    "readonly",
    (store) => requestResult(store.getAll()),
    factory,
  );
  return (values || []).sort((left, right) =>
    String(right.updated_at || "").localeCompare(String(left.updated_at || "")),
  );
}
export async function removeRecording(id, factory = globalThis.indexedDB) {
  await withStore("readwrite", (store) => requestResult(store.delete(id)), factory);
}

export async function findUnfinished(factory = globalThis.indexedDB) {
  const values = await listRecordings(factory);
  return values.find((record) => record.state !== "complete") || null;
}

export async function findForJob(jobId, factory = globalThis.indexedDB) {
  if (!jobId) {
    return null;
  }
  const values = await listRecordings(factory);
  return (
    values.find(
      (record) => record.job_id === jobId && Array.isArray(record.chunks)
        && record.chunks.length > 0,
    ) || null
  );
}

export function recordingBlob(record) {
  const chunks = (record.chunks || [])
    .slice()
    .sort((left, right) => Number(left.index) - Number(right.index));
  return new Blob(
    chunks.map((chunk) => chunk.blob),
    { type: record.mime || "application/octet-stream" },
  );
}

export function recordingBytes(record) {
  return (record.chunks || []).reduce(
    (total, chunk) => total + Number(chunk.blob ? chunk.blob.size : 0),
    0,
  );
}