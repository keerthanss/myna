import test from "node:test";
import assert from "node:assert/strict";
import { isCapturableUrl } from "../lib/tabs.js";

test("ordinary web pages can be recorded", () => {
  assert.equal(isCapturableUrl("https://meet.google.com/abc-defg-hij").ok, true);
  assert.equal(isCapturableUrl("https://www.youtube.com/watch?v=1").ok, true);
  assert.equal(isCapturableUrl("http://127.0.0.1:8000/jobs/x").ok, true);
});

test("browser pages are refused with a reason", () => {
  const refused = [
    "chrome://settings",
    "chrome-extension://abc/popup.html",
    "about:blank",
    "file:///C:/notes.txt",
    "view-source:https://example.com",
  ];
  for (const url of refused) {
    const result = isCapturableUrl(url);
    assert.equal(result.ok, false, url);
    assert.ok(result.reason.length > 0, url);
  }
});

test("the Web Store is refused", () => {
  assert.equal(isCapturableUrl("https://chromewebstore.google.com/detail/x").ok, false);
  assert.equal(isCapturableUrl("https://chrome.google.com/webstore/detail/x").ok, false);
});

test("an unknown page is left to Chrome", () => {
  assert.equal(isCapturableUrl("").ok, true);
  assert.equal(isCapturableUrl("not a url").ok, false);
});
