// Server address, token and recording settings. Pure: no chrome.*, so these
// rules are unit-tested exactly as shipped.

export const MODELS = {
  "large-v3-turbo": { label: "Multilingual — large-v3-turbo (recommended)", englishOnly: false },
  "distil-large-v3": { label: "English only, faster — distil-large-v3", englishOnly: true },
};

export const DEFAULT_SETTINGS = Object.freeze({
  serverUrl: "http://127.0.0.1:8000",
  model: "large-v3-turbo",
  language: "auto",
  expectedSpeakers: 0,
});
export const LANGUAGES = [
  ["auto", "Detect automatically"],
  ["en", "English"], ["es", "Spanish"], ["fr", "French"], ["de", "German"],
  ["it", "Italian"], ["pt", "Portuguese"], ["nl", "Dutch"], ["sv", "Swedish"],
  ["da", "Danish"], ["no", "Norwegian"], ["fi", "Finnish"], ["pl", "Polish"],
  ["cs", "Czech"], ["sk", "Slovak"], ["hu", "Hungarian"], ["ro", "Romanian"],
  ["bg", "Bulgarian"], ["el", "Greek"], ["ru", "Russian"], ["uk", "Ukrainian"],
  ["tr", "Turkish"], ["ar", "Arabic"], ["he", "Hebrew"], ["fa", "Persian"],
  ["hi", "Hindi"], ["bn", "Bengali"], ["ta", "Tamil"], ["te", "Telugu"],
  ["ur", "Urdu"], ["zh", "Chinese"], ["ja", "Japanese"], ["ko", "Korean"],
  ["vi", "Vietnamese"], ["th", "Thai"], ["id", "Indonesian"], ["ms", "Malay"],
  ["sw", "Swahili"], ["af", "Afrikaans"], ["ca", "Catalan"], ["hr", "Croatian"],
  ["sr", "Serbian"], ["sl", "Slovenian"], ["et", "Estonian"], ["lv", "Latvian"],
  ["lt", "Lithuanian"], ["is", "Icelandic"], ["cy", "Welsh"], ["ga", "Irish"],
  ["sq", "Albanian"], ["mk", "Macedonian"], ["ka", "Georgian"], ["az", "Azerbaijani"],
  ["kk", "Kazakh"], ["uz", "Uzbek"], ["mn", "Mongolian"], ["ne", "Nepali"],
  ["si", "Sinhala"], ["km", "Khmer"], ["lo", "Lao"], ["my", "Burmese"],
  ["am", "Amharic"], ["yo", "Yoruba"], ["zu", "Zulu"], ["tl", "Tagalog"],
];

export const LANGUAGE_CODES = new Set(LANGUAGES.map(([code]) => code));
export function normalizeServerUrl(raw) {
  const text = String(raw == null ? "" : raw).trim();
  if (!text) return { error: "Enter the Myna server address, for example http://127.0.0.1:8000" };
  let candidate = text;
  const scheme = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(candidate);
  if (!scheme) {
    candidate = "http://" + candidate;
  } else {
    const name = scheme[1].toLowerCase();
    const rest = candidate.slice(scheme[0].length);
    if (name !== "http" && name !== "https" && !/^\d/.test(rest)) {
      return { error: "The server address must start with http:// or https://." };
    }
    if (/^\d/.test(rest)) candidate = "http://" + candidate;
  }
  let url;
  try {
    url = new URL(candidate);
  } catch {
    return { error: "That doesn't look like a web address. Try something like http://127.0.0.1:8000" };
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    return { error: "The server address must start with http:// or https://." };
  }
  if (url.username || url.password) {
    return { error: "Leave the username and password out of the server address." };
  }
  if (url.search || url.hash) {
    return { error: "Leave the ?query and #fragment off the server address." };
  }
  return { url: url.origin + url.pathname.replace(/\/+$/, ""), origin: url.origin };
}

export function permissionPatternFor(serverUrl) {
  const checked = normalizeServerUrl(serverUrl);
  return (checked.origin || "http://127.0.0.1:8000") + "/*";
}

export const TOKEN_PATTERN = /^myna_[A-Za-z0-9_-]{20,200}$/;

export function validateToken(raw) {
  const token = String(raw == null ? "" : raw).trim();
  if (!token) return { ok: false, error: "Paste the personal token from Myna's settings page." };
  if (!token.startsWith("myna_")) return { ok: false, error: "Myna tokens begin with myna_ — copy the whole token." };
  if (!TOKEN_PATTERN.test(token)) return { ok: false, error: "That token looks cut short. Copy the whole token from Myna's settings page." };
  return { ok: true, token };
}

export function maskToken(token) {
  const value = String(token || "");
  if (!value) return "";
  return "myna_" + "•".repeat(8) + value.slice(-4);
}
export function validateSettings(input = {}) {
  const errors = {};
  const notes = [];
  const settings = { ...DEFAULT_SETTINGS };

  const address = normalizeServerUrl(input.serverUrl === undefined ? settings.serverUrl : input.serverUrl);
  if (address.error) errors.serverUrl = address.error;
  else settings.serverUrl = address.url;

  const model = String(input.model == null ? settings.model : input.model);
  if (!Object.prototype.hasOwnProperty.call(MODELS, model)) {
    errors.model = "Choose one of the two models Myna offers.";
  } else {
    settings.model = model;
  }

  let language = String(input.language == null ? settings.language : input.language).trim().toLowerCase();
  if (!language) language = "auto";
  if (!LANGUAGE_CODES.has(language)) {
    errors.language = "Choose a language from the list, or Detect automatically.";
  } else {
    settings.language = language;
  }

  if (MODELS[settings.model] && MODELS[settings.model].englishOnly) {
    if (settings.language && settings.language !== "en" && settings.language !== "auto") {
      notes.push("distil-large-v3 only transcribes English, so the language is set to English.");
    }
    settings.language = "en";
  }

  const rawSpeakers = input.expectedSpeakers;
  const speakers = rawSpeakers === undefined || rawSpeakers === null || rawSpeakers === ""
    ? 0
    : Number(rawSpeakers);
  if (!Number.isInteger(speakers) || speakers < 0 || speakers > 20) {
    errors.expectedSpeakers = "Expected speakers must be 0 (detect automatically) or 1 to 20.";
  } else {
    settings.expectedSpeakers = speakers;
  }

  return { ok: Object.keys(errors).length === 0, errors, notes, settings };
}

export function isLoopbackHost(hostname) {
  const host = String(hostname || "").toLowerCase();
  return host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]";
}

// Plain http:// to anything but this machine sends the token and the audio in
// clear over the network. Allowed, but the student must be told.
export function insecureServerWarning(serverUrl) {
  const checked = normalizeServerUrl(serverUrl);
  if (!checked.origin) return "";
  let url;
  try {
    url = new URL(checked.origin);
  } catch {
    return "";
  }
  if (url.protocol !== "http:") return "";
  if (isLoopbackHost(url.hostname)) return "";
  return "This address is plain http://, so your token and the audio travel unencrypted over the network. Use https:// or a network you trust.";
}