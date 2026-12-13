import { apiFetch, ApiError } from "./api.js";
import { appendHighlighted, clear } from "./dom.js";
import { formatClock, formatDateTime, formatDuration } from "./format.js";
import { matchTerms } from "./highlight.js";
import {
  cacheLocalAudio,
  clearLocalAudio,
  prepareLocalAudio,
} from "./local-audio.js";
import { findForJob, recordingBlob } from "./record-store.js";
import { countSpeakers, findSegmentIndex, groupSegments } from "./segments.js";

const MODEL_LABELS = {
  "large-v3-turbo": "large-v3-turbo (multilingual)",
  "distil-large-v3": "distil-large-v3 (English)",
};
const STATE_TEXT = {
  queued: "queued",
  fetching: "downloading its media",
  running: "still being transcribed",
  failed: "failed",
  cancelled: "cancelled",
};
const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
const UNFINISHED = new Set(["queued", "fetching", "running"]);
const REFRESH_MS = 5000;

const linesHost = document.getElementById("lines");
const loading = document.getElementById("job-loading");
const errorBox = document.getElementById("job-error");
const view = document.getElementById("job-view");
const titleNode = document.getElementById("job-title");
const metaNode = document.getElementById("job-meta");
const noteNode = document.getElementById("job-note");
const findInput = document.getElementById("find");
const findEmpty = document.getElementById("find-empty");
const localInput = document.getElementById("local-file");
const localSaved = document.getElementById("local-saved");
const audioStatus = document.getElementById("audio-status");
const player = document.getElementById("player");
const deleteButton = document.getElementById("delete-job");
const deleteStatus = document.getElementById("delete-status");

const jobId = window.location.pathname.split("/").filter(Boolean).pop() || "";

let segments = [];
let lineEntries = [];
let groupEntries = [];
let currentLine = -1;
let audioPrepared = false;
let savedChecked = false;
let filterTimer = 0;

function modelLabel(model) {
  return MODEL_LABELS[model] || model || "unknown model";
}

function fail(message) {
  loading.hidden = true;
  errorBox.textContent = message;
  errorBox.hidden = false;
}
function seekTo(seconds) {
  if (!player.src) {
    audioStatus.textContent = "Choose a local copy above to play from this device.";
    return;
  }
  player.currentTime = Number(seconds) || 0;
  const started = player.play();
  if (started && typeof started.catch === "function") {
    started.catch(() => {});
  }
}

function renderTranscript() {
  linesHost.replaceChildren();
  lineEntries = new Array(segments.length);
  groupEntries = [];
  for (const group of groupSegments(segments)) {
    const section = document.createElement("section");
    section.className = "speaker-group";
    if (group.speaker) {
      const heading = document.createElement("h2");
      heading.className = "speaker";
      heading.textContent = group.speaker;
      section.append(heading);
    }
    const list = document.createElement("ol");
    list.className = "lines";
    const entries = [];
    for (const segment of group.segments) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "line";
      button.dataset.start = String(segment.start);
      const time = document.createElement("span");
      time.className = "line-time";
      time.textContent = formatClock(segment.start);
      const text = document.createElement("span");
      text.className = "line-text";
      button.append(time, text);
      button.addEventListener("click", () => seekTo(segment.start));
      item.append(button);
      list.append(item);
      const entry = { segment, item, button, text };
      entries.push(entry);
      lineEntries[segment.index] = entry;
    }
    section.append(list);
    linesHost.append(section);
    groupEntries.push({ element: section, entries });
  }
  applyQuery("");
  applyHash();
}
function applyQuery(value) {
  const terms = matchTerms(value);
  let visibleCount = 0;
  for (const entry of lineEntries) {
    if (!entry) {
      continue;
    }
    const haystack = entry.segment.text.toLowerCase();
    const matches = terms.every((term) => haystack.includes(term));
    entry.item.hidden = terms.length > 0 && !matches;
    if (!entry.item.hidden) {
      visibleCount += 1;
    }
    clear(entry.text);
    appendHighlighted(entry.text, entry.segment.text, value);
  }
  for (const group of groupEntries) {
    group.element.hidden = group.entries.every((entry) => entry.item.hidden);
  }
  findEmpty.hidden = !(terms.length > 0 && visibleCount === 0);
}

function markCurrent(index) {
  if (index === currentLine) {
    return;
  }
  const previous = lineEntries[currentLine];
  if (previous) {
    previous.button.classList.remove("current");
    previous.button.removeAttribute("aria-current");
  }
  currentLine = index;
  const entry = lineEntries[index];
  if (entry) {
    entry.button.classList.add("current");
    entry.button.setAttribute("aria-current", "true");
  }
}

player.addEventListener("timeupdate", () => {
  if (segments.length === 0) {
    return;
  }
  markCurrent(findSegmentIndex(segments, player.currentTime));
});

player.addEventListener("pause", () => {
  const entry = lineEntries[currentLine];
  if (entry) {
    entry.button.removeAttribute("aria-current");
  }
});

