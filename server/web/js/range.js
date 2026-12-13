/* HTTP Range parsing for the local-copy service worker. Pure. */

export function parseRange(header, size) {
  const total = Number(size);
  if (!Number.isFinite(total) || total < 0) {
    return null;
  }
  if (typeof header !== "string" || header.trim() === "") {
    return null;
  }
  const match = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!match) {
    return null;
  }
  const rawStart = match[1];
  const rawEnd = match[2];
  if (rawStart === "" && rawEnd === "") {
    return null;
  }
  let start;
  let end;
  if (rawStart === "") {
    const suffix = Number(rawEnd);
    if (!Number.isFinite(suffix) || suffix <= 0) {
      return "unsatisfiable";
    }
    start = Math.max(0, total - suffix);
    end = total - 1;
  } else {
    start = Number(rawStart);
    end = rawEnd === "" ? total - 1 : Number(rawEnd);
  }
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    return null;
  }
  if (start > end || start >= total) {
    return "unsatisfiable";
  }
  return { start, end: Math.min(end, total - 1) };
}