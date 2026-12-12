// Retry timing for chunk uploads. Pure logic; defaultSleep is the only timer.

export const DEFAULT_BACKOFF = Object.freeze({ baseMs: 1000, capMs: 60000, factor: 2 });

export function backoffDelay(attempt, options = {}) {
  const { baseMs, capMs, factor } = { ...DEFAULT_BACKOFF, ...options };
  const step = Math.max(1, Math.floor(Number(attempt) || 1));
  const delay = baseMs * Math.pow(factor, step - 1);
  return Math.min(capMs, Math.round(delay));
}

export function backoffSchedule(count, options = {}) {
  const steps = Math.max(0, Math.floor(Number(count) || 0));
  return Array.from({ length: steps }, (_, index) => backoffDelay(index + 1, options));
}

// Worth repeating: the server was too busy, unreachable, or broke. Never worth
// repeating: the request itself was refused.
export function isRetryableStatus(status) {
  const code = Number(status) || 0;
  if (code <= 0) return true;
  if (code === 408 || code === 425 || code === 429) return true;
  return code >= 500;
}

export function shouldRetry(error, attempt, maxAttempts) {
  if (attempt >= maxAttempts) return false;
  if (error && typeof error.retryable === "boolean") return error.retryable;
  return isRetryableStatus(error && error.status);
}

export function defaultSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
export async function withRetry(task, options = {}) {
  const maxAttempts = Number(options.maxAttempts) > 0 ? Number(options.maxAttempts) : 5;
  const sleep = options.sleep || defaultSleep;
  const onRetry = options.onRetry || (() => {});
  const backoff = options.backoff || {};
  let attempt = 1;
  for (;;) {
    try {
      return await task(attempt);
    } catch (error) {
      if (!shouldRetry(error, attempt, maxAttempts)) throw error;
      const delayMs = backoffDelay(attempt, backoff);
      await onRetry({ attempt, delayMs, error });
      await sleep(delayMs);
      attempt += 1;
    }
  }
}
