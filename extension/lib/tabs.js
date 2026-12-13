// Which pages Chrome refuses to let an extension capture. Pure.

const BLOCKED_SCHEMES = new Set([
  "chrome:", "chrome-extension:", "chrome-untrusted:", "devtools:", "about:",
  "view-source:", "edge:", "brave:", "opera:", "vivaldi:", "file:",
]);

export function isCapturableUrl(raw) {
  if (!raw) return { ok: true, reason: "" };
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    return { ok: false, reason: "Myna can't tell what page this is. Reload the lecture tab and try again." };
  }
  if (BLOCKED_SCHEMES.has(url.protocol)) {
    return { ok: false, reason: "Chrome won't let extensions record pages like chrome:// or extension pages. Open the lecture tab itself and press Start there." };
  }
  const webstore = url.hostname === "chromewebstore.google.com"
    || (url.hostname === "chrome.google.com" && url.pathname.startsWith("/webstore"));
  if (webstore) {
    return { ok: false, reason: "Chrome won't let extensions record the Web Store. Open the lecture tab and press Start there." };
  }
  return { ok: true, reason: "" };
}
