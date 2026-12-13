import test from "node:test";
import assert from "node:assert/strict";

import {
  findForJob,
  findUnfinished,
  listRecordings,
  loadRecording,
  recordingBlob,
  recordingBytes,
  recordingsSupported,
  removeRecording,
  saveRecording,
} from "../../server/web/js/record-store.js";

class FakeRequest {
  constructor() {
    this.result = undefined;
    this.error = null;
    this.onsuccess = null;
    this.onerror = null;
    this.onupgradeneeded = null;
  }
}
function fakeIndexedDB() {
  const stores = new Map();

  function request(run) {
    const result = new FakeRequest();
    queueMicrotask(() => {
      try {
        result.result = run();
        if (result.onsuccess) {
          result.onsuccess({ target: result });
        }
      } catch (error) {
        result.error = error;
        if (result.onerror) {
          result.onerror({ target: result });
        }
      }
    });
    return result;
  }

  const database = {
    objectStoreNames: {
      contains: (name) => stores.has(name),
    },
    createObjectStore(name) {
      stores.set(name, new Map());
      return {};
    },
    transaction(name) {
      if (!stores.has(name)) {
        throw new Error(`no store named ${name}`);
      }
      const transaction = {
        oncomplete: null,
        onerror: null,
        onabort: null,
        objectStore: () => ({
          put(value) {
            return request(() => {
              stores.get(name).set(value.id, { ...value });
              return value.id;
            });
          },          get(id) {
            return request(() => stores.get(name).get(id));
          },
          getAll() {
            return request(() => Array.from(stores.get(name).values()));
          },
          delete(id) {
            return request(() => stores.get(name).delete(id));
          },
        }),
      };
      setTimeout(() => {
        if (transaction.oncomplete) {
          transaction.oncomplete();
        }
      }, 0);
      return transaction;
    },
    close() {},
  };

  return {
    open() {
      const result = new FakeRequest();
      queueMicrotask(() => {
        result.result = database;
        if (!stores.has("recordings") && result.onupgradeneeded) {
          result.onupgradeneeded({ target: result });
        }
        if (!stores.has("recordings")) {
          stores.set("recordings", new Map());
        }
        if (result.onsuccess) {
          result.onsuccess({ target: result });
        }
      });
      return result;
    },
  };
}
test("saveRecording and loadRecording round-trip through IndexedDB", async () => {
  const factory = fakeIndexedDB();
  const record = {
    id: "rec-1",
    title: "Lecture",
    state: "recording",
    mime: "audio/webm",
    chunks: [
      { index: 0, time: 2, blob: new Blob([new Uint8Array([1, 2, 3])]) },
    ],
  };
  const saved = await saveRecording(record, factory);
  assert.equal(saved.id, "rec-1");
  assert.match(saved.updated_at, /^\d{4}-\d{2}-\d{2}T/);

  const loaded = await loadRecording("rec-1", factory);
  assert.equal(loaded.title, "Lecture");
  assert.equal(loaded.chunks.length, 1);
  assert.equal(loaded.chunks[0].blob.size, 3);
});

test("listRecordings, findUnfinished, findForJob and removeRecording", async () => {
  const factory = fakeIndexedDB();
  await saveRecording(
    {
      id: "done",
      state: "complete",
      job_id: "job-1",
      chunks: [{ index: 0, blob: new Blob(["a"]) }],
    },
    factory,
  );
  await new Promise((resolve) => setTimeout(resolve, 3));
  await saveRecording(
    {
      id: "open",
      state: "uploading",
      chunks: [{ index: 0, blob: new Blob(["b"]) }],
    },
    factory,
  );

  const records = await listRecordings(factory);
  assert.deepEqual(records.map((record) => record.id), ["open", "done"]);
  assert.equal((await findUnfinished(factory)).id, "open");
  assert.equal((await findForJob("job-1", factory)).id, "done");
  assert.equal(await findForJob("missing", factory), null);

  await removeRecording("open", factory);
  assert.equal(await loadRecording("open", factory), undefined);
  assert.equal(await findUnfinished(factory), null);
});
test("recordingBlob and recordingBytes use chunks in index order", () => {
  const record = {
    mime: "audio/webm",
    chunks: [
      { index: 1, blob: new Blob([new Uint8Array(2)]) },
      { index: 0, blob: new Blob([new Uint8Array(3)]) },
    ],
  };
  const blob = recordingBlob(record);
  assert.equal(blob.size, 5);
  assert.equal(blob.type, "audio/webm");
  assert.equal(recordingBytes(record), 5);
  assert.equal(recordingBytes({}), 0);
});

test("recordingsSupported and saveRecording guard the factory and the id", async () => {
  assert.equal(recordingsSupported(fakeIndexedDB()), true);
  assert.equal(recordingsSupported(undefined), false);
  await assert.rejects(
    () => saveRecording({ title: "no id" }, fakeIndexedDB()),
    /needs an id/,
  );
});