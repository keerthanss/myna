import { apiFetch, ApiError } from "./api.js";
import { appendHighlighted } from "./dom.js";
import { formatClock } from "./format.js";
import { snippetText } from "./highlight.js";
import { transcriptHref } from "./segments.js";

const form = document.getElementById("search-form");
const input = document.getElementById("q");
const status = document.getElementById("search-status");
const results = document.getElementById("results");

function setStatus(text, isError = false) {
  status.textContent = text || "";
  status.classList.toggle("error", Boolean(isError));
}

function renderResult(result, query) {
  const item = document.createElement("li");
  item.className = "result";
  const link = document.createElement("a");
  link.href = transcriptHref(result.job_id, result.start);
  link.textContent = result.title || "Untitled recording";
  const meta = document.createElement("p");
  meta.className = "meta";
  const parts = [formatClock(result.start)];
  if (result.speaker) {
    parts.push(result.speaker);
  }
  meta.textContent = parts.join(" · ");
  const snippet = document.createElement("p");
  snippet.className = "snippet";
  appendHighlighted(snippet, snippetText(result.text, query), query);
  item.append(link, meta, snippet);
  return item;
}

async function runSearch(value) {
  const text = String(value || "").trim();
  results.replaceChildren();
  if (!text) {
    setStatus("Type a word to search your transcripts.");
    return;
  }
  setStatus("Searching…");
  try {
    const params = new URLSearchParams({ q: text, limit: "50" });
    const data = await apiFetch(`/api/search?${params.toString()}`);
    const found = Array.isArray(data.results) ? data.results : [];
    results.replaceChildren(
      ...found.map((result) => renderResult(result, text)),
    );
    setStatus(
      `${found.length} ${found.length === 1 ? "match" : "matches"} for “${text}”.`,
    );
    window.history.replaceState(null, "", `/search?q=${encodeURIComponent(text)}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return;
    }
    setStatus(error.message || "The search failed. Try again.", true);
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch(input.value);
});

const initial = new URLSearchParams(window.location.search).get("q") || "";
if (initial) {
  input.value = initial;
  runSearch(initial);
} else {
  setStatus("Type a word to search your transcripts.");
}