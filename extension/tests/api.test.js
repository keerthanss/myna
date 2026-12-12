import test from "node:test";
import assert from "node:assert/strict";
import { ApiError, MynaApi, plainWordsFor } from "../lib/api.js";

const TOKEN = "myna_" + "a".repeat(43);

function respond(body, status = 200) {
  const text = body === undefined ? "" : JSON.stringify(body);
  return new Response(text, { status, headers: { "Content-Type": "application/json" } });
}

function recorder(handler) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    return handler(url, init, calls.length);
  };
  fetchImpl.calls = calls;
  return fetchImpl;
}

test("the token travels as a Bearer header and the body as JSON", async () => {
  const fetchImpl = recorder(() => respond({ id: "u1", max_chunk_bytes: 16777216, max_chunks: 2000 }));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000/", token: TOKEN, fetchImpl });
  const session = await api.createUpload({ title: "Lecture", model: "large-v3-turbo", language: "auto", expectedSpeakers: 0 });
  assert.equal(session.id, "u1");
  const call = fetchImpl.calls[0];
  assert.equal(call.url, "http://127.0.0.1:8000/api/uploads");
  assert.equal(call.init.method, "POST");
  assert.equal(call.init.headers.Authorization, "Bearer " + TOKEN);
  assert.equal(call.init.headers["X-Myna-Request"], undefined);
  assert.deepEqual(JSON.parse(call.init.body), {
    source: "tab",
    title: "Lecture",
    model: "large-v3-turbo",
    language: "auto",
    expected_speakers: 0,
  });
});

test("a chunk is sent raw with its SHA-256", async () => {
  const fetchImpl = recorder(() => new Response("", { status: 200 }));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl });
  const bytes = new TextEncoder().encode("audio").buffer;
  await api.putChunk("u1", 3, bytes, "abc123");
  const call = fetchImpl.calls[0];
  assert.equal(call.url, "http://127.0.0.1:8000/api/uploads/u1/chunks/3");
  assert.equal(call.init.method, "PUT");
  assert.equal(call.init.headers["Content-Type"], "application/octet-stream");
  assert.equal(call.init.headers["X-Chunk-SHA256"], "abc123");
  assert.equal(call.init.body, bytes);
});
test("upload ids and job ids are escaped in paths", async () => {
  const fetchImpl = recorder(() => respond({ id: "x" }));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl });
  await api.getUpload("../admin");
  await api.getJob("a b");
  assert.equal(fetchImpl.calls[0].url, "http://127.0.0.1:8000/api/uploads/..%2Fadmin");
  assert.equal(fetchImpl.calls[1].url, "http://127.0.0.1:8000/api/jobs/a%20b");
  assert.equal(api.jobPageUrl("a b"), "http://127.0.0.1:8000/jobs/a%20b");
});

test("a rejected token is explained in plain words and never retried", async () => {
  const fetchImpl = recorder(() => respond({ detail: "Not authenticated" }, 401));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl });
  await assert.rejects(() => api.me(), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 401);
    assert.equal(error.code, "unauthorized");
    assert.equal(error.retryable, false);
    assert.match(error.message, /rejected the token/);
    return true;
  });
});

test("busy and broken servers are retryable; a size limit is not", async () => {
  const busy = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl: async () => respond({}, 429) });
  await assert.rejects(() => busy.me(), (error) => error.retryable === true && /busy/.test(error.message));
  const capped = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl: async () => respond({ detail: "Too many open uploads." }, 429) });
  await assert.rejects(() => capped.me(), /Too many open uploads/);
  const broken = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl: async () => respond({}, 503) });
  await assert.rejects(() => broken.me(), (error) => error.retryable === true);
  const big = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl: async () => respond({}, 413) });
  await assert.rejects(() => big.me(), (error) => error.retryable === false && /bigger/.test(error.message));
});
test("an unreachable server says so in plain words", async () => {
  const api = new MynaApi({
    baseUrl: "http://127.0.0.1:8000",
    token: TOKEN,
    fetchImpl: async () => { throw new TypeError("Failed to fetch"); },
  });
  await assert.rejects(() => api.me(), (error) => {
    assert.equal(error.code, "network");
    assert.equal(error.retryable, true);
    assert.match(error.message, /Can't reach the Myna server/);
    return true;
  });
});

test("the server's own explanation is passed through", async () => {
  const fetchImpl = recorder(() => respond({ detail: "the audio could not be decoded" }, 422));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl });
  await assert.rejects(() => api.complete("u1", 3), /could not be decoded/);
});

test("plainWordsFor explains every status without echoing markup", () => {
  assert.match(plainWordsFor(500), /problem on its side/);
  assert.ok(plainWordsFor(404).length > 10);
  assert.ok(plainWordsFor(400, "x".repeat(1000)).length <= 303);
});

test("a hung fetch is abandoned at the timeout and is retryable", async () => {
  const api = new MynaApi({
    baseUrl: "http://127.0.0.1:8000",
    token: TOKEN,
    timeoutMs: 20,
    fetchImpl: () => new Promise(() => {}),
  });
  const started = Date.now();
  await assert.rejects(() => api.me(), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 0);
    assert.equal(error.code, "timeout");
    assert.equal(error.retryable, true);
    assert.match(error.message, /took too long/);
    return true;
  });
  assert.ok(Date.now() - started < 500);
});

test("every request is sent without following redirects", async () => {
  const fetchImpl = recorder(() => respond({ id: "u1" }));
  const api = new MynaApi({ baseUrl: "http://127.0.0.1:8000", token: TOKEN, fetchImpl });
  await api.getUpload("u1");
  assert.equal(fetchImpl.calls[0].init.redirect, "error");
});
test("a stalled response body is bounded by the same timeout", async () => {
  const api = new MynaApi({
    baseUrl: "http://127.0.0.1:8000",
    token: TOKEN,
    timeoutMs: 20,
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      async text() { return new Promise(() => {}); },
    }),
  });
  const started = Date.now();
  await assert.rejects(() => api.me(), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.code, "timeout");
    assert.equal(error.retryable, true);
    return true;
  });
  assert.ok(Date.now() - started < 500, "the body read must not hang the request");
});
