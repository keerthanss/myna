import test from "node:test";
import assert from "node:assert/strict";
import { backoffDelay, backoffSchedule, isRetryableStatus, shouldRetry, withRetry } from "../lib/backoff.js";

test("the schedule doubles from 1 s and stops at the 60 s cap", () => {
  assert.deepEqual(backoffSchedule(9), [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000, 60000]);
});

test("attempts below one behave like the first attempt", () => {
  assert.equal(backoffDelay(0), 1000);
  assert.equal(backoffDelay(-5), 1000);
  assert.equal(backoffDelay("2"), 2000);
});

test("only overload, timeouts and server faults are worth repeating", () => {
  assert.equal(isRetryableStatus(0), true);
  assert.equal(isRetryableStatus(408), true);
  assert.equal(isRetryableStatus(429), true);
  assert.equal(isRetryableStatus(500), true);
  assert.equal(isRetryableStatus(503), true);
  assert.equal(isRetryableStatus(400), false);
  assert.equal(isRetryableStatus(401), false);
  assert.equal(isRetryableStatus(409), false);
  assert.equal(isRetryableStatus(413), false);
  assert.equal(isRetryableStatus(422), false);
});

test("shouldRetry respects an explicit flag and the attempt limit", () => {
  assert.equal(shouldRetry({ status: 500 }, 1, 5), true);
  assert.equal(shouldRetry({ status: 500 }, 5, 5), false);
  assert.equal(shouldRetry({ status: 401, retryable: false }, 1, 5), false);
  assert.equal(shouldRetry({ status: 0 }, 4, 5), true);
});

test("withRetry retries twice, then succeeds, using the real delays", async () => {
  const delays = [];
  let calls = 0;
  const result = await withRetry(async () => {
    calls += 1;
    if (calls < 3) throw Object.assign(new Error("busy"), { status: 503 });
    return "done";
  }, { maxAttempts: 5, sleep: async (ms) => { delays.push(ms); } });
  assert.equal(result, "done");
  assert.equal(calls, 3);
  assert.deepEqual(delays, [1000, 2000]);
});

test("withRetry gives up at maxAttempts", async () => {
  let calls = 0;
  await assert.rejects(
    () => withRetry(async () => { calls += 1; throw Object.assign(new Error("busy"), { status: 500 }); },
      { maxAttempts: 3, sleep: async () => {} }),
    /busy/,
  );
  assert.equal(calls, 3);
});

test("withRetry never repeats a refused request", async () => {
  let calls = 0;
  await assert.rejects(
    () => withRetry(async () => { calls += 1; throw Object.assign(new Error("no"), { status: 401, retryable: false }); },
      { sleep: async () => {} }),
    /no/,
  );
  assert.equal(calls, 1);
});
