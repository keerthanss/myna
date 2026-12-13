/* Service worker that plays a local copy without a blob: URL.

The transcript page stores the student's chosen file in Cache Storage under
/local-audio/<id>. This worker answers those same-origin requests (including
byte ranges, which audio seeking needs) from that cache, so the page can use a
plain <audio src="/local-audio/..."> under the strict CSP. The file never
leaves the device.
*/

import { parseRange } from "/static/js/range.js";

const CACHE_NAME = "myna-local-audio";

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (!url.pathname.startsWith("/local-audio/")) {
    return;
  }
  event.respondWith(serveAudio(url.pathname, event.request));
});

async function serveAudio(path, request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(path);
  if (!cached) {
    return new Response("Not found", {
      status: 404,
      headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
    });
  }
  const blob = await cached.blob();
  const type = cached.headers.get("Content-Type") || "application/octet-stream";
  const range = parseRange(request.headers.get("range"), blob.size);
  if (range === "unsatisfiable") {
    return new Response(null, {
      status: 416,
      headers: { "Content-Range": `bytes */${blob.size}` },
    });
  }
  if (range) {
    const body = blob.slice(range.start, range.end + 1);
    return new Response(body, {
      status: 206,
      headers: {
        "Content-Type": type,
        "Content-Length": String(body.size),
        "Content-Range": `bytes ${range.start}-${range.end}/${blob.size}`,
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
      },
    });
  }
  return new Response(blob, {
    status: 200,
    headers: {
      "Content-Type": type,
      "Content-Length": String(blob.size),
      "Accept-Ranges": "bytes",
      "Cache-Control": "no-store",
    },
  });
}