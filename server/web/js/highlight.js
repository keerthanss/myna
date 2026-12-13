/* Match finding and snippet building. All text stays text; callers add nodes. */

export function matchTerms(query) {
  return String(query || "")
    .toLowerCase()
    .split(/\s+/)
    .map((term) => term.trim())
    .filter(Boolean);
}

export function findMatchRanges(text, query) {
  const source = String(text || "");
  const terms = matchTerms(query);
  if (!source || terms.length === 0) {
    return [];
  }
  const haystack = source.toLowerCase();
  const found = [];
  for (const term of terms) {
    let from = 0;
    for (;;) {
      const at = haystack.indexOf(term, from);
      if (at === -1) {
        break;
      }
      found.push({ start: at, end: at + term.length });
      from = at + term.length;
    }
  }
  found.sort((a, b) => a.start - b.start || a.end - b.end);
  const merged = [];
  for (const range of found) {
    const last = merged[merged.length - 1];
    if (last && range.start <= last.end) {
      last.end = Math.max(last.end, range.end);
    } else {
      merged.push({ start: range.start, end: range.end });
    }
  }
  return merged;
}

export function snippetText(text, query, maxLength = 180) {
  const source = String(text || "").trim();
  if (source.length <= maxLength) {
    return source;
  }
  const ranges = findMatchRanges(source, query);
  const focus = ranges.length > 0 ? ranges[0].start : 0;
  let start = Math.max(0, focus - Math.floor(maxLength / 3));
  let end = Math.min(source.length, start + maxLength);
  start = Math.max(0, end - maxLength);
  if (start > 0) {
    const space = source.indexOf(" ", start);
    if (space !== -1 && space < focus) {
      start = space + 1;
    }
  }
  if (end < source.length) {
    const space = source.lastIndexOf(" ", end);
    if (space > focus) {
      end = space;
    }
  }
  const body = source.slice(start, end).trim();
  return `${start > 0 ? "…" : ""}${body}${end < source.length ? "…" : ""}`;
}