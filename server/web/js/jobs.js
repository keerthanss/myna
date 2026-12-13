import { apiFetch, ApiError } from "./api.js";
import {
  formatBytes,
  formatDateTime,
  formatDuration,
  formatPercent,
} from "./format.js";
import { uploadFile } from "./uploader.js";
import { addOverflowConsent } from "./overflow-consent.js";

const POLL_MS = 4000;
const UNFINISHED = new Set(["queued", "fetching", "running"]);
const SOURCE_LABELS = {
  file: "Upload",
  link: "Media link",
  room: "Room recording",
  tab: "Browser tab",
};

const list = document.getElementById("jobs-list");
const empty = document.getElementById("jobs-empty");
const jobsStatus = document.getElementById("jobs-status");

let timer = null;
let loading = false;

function setStatus(node, message, isError = false) {
  node.textContent = message || "";
  node.classList.toggle("error", Boolean(isError));
}

function stateLabel(job) {
  switch (job.state) {
    case "queued":
      return "Queued";
    case "fetching":
      return "Downloading the link";
    case "running":
      return `Transcribing · ${formatPercent(job.progress)}`;
    case "done":
      return "Done";
    case "failed":
      return "Failed";
    case "cancelled":
      return "Cancelled";
    default:
      return job.state;
  }
}

function jobMeta(job) {
  const parts = [SOURCE_LABELS[job.source] || job.source, formatDateTime(job.created_at)];
  if (job.audio_seconds) {
    parts.push(formatDuration(job.audio_seconds));
  }
  if (job.model) {
    parts.push(job.model);
  }
  return parts.filter(Boolean).join(" · ");
}
function renderJob(job) {
  const item = document.createElement("li");
  item.className = "job";
  const head = document.createElement("div");
  head.className = "job-head";
  const title = document.createElement("a");
  title.className = "job-title";
  title.href = `/jobs/${encodeURIComponent(job.id)}`;
  title.textContent = job.title || "Untitled recording";
  const state = document.createElement("span");
  state.className = "job-state";
  state.dataset.state = job.state;
  state.textContent = stateLabel(job);
  head.append(title, state);
  const meta = document.createElement("p");
  meta.className = "job-meta";
  meta.textContent = jobMeta(job);
  item.append(head, meta);
  if (job.message) {
    const note = document.createElement("p");
    note.className = "job-meta";
    note.textContent = job.message;
    item.append(note);
  }
  if (job.state === "running") {
    const progress = document.createElement("progress");
    progress.className = "job-progress";
    progress.max = 100;
    progress.value = Math.round(Number(job.progress || 0) * 100);
    progress.setAttribute("aria-label", "Transcription progress");
    item.append(progress);
  }
  if (UNFINISHED.has(job.state)) {
    const actions = document.createElement("div");
    actions.className = "job-actions";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = job.state === "running" ? "Cancel transcription" : "Cancel";
    cancel.addEventListener("click", () => cancelJob(job));
    actions.append(cancel);
    item.append(actions);
  }
  return item;
}
function renderJobs(jobs) {
  list.replaceChildren(...jobs.map(renderJob));
  empty.hidden = jobs.length > 0;
  const unfinished = jobs.some((job) => UNFINISHED.has(job.state));
  if (unfinished && timer === null) {
    timer = window.setInterval(loadJobs, POLL_MS);
  } else if (!unfinished && timer !== null) {
    window.clearInterval(timer);
    timer = null;
  }
}

async function loadJobs() {
  if (loading) {
    return;
  }
  loading = true;
  try {
    const data = await apiFetch("/api/jobs");
    renderJobs(data.jobs || []);
    if (jobsStatus.classList.contains("error")) {
      setStatus(jobsStatus, "");
    }
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return;
    }
    setStatus(jobsStatus, "Could not load your jobs. Retrying shortly.", true);
  } finally {
    loading = false;
  }
}

async function cancelJob(job) {
  try {
    await apiFetch(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, {
      method: "POST",
    });
    await loadJobs();
  } catch (error) {
    setStatus(jobsStatus, error.message || "Could not cancel that job.", true);
  }
}
const tabs = Array.from(document.querySelectorAll("[role='tab']"));

function selectTab(index, moveFocus = true) {
  tabs.forEach((tab, position) => {
    const panel = document.getElementById(tab.getAttribute("aria-controls"));
    const selected = position === index;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    if (panel) {
      panel.hidden = !selected;
    }
  });
  if (moveFocus) {
    tabs[index].focus();
  }
}

