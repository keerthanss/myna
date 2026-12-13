/* Small, pure formatting helpers shared by the pages. */

function pad(value) {
  return String(value).padStart(2, "0");
}

export function formatClock(totalSeconds) {
  const seconds = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  if (hours > 0) {
    return `${hours}:${pad(minutes)}:${pad(rest)}`;
  }
  return `${minutes}:${pad(rest)}`;
}

export function formatDuration(totalSeconds) {
  if (totalSeconds === null || totalSeconds === undefined) {
    return "—";
  }
  const value = Number(totalSeconds);
  if (!Number.isFinite(value) || value <= 0) {
    return "—";
  }
  return formatClock(value);
}

export function formatDateTime(value) {
  if (!value) {
    return "";
  }
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) {
    return "";
  }
  return moment.toLocaleString();
}

export function formatDate(value) {
  if (!value) {
    return "";
  }
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) {
    return "";
  }
  return moment.toLocaleDateString();
}

export function formatBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value < 0) {
    return "0 B";
  }
  if (value < 1024) {
    return `${Math.round(value)} B`;
  }
  if (value < 1024 ** 2) {
    return `${(value / 1024).toFixed(0)} KB`;
  }
  if (value < 1024 ** 3) {
    return `${(value / 1024 ** 2).toFixed(1)} MB`;
  }
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

export function formatPercent(fraction) {
  const value = Number(fraction);
  if (!Number.isFinite(value)) {
    return "0%";
  }
  return `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`;
}