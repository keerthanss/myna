import test from "node:test";
import assert from "node:assert/strict";
import { sha256Hex, toHex } from "../lib/sha256.js";

test("SHA-256 of a known string", async () => {
  const hex = await sha256Hex(new TextEncoder().encode("hello world"));
  assert.equal(hex, "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9");
});

test("SHA-256 of an empty buffer", async () => {
  assert.equal(await sha256Hex(new Uint8Array(0)), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
});

test("a typed array and its ArrayBuffer give the same digest", async () => {
  const bytes = new TextEncoder().encode("chunk-42");
  const fromView = await sha256Hex(bytes);
  const fromBuffer = await sha256Hex(bytes.buffer.slice(0));
  assert.equal(fromView, fromBuffer);
  assert.match(fromView, /^[0-9a-f]{64}$/);
});

test("toHex pads single digits", () => {
  assert.equal(toHex(new Uint8Array([0, 1, 15, 16, 255])), "00010f10ff");
});

test("a non-binary value is refused", async () => {
  await assert.rejects(() => sha256Hex("hello"), TypeError);
});
