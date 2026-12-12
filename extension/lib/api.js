// The hosted Myna API as this extension uses it. fetch is injected, so the
// suite runs with no server and no network.

export class ApiError extends Error {
  constructor(message, options = {}) {
    super(message);
    this.name = "ApiError";
    this.status = Number(options.status) || 0;
    this.code = options.code || "error";
    this.retryable = Boolean(options.retryable);
    this.detail = options.detail || "";
  }
}

function shortDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail.length > 300 ? detail.slice(0, 297) + "..." : detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => (item && item.msg) || "").filter(Boolean).join(" ").slice(0, 300);
  }
  if (typeof detail === "object" && typeof detail.message === "string") return detail.message.slice(0, 300);
  return "";
}

export function plainWordsFor(status, detail = "") {
  const extra = shortDetail(detail);
  switch (Number(status)) {
    case 400:
      return extra || "Myna's server didn't accept that request.";
    case 401:
      return "Myna rejected the token. Create a new personal token on the web app's settings page, then paste it into Options.";
    case 403:
      return "Myna's server refused that request. Check the token on the web app's settings page.";
    case 404:
      return "That recording isn't on the server any more. Your copy on this computer is still here.";
    case 409:
      return "The server already holds different audio for that part of the recording, so Myna stopped rather than mix two recordings. Your copy is still on this computer.";
    case 413:
      return "This recording is bigger than the server accepts. Your copy is still on this computer.";
    case 422:
      return (extra ? extra + " " : "") + "Myna's server couldn't read the recording. Your copy is still on this computer.";
    case 429:
      return extra
        ? extra + " Myna will keep trying."
        : "The server is busy or you have reached its upload limit. Myna will keep trying.";
    default:
      if (Number(status) >= 500) return "Myna's server had a problem on its side. Myna will keep trying.";
      return extra || "Myna's server answered with HTTP " + status + ".";
  }
}
export const DEFAULT_TIMEOUT_MS = 30000;
export const UPLOAD_TIMEOUT_MS = 60000;
const TIMEOUT_MESSAGE = "Myna's server took too long to answer. Check the connection in Options; Myna will keep trying.";

export class MynaApi {
  constructor(options = {}) {
    this.baseUrl = String(options.baseUrl || "").replace(/\/+$/, "");
    this.token = String(options.token || "");
    this.timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : DEFAULT_TIMEOUT_MS;
    this.fetch = options.fetchImpl || ((url, init) => globalThis.fetch(url, init));
  }
  async request(path, options = {}) {
    const init = { method: options.method || "GET", headers: { Accept: "application/json", ...(options.headers || {}) } };
    init.redirect = "error";
    if (this.token) init.headers.Authorization = "Bearer " + this.token;
    if (options.json !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.json);
    } else if (options.body !== undefined) {
      init.body = options.body;
    }

    const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : this.timeoutMs;
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    if (controller) init.signal = controller.signal;
    let timer = null;
    let timedOut = false;
    const timeoutError = () => new ApiError(TIMEOUT_MESSAGE, { status: 0, code: "timeout", retryable: true });
    const timeout = new Promise((resolve, reject) => {
      timer = setTimeout(() => {
        timedOut = true;
        if (controller) {
          try {
            controller.abort();
          } catch {
            // already aborted
          }
        }
        reject(timeoutError());
      }, timeoutMs);
    });
    const networkError = () => new ApiError("Can't reach the Myna server at " + (this.baseUrl || "the address in Options") + ". Check that the server is running and that Options has the right address.", { status: 0, code: "network", retryable: true });
    const asFailure = (error) => {
      if (timedOut || (error instanceof ApiError && error.code === "timeout")) return timeoutError();
      if (error instanceof ApiError) return error;
      return networkError();
    };

    let response;
    try {
      response = await Promise.race([this.fetch(this.baseUrl + path, init), timeout]);
    } catch (error) {
      if (timer) clearTimeout(timer);
      throw asFailure(error);
    }
    let text;
    try {
      // The body is read under the same timeout: headers that arrive quickly
      // followed by a stalled body must become a retryable error too.
      text = await Promise.race([response.text(), timeout]);
    } catch (error) {
      throw asFailure(error);
    } finally {
      if (timer) clearTimeout(timer);
    }
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }

    if (!response.ok) {
      const status = response.status;
      const detail = data && (data.detail || data.message);
      const code = status === 401 ? "unauthorized" : status === 404 ? "missing" : status === 409 ? "conflict" : status === 413 ? "too-large" : status === 429 ? "rate-limited" : "http";
      throw new ApiError(plainWordsFor(status, detail), {
        status,
        code,
        detail: shortDetail(detail),
        retryable: status === 408 || status === 425 || status === 429 || status >= 500,
      });
    }
    return data;
  }  me() {
    return this.request("/api/me");
  }

  createUpload({ title, model, language, expectedSpeakers = 0 } = {}) {
    return this.request("/api/uploads", {
      method: "POST",
      json: { source: "tab", title, model, language, expected_speakers: expectedSpeakers },
    });
  }

  getUpload(uploadId) {
    return this.request("/api/uploads/" + encodeURIComponent(uploadId));
  }

  putChunk(uploadId, index, bytes, sha256) {
    return this.request("/api/uploads/" + encodeURIComponent(uploadId) + "/chunks/" + Number(index), {
      method: "PUT",
      body: bytes,
      timeoutMs: UPLOAD_TIMEOUT_MS,
      headers: { "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha256 },
    });
  }

  complete(uploadId, chunks) {
    return this.request("/api/uploads/" + encodeURIComponent(uploadId) + "/complete", {
      method: "POST",
      json: { chunks: Number(chunks) },
    });
  }

  getJob(jobId) {
    return this.request("/api/jobs/" + encodeURIComponent(jobId));
  }

  jobPageUrl(jobId) {
    return this.baseUrl + "/jobs/" + encodeURIComponent(jobId);
  }
}