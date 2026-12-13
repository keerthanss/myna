/* DOM helpers. Every piece of text goes in as a text node, never as HTML. */

import { findMatchRanges } from "./highlight.js";

export function clear(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

export function appendHighlighted(parent, text, query) {
  const source = String(text || "");
  const ranges = findMatchRanges(source, query);
  let cursor = 0;
  for (const range of ranges) {
    if (range.start > cursor) {
      parent.append(document.createTextNode(source.slice(cursor, range.start)));
    }
    const mark = document.createElement("mark");
    mark.textContent = source.slice(range.start, range.end);
    parent.append(mark);
    cursor = range.end;
  }
  if (cursor < source.length) {
    parent.append(document.createTextNode(source.slice(cursor)));
  }
}