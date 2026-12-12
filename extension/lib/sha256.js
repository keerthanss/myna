// SHA-256 of a chunk, as lowercase hex. WebCrypto exists in the service worker,
// the offscreen document and Node, so the shipped function is what tests drive.

export function toUint8Array(bytes) {
  if (bytes instanceof Uint8Array) return bytes;
  if (bytes instanceof ArrayBuffer) return new Uint8Array(bytes);
  if (ArrayBuffer.isView(bytes)) return new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  throw new TypeError("sha256Hex needs an ArrayBuffer, a typed array or a DataView");
}

export function toHex(bytes) {
  let out = "";
  for (const byte of bytes) out += byte.toString(16).padStart(2, "0");
  return out;
}

export async function sha256Hex(bytes) {
  const digest = await globalThis.crypto.subtle.digest("SHA-256", toUint8Array(bytes));
  return toHex(new Uint8Array(digest));
}
