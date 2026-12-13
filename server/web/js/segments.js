/* Transcript shape helpers: grouping, seeking and speaker counts. */

export function groupSegments(segments) {
  const groups = [];
  let current = null;
  (Array.isArray(segments) ? segments : []).forEach((segment, index) => {
    const speaker = segment.speaker === null || segment.speaker === undefined
      ? ""
      : String(segment.speaker);
    if (current === null || current.speaker !== speaker) {
      current = { speaker, segments: [] };
      groups.push(current);
    }
    current.segments.push(Object.assign({ index }, segment));
  });
  return groups;
}

export function findSegmentIndex(segments, seconds) {
  if (!Array.isArray(segments) || segments.length === 0) {
    return -1;
  }
  const time = Number(seconds);
  if (!Number.isFinite(time)) {
    return 0;
  }
  let found = 0;
  for (let index = 0; index < segments.length; index += 1) {
    if (Number(segments[index].start) <= time + 0.001) {
      found = index;
    } else {
      break;
    }
  }
  return found;
}

export function countSpeakers(segments) {
  const names = new Set();
  for (const segment of Array.isArray(segments) ? segments : []) {
    if (segment.speaker) {
      names.add(String(segment.speaker));
    }
  }
  return names.size;
}

export function transcriptHref(jobId, seconds) {
  const time = Number(seconds);
  const safe = Number.isFinite(time) && time > 0 ? time : 0;
  return `/jobs/${encodeURIComponent(String(jobId || ""))}#t=${safe}`;
}