// The recording kept on this computer: chunks as they arrive, so a dropped
// connection loses nothing. IndexedDB only; no chrome.* calls.

const DB_NAME = "myna";
const DB_VERSION = 1;
const RECORDINGS = "recordings";
const CHUNK_META = "chunkmeta";
const CHUNKS = "chunks";

let connection = null;

function requestDone(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("Myna's local storage refused a request"));
  });
}

function transactionDone(transaction) {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onabort = () => reject(transaction.error || new Error("Myna's local storage aborted that change"));
    transaction.onerror = () => reject(transaction.error || new Error("Myna's local storage failed that change"));
  });
}

export function openDatabase() {
  if (connection) return connection;
  connection = new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(RECORDINGS)) db.createObjectStore(RECORDINGS, { keyPath: "id" });
      if (!db.objectStoreNames.contains(CHUNK_META)) db.createObjectStore(CHUNK_META, { keyPath: "key" });
      if (!db.objectStoreNames.contains(CHUNKS)) db.createObjectStore(CHUNKS, { keyPath: "key" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("Myna couldn't open its local storage"));
  });
  return connection;
}

function keyFor(recordingId, index) {
  return recordingId + "/" + String(index).padStart(8, "0");
}

function rangeFor(recordingId) {
  return IDBKeyRange.bound(recordingId + "/", recordingId + "/\uffff");
}
export async function putRecording(recording) {
  const db = await openDatabase();
  const transaction = db.transaction(RECORDINGS, "readwrite");
  transaction.objectStore(RECORDINGS).put(recording);
  await transactionDone(transaction);
  return recording;
}

export async function getRecording(id) {
  const db = await openDatabase();
  return requestDone(db.transaction(RECORDINGS).objectStore(RECORDINGS).get(id));
}

export async function updateRecording(id, patch) {
  const current = await getRecording(id);
  if (!current) return null;
  const next = { ...current, ...patch };
  await putRecording(next);
  return next;
}

export async function listRecordings() {
  const db = await openDatabase();
  const all = await requestDone(db.transaction(RECORDINGS).objectStore(RECORDINGS).getAll());
  return all.sort((a, b) => String(b.createdAt || "").localeCompare(String(a.createdAt || "")));
}

export async function deleteRecording(id) {
  const db = await openDatabase();
  const transaction = db.transaction([RECORDINGS, CHUNK_META, CHUNKS], "readwrite");
  transaction.objectStore(RECORDINGS).delete(id);
  transaction.objectStore(CHUNK_META).delete(rangeFor(id));
  transaction.objectStore(CHUNKS).delete(rangeFor(id));
  await transactionDone(transaction);
}
export async function addChunk(recordingId, index, blob, sha256 = null) {
  const db = await openDatabase();
  const key = keyFor(recordingId, index);
  const transaction = db.transaction([CHUNK_META, CHUNKS], "readwrite");
  transaction.objectStore(CHUNKS).put({ key, recordingId, index, blob });
  transaction.objectStore(CHUNK_META).put({ key, recordingId, index, size: blob.size, acked: false, sha256 });
  await transactionDone(transaction);
}

export async function listChunks(recordingId) {
  const db = await openDatabase();
  const records = await requestDone(db.transaction(CHUNK_META).objectStore(CHUNK_META).getAll(rangeFor(recordingId)));
  return records
    .sort((a, b) => a.index - b.index)
    .map((record) => ({ index: record.index, size: record.size || 0, acked: Boolean(record.acked), sha256: record.sha256 || null }));
}

export async function chunkStats(recordingId) {
  const chunks = await listChunks(recordingId);
  const acked = chunks.filter((chunk) => chunk.acked).length;
  return {
    total: chunks.length,
    acked,
    pending: chunks.length - acked,
    bytes: chunks.reduce((sum, chunk) => sum + (chunk.size || 0), 0),
  };
}
export async function readChunk(recordingId, index) {
  const db = await openDatabase();
  const record = await requestDone(db.transaction(CHUNKS).objectStore(CHUNKS).get(keyFor(recordingId, index)));
  if (!record || !record.blob) throw new Error("Part " + index + " of this recording is missing from this computer.");
  return record.blob.arrayBuffer();
}

export async function markAcked(recordingId, index, sha256 = null) {
  const db = await openDatabase();
  const key = keyFor(recordingId, index);
  const record = await requestDone(db.transaction(CHUNK_META).objectStore(CHUNK_META).get(key));
  if (!record) return false;
  record.acked = true;
  if (sha256) record.sha256 = sha256;
  const transaction = db.transaction(CHUNK_META, "readwrite");
  transaction.objectStore(CHUNK_META).put(record);
  await transactionDone(transaction);
  return true;
}

export async function assembleBlob(recordingId) {
  const db = await openDatabase();
  const records = await requestDone(db.transaction(CHUNKS).objectStore(CHUNKS).getAll(rangeFor(recordingId)));
  records.sort((a, b) => a.index - b.index);
  return new Blob(records.map((record) => record.blob).filter(Boolean), { type: "audio/webm" });
}