function applyHash() {
  const match = /^#t=(\d+(?:\.\d+)?)$/.exec(window.location.hash);
  if (!match || segments.length === 0) {
    return;
  }
  const index = findSegmentIndex(segments, Number(match[1]));
  const entry = lineEntries[index];
  if (!entry) {
    return;
  }
  for (const line of lineEntries) {
    if (line) {
      line.button.classList.remove("target");
    }
  }
  entry.button.classList.add("target");
  entry.item.scrollIntoView({ block: "center" });
  if (player.src) {
    player.currentTime = Number(entry.segment.start) || 0;
  }
}

window.addEventListener("hashchange", applyHash);
findInput.addEventListener("input", () => {
  window.clearTimeout(filterTimer);
  filterTimer = window.setTimeout(() => applyQuery(findInput.value), 150);
});

localInput.addEventListener("change", async () => {
  const file = localInput.files && localInput.files[0];
  if (!file) {
    return;
  }
  audioStatus.textContent = "Preparing the local copy…";
  try {
    if (!audioPrepared) {
      audioPrepared = await prepareLocalAudio();
    }
    if (!audioPrepared) {
      audioStatus.textContent =
        "Local playback is not available in this browser or connection. Your file was not uploaded.";
      return;
    }
    const path = await cacheLocalAudio(file);
    player.src = path;
    player.hidden = false;
    audioStatus.textContent =
      `Playing ${file.name}. The file stays on this device and is never uploaded.`;
    applyHash();
  } catch (error) {
    audioStatus.textContent = "Could not open that file for playback.";
  }
});

async function offerSavedCopy() {
  if (savedChecked) {
    return;
  }
  savedChecked = true;
  try {
    const record = await findForJob(jobId);
    if (!record) {
      return;
    }
    localSaved.hidden = false;
    localSaved.addEventListener("click", async () => {
      audioStatus.textContent = "Opening the copy kept on this device…";
      try {
        if (!audioPrepared) {
          audioPrepared = await prepareLocalAudio();
        }
        if (!audioPrepared) {
          audioStatus.textContent =
            "Local playback is not available in this browser or connection.";
          return;
        }
        const path = await cacheLocalAudio(recordingBlob(record));
        player.src = path;
        player.hidden = false;
        audioStatus.textContent =
          "Playing the copy saved on this device. It is never uploaded.";
        applyHash();
      } catch (error) {
        audioStatus.textContent = "Could not open the saved copy.";
      }
    });
  } catch (error) {
    localSaved.hidden = true;
  }
}

deleteButton.addEventListener("click", async () => {
  const sure = window.confirm(
    "Delete this job and its transcript? This cannot be undone.",
  );
  if (!sure) {
    return;
  }
  deleteButton.disabled = true;
  deleteStatus.textContent = "Deleting…";
  try {
    await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
    await clearLocalAudio();
    window.location.assign("/");
  } catch (error) {
    deleteButton.disabled = false;
    deleteStatus.textContent = error.message || "Could not delete this transcript.";
  }
});
function show(job) {
  loading.hidden = true;
  view.hidden = false;
  const name = job.title || "Untitled recording";
  titleNode.textContent = name;
  document.title = `${name} – Myna`;

  const parts = [];
  if (job.created_at) {
    parts.push(formatDateTime(job.created_at));
  }
  if (job.audio_seconds) {
    parts.push(formatDuration(job.audio_seconds));
  }
  parts.push(modelLabel(job.model));
  if (job.language) {
    parts.push(`Language: ${job.language}`);
  }
  const speakers = countSpeakers(segments);
  if (speakers > 0) {
    parts.push(`${speakers} speaker${speakers === 1 ? "" : "s"}`);
  }
  metaNode.textContent = parts.join(" · ");

  const notes = [];
  if (job.state !== "done") {
    notes.push(
      `This job is ${STATE_TEXT[job.state] || job.state}. The transcript appears when it is done.`,
    );
  }
  if (job.message) {
    notes.push(job.message);
  }
  noteNode.textContent = notes.join("\n");
  noteNode.hidden = notes.length === 0;

  const ready = job.state === "done";
  for (const format of ["txt", "srt", "vtt"]) {
    const link = document.getElementById(`download-${format}`);
    if (ready) {
      link.href = `/api/jobs/${encodeURIComponent(job.id)}/download.${format}`;
      link.removeAttribute("aria-disabled");
      link.removeAttribute("tabindex");
    } else {
      link.href = "#";
      link.setAttribute("aria-disabled", "true");
      link.setAttribute("tabindex", "-1");
    }
  }
  renderTranscript();
  offerSavedCopy();
  if (UNFINISHED.has(job.state)) {
    window.setTimeout(load, REFRESH_MS);
  }
}

async function load() {
  if (!ID_PATTERN.test(jobId)) {
    fail("That transcript was not found.");
    return;
  }
  try {
    const data = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/transcript`);
    segments = Array.isArray(data.segments) ? data.segments : [];
    show(data.job);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return;
    }
    if (error instanceof ApiError && error.status === 404) {
      fail("That transcript was not found, or it belongs to another account.");
      return;
    }
    fail(error.message || "Could not load this transcript.");
  }
}

load();