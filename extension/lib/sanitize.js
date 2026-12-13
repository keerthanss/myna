// Titles and filenames that are safe for the server, the browser and Windows.
// Pure: no chrome.*.

const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/g;
const HOSTILE_CHARS = /[\\/:*?"<>|]/g;
const EDGE_DOTS = /^[.\s]+|[.\s]+$/g;
const WINDOWS_RESERVED = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i;

export function sanitizeTitle(raw, options = {}) {
  const fallback = options.fallback || "Tab recording";
  const maxLength = Number(options.maxLength) > 0 ? Number(options.maxLength) : 120;
  let title = String(raw == null ? "" : raw)
    .replace(CONTROL_CHARS, " ")
    .replace(HOSTILE_CHARS, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(EDGE_DOTS, "");
  if (!title) title = fallback;
  if (title.length > maxLength) {
    title = title.slice(0, maxLength).replace(EDGE_DOTS, "");
    if (!title) title = fallback.slice(0, maxLength);
  }
  return title;
}

export function sanitizeFilename(raw, options = {}) {
  const extension = options.extension === undefined ? "webm" : options.extension;
  const fallback = options.fallback || "myna-recording";
  let base = sanitizeTitle(raw, { fallback, maxLength: Number(options.maxLength) > 0 ? Number(options.maxLength) : 80 });
  if (WINDOWS_RESERVED.test(base)) base = "recording-" + base;
  return extension ? base + "." + extension : base;
}

export function timestampSlug(date = new Date()) {
  const pad = (value) => String(value).padStart(2, "0");
  return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate()) + "-" + pad(date.getHours()) + pad(date.getMinutes());
}

export function recordingFilename(title, date = new Date()) {
  return sanitizeFilename(sanitizeTitle(title) + " " + timestampSlug(date), { extension: "webm", fallback: "myna-recording" });
}
