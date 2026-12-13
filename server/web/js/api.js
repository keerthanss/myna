/* fetch() wrapper: JSON, the CSRF header and readable errors. */

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const SAFE_METHODS = new Set(["GET", "HEAD"]);

function isRawBody(value) {
  return (
    typeof value === "string"
    || value instanceof Blob
    || value instanceof ArrayBuffer
    || ArrayBuffer.isView(value)
    || value instanceof FormData
    || value instanceof URLSearchParams
  );
}

export async function apiFetch(path, options = {}) {
  const method = options.method || "GET";
  const headers = Object.assign({}, options.headers);
  if (!SAFE_METHODS.has(method)) {
    headers["X-Myna-Request"] = "1";
  }
  let body = options.body;
  if (body !== undefined && body !== null && !isRawBody(body)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(path, {
    method,
    headers,
    body,
    credentials: "same-origin",
    signal: options.signal,
  });
  if (response.status === 401 && window.location.pathname !== "/login") {
    window.location.assign("/login");
    throw new ApiError("Not signed in.", 401);
  }
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const data = await response.json();
      if (data && typeof data.detail === "string") {
        message = data.detail;
      }
    } catch (error) {
      /* not JSON; keep the generic message */
    }
    throw new ApiError(message, response.status);
  }
  if (response.status === 204) {
    return null;
  }
  const type = response.headers.get("Content-Type") || "";
  if (type.includes("application/json")) {
    return response.json();
  }
  return response.text();
}