tabs.forEach((tab, index) => {
  tab.addEventListener("click", () => selectTab(index, false));
  tab.addEventListener("keydown", (event) => {
    let next = null;
    if (event.key === "ArrowRight") {
      next = (index + 1) % tabs.length;
    } else if (event.key === "ArrowLeft") {
      next = (index - 1 + tabs.length) % tabs.length;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = tabs.length - 1;
    }
    if (next !== null) {
      event.preventDefault();
      selectTab(next);
    }
  });
});

function bindModelLanguage(model, language) {
  const auto = language.querySelector("option[value='auto']");
  const apply = () => {
    const englishOnly = model.value === "distil-large-v3";
    if (auto) {
      auto.disabled = englishOnly;
    }
    if (englishOnly && language.value !== "en") {
      language.value = "en";
    }
  };
  model.addEventListener("change", apply);
  apply();
}
const fileForm = document.getElementById("panel-file");
const fileInput = document.getElementById("file");
const fileTitle = document.getElementById("file-title");
const fileStatus = document.getElementById("file-status");
const fileProgress = document.getElementById("file-progress");
const fileSubmit = fileForm.querySelector("button[type='submit']");

fileInput.addEventListener("change", () => {
  const file = fileInput.files && fileInput.files[0];
  if (file && !fileTitle.value.trim()) {
    fileTitle.value = file.name.replace(/\.[^.]+$/, "").slice(0, 200);
  }
});

fileForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = fileInput.files && fileInput.files[0];
  if (!file) {
    setStatus(fileStatus, "Choose an audio or video file first.", true);
    return;
  }
  fileSubmit.disabled = true;
  fileProgress.hidden = false;
  fileProgress.value = 0;
  setStatus(fileStatus, "Uploading…");
  try {
    const jobId = await uploadFile(
      file,
      {
        title: fileTitle.value.trim(),
        model: document.getElementById("file-model").value,
        language: document.getElementById("file-language").value,
        expected_speakers: document.getElementById("file-speakers").value,
        allow_overflow: Boolean(
          (await fileOverflowConsent)?.checked,
        ),
      },
      ({ uploadedBytes, totalBytes }) => {
        const percent = totalBytes > 0 ? (uploadedBytes / totalBytes) * 100 : 0;
        fileProgress.value = Math.round(percent);
        setStatus(
          fileStatus,
          `Uploading… ${Math.round(percent)}% (${formatBytes(uploadedBytes)} of ${formatBytes(totalBytes)})`,
        );
      },
    );
    setStatus(fileStatus, "Uploaded. Opening the job…");
    window.location.assign(`/jobs/${encodeURIComponent(jobId)}`);
  } catch (error) {
    fileSubmit.disabled = false;
    fileProgress.hidden = true;
    setStatus(
      fileStatus,
      error.message || "The upload failed. Check the connection and try again.",
      true,
    );
  }
});
const linkForm = document.getElementById("panel-link");
const linkStatus = document.getElementById("link-status");
const linkSubmit = linkForm.querySelector("button[type='submit']");
const fileOverflowConsent = addOverflowConsent(fileForm);
const linkOverflowConsent = addOverflowConsent(linkForm);

linkForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = document.getElementById("link-url").value.trim();
  if (!url) {
    setStatus(linkStatus, "Paste a direct media link first.", true);
    return;
  }
  linkSubmit.disabled = true;
  setStatus(linkStatus, "Starting the download…");
  try {
    const data = await apiFetch("/api/links", {
      method: "POST",
      body: {
        url,
        title: document.getElementById("link-title").value.trim(),
        model: document.getElementById("link-model").value,
        language: document.getElementById("link-language").value,
        expected_speakers: document.getElementById("link-speakers").value,
        allow_overflow: Boolean(
          (await linkOverflowConsent)?.checked,
        ),
      },
    });
    setStatus(linkStatus, "Queued. Opening the job…");
    window.location.assign(`/jobs/${encodeURIComponent(data.job_id)}`);
  } catch (error) {
    linkSubmit.disabled = false;
    setStatus(linkStatus, error.message || "Could not start that link.", true);
  }
});

bindModelLanguage(
  document.getElementById("file-model"),
  document.getElementById("file-language"),
);
bindModelLanguage(
  document.getElementById("link-model"),
  document.getElementById("link-language"),
);

loadJobs();