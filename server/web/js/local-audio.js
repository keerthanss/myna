/* Local playback without blob: URLs: a service worker serves the file. */

const CACHE_NAME = "myna-local-audio";
const AUDIO_TYPES = [
  [".webm", "audio/webm"],
  [".weba", "audio/webm"],
  [".mp3", "audio/mpeg"],
  [".m4a", "audio/mp4"],
  [".mp4", "audio/mp4"],
  [".wav", "audio/wav"],
  [".ogg", "audio/ogg"],
  [".oga", "audio/ogg"],
  [".opus", "audio/ogg"],
  [".flac", "audio/flac"],
  [".aac", "audio/aac"],
];

export function audioTypeFor(name, type) {
  if (type) {
    return type;
  }
  const lower = String(name || "").toLowerCase();
  for (const [suffix, media] of AUDIO_TYPES) {
    if (lower.endsWith(suffix)) {
      return media;
    }
  }
  return "application/octet-stream";
}

function waitForController(timeoutMs = 5000) {
  return new Promise((resolve) => {
    if (navigator.serviceWorker.controller) {
      resolve(true);
      return;
    }
    const timer = window.setTimeout(() => {
      navigator.serviceWorker.removeEventListener("controllerchange", changed);
      resolve(Boolean(navigator.serviceWorker.controller));
    }, timeoutMs);
    function changed() {
      window.clearTimeout(timer);
      navigator.serviceWorker.removeEventListener("controllerchange", changed);
      resolve(true);
    }
    navigator.serviceWorker.addEventListener("controllerchange", changed);
  });
}

export async function prepareLocalAudio() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) {
    return false;
  }
  try {
    await navigator.serviceWorker.register("/sw.js", {
      type: "module",
      scope: "/",
    });
    await navigator.serviceWorker.ready;
    return await waitForController();
  } catch (error) {
    return false;
  }
}

export async function cacheLocalAudio(file) {
  if (!("caches" in window)) {
    throw new Error("cache storage is unavailable");
  }
  const cache = await caches.open(CACHE_NAME);
  for (const request of await cache.keys()) {
    await cache.delete(request);
  }
  const rawId = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : Array.from(
      crypto.getRandomValues(new Uint8Array(16)),
      (byte) => byte.toString(16).padStart(2, "0"),
    ).join("");
  const path = `/local-audio/${rawId.replace(/[^A-Za-z0-9]/g, "")}`;
  await cache.put(
    path,
    new Response(file, {
      headers: { "Content-Type": audioTypeFor(file.name, file.type) },
    }),
  );
  return path;
}

export async function clearLocalAudio() {
  if (!("caches" in window)) {
    return;
  }
  try {
    await caches.delete(CACHE_NAME);
  } catch (error) {
    // The cache is best effort; a failed cleanup must not block sign-out.
  }
}