import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULT_SETTINGS,
  LANGUAGES,
  MODELS,
  insecureServerWarning,
  maskToken,
  normalizeServerUrl,
  permissionPatternFor,
  validateSettings,
  validateToken,
} from "../lib/settings.js";

const TOKEN = "myna_" + "a".repeat(43);

test("a missing scheme is filled in with http", () => {
  assert.equal(normalizeServerUrl("127.0.0.1:8000").url, "http://127.0.0.1:8000");
  assert.equal(normalizeServerUrl("  http://127.0.0.1:8000/ ").url, "http://127.0.0.1:8000");
  assert.equal(normalizeServerUrl("https://192.168.1.5:8443").url, "https://192.168.1.5:8443");
});

test("only http and https addresses are accepted", () => {
  assert.match(normalizeServerUrl("ftp://example.com").error, /http:\/\/ or https:\/\//);
  assert.match(normalizeServerUrl("javascript:alert(1)").error, /http:\/\/ or https:\/\//);
  assert.match(normalizeServerUrl("").error, /Enter the Myna server address/);
  assert.match(normalizeServerUrl("http://user:pw@127.0.0.1:8000").error, /username and password/);
  assert.match(normalizeServerUrl("http://127.0.0.1:8000/?a=1").error, /\?query/);
});

test("the permission pattern is the bare origin", () => {
  assert.equal(permissionPatternFor("http://127.0.0.1:8000"), "http://127.0.0.1:8000/*");
  assert.equal(permissionPatternFor("https://192.168.1.5:8443/"), "https://192.168.1.5:8443/*");
});

test("the token must look like a personal Myna token", () => {
  assert.equal(validateToken(TOKEN).ok, true);
  assert.equal(validateToken("  " + TOKEN + " ").token, TOKEN);
  assert.match(validateToken("").error, /Paste the personal token/);
  assert.match(validateToken("abc123").error, /begin with myna_/);
  assert.match(validateToken("myna_short").error, /cut short/);
  assert.equal(validateToken("myna_" + "b".repeat(43) + "!").ok, false);
});

test("the token is shown masked and never whole", () => {
  const masked = maskToken(TOKEN);
  assert.equal(masked.startsWith("myna_"), true);
  assert.equal(masked.includes("a".repeat(20)), false);
  assert.equal(masked.endsWith("aaaa"), true);
  assert.equal(maskToken(""), "");
});
test("distil-large-v3 forces English", () => {
  const result = validateSettings({ model: "distil-large-v3", language: "de" });
  assert.equal(result.ok, true);
  assert.equal(result.settings.language, "en");
  assert.equal(result.notes.length, 1);
  const automatic = validateSettings({ model: "distil-large-v3", language: "auto" });
  assert.equal(automatic.settings.language, "en");
});

test("the defaults need no configuration", () => {
  const result = validateSettings({});
  assert.equal(result.ok, true);
  assert.deepEqual(result.settings, DEFAULT_SETTINGS);
});

test("bad field values are reported per field", () => {
  const result = validateSettings({ serverUrl: "ftp://x", model: "tiny", language: "xx", expectedSpeakers: 21 });
  assert.equal(result.ok, false);
  assert.ok(result.errors.serverUrl);
  assert.ok(result.errors.model);
  assert.ok(result.errors.language);
  assert.ok(result.errors.expectedSpeakers);
});

test("speaker counts accept automatic and 1 to 20 only", () => {
  assert.equal(validateSettings({ expectedSpeakers: "0" }).settings.expectedSpeakers, 0);
  assert.equal(validateSettings({ expectedSpeakers: "4" }).settings.expectedSpeakers, 4);
  assert.equal(validateSettings({ expectedSpeakers: "" }).settings.expectedSpeakers, 0);
  assert.equal(validateSettings({ expectedSpeakers: "21" }).ok, false);
  assert.equal(validateSettings({ expectedSpeakers: "-1" }).ok, false);
  assert.equal(validateSettings({ expectedSpeakers: "2.5" }).ok, false);
});

test("every offered language has a code and a name", () => {
  assert.ok(LANGUAGES.length > 30);
  for (const entry of LANGUAGES) {
    assert.equal(entry.length, 2);
    assert.match(entry[0], /^([a-z]{2,3}|auto)$/);
  }
  assert.deepEqual(Object.keys(MODELS), ["large-v3-turbo", "distil-large-v3"]);
  assert.equal(MODELS["distil-large-v3"].englishOnly, true);
  assert.equal(MODELS["large-v3-turbo"].englishOnly, false);
});

test("plain http to a non-local host is allowed but warned about", () => {
  assert.match(insecureServerWarning("http://192.168.1.5:8000"), /unencrypted/);
  assert.match(insecureServerWarning("http://myna.example.com"), /https:\/\//);
  assert.equal(insecureServerWarning("http://127.0.0.1:8000"), "");
  assert.equal(insecureServerWarning("http://localhost:8000"), "");
  assert.equal(insecureServerWarning("http://[::1]:8000"), "");
  assert.equal(insecureServerWarning("https://192.168.1.5:8443"), "");
  assert.equal(insecureServerWarning("not a url at all"), "");
});