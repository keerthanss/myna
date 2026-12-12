import { MynaApi } from "./lib/api.js";
import {
  LANGUAGES,
  MODELS,
  insecureServerWarning,
  maskToken,
  permissionPatternFor,
  validateSettings,
  validateToken,
} from "./lib/settings.js";

const el = (id) => document.getElementById(id);
let storedToken = "";

function fillSelects() {
  const modelSelect = el("model");
  for (const [value, model] of Object.entries(MODELS)) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = model.label;
    modelSelect.append(option);
  }
  const languageSelect = el("language");
  for (const [code, label] of LANGUAGES) {
    const option = document.createElement("option");
    option.value = code;
    option.textContent = label;
    languageSelect.append(option);
  }
  const speakersSelect = el("expectedSpeakers");
  for (let count = 1; count <= 20; count += 1) {
    const option = document.createElement("option");
    option.value = String(count);
    option.textContent = count === 1 ? "1 speaker" : count + " speakers";
    speakersSelect.append(option);
  }
}

function fillForm(settings) {
  el("serverUrl").value = settings.serverUrl;
  el("model").value = settings.model;
  el("language").value = settings.language;
  el("expectedSpeakers").value = String(settings.expectedSpeakers);
  syncLanguage();
  syncServerWarning();
}

function syncServerWarning() {
  const warning = insecureServerWarning(el("serverUrl").value);
  const node = el("serverUrl-warning");
  if (!node) return;
  node.textContent = warning;
  node.hidden = !warning;
}

function syncLanguage() {
  const model = MODELS[el("model").value];
  const englishOnly = Boolean(model && model.englishOnly);
  const language = el("language");
  if (englishOnly) language.value = "en";
  language.disabled = englishOnly;
  el("language-note").hidden = !englishOnly;
}
function collect() {
  return {
    serverUrl: el("serverUrl").value,
    model: el("model").value,
    language: el("language").value,
    expectedSpeakers: el("expectedSpeakers").value,
  };
}

function clearErrors() {
  for (const field of ["serverUrl", "token", "model", "language", "expectedSpeakers"]) {
    const node = el(field + "-error");
    if (node) node.textContent = "";
  }
}

function showErrors(errors) {
  const unplaced = [];
  for (const [field, message] of Object.entries(errors || {})) {
    const node = el(field + "-error");
    if (node) node.textContent = message;
    else unplaced.push(message);
  }
  return unplaced;
}

function setMessage(text, kind) {
  const node = el("message");
  node.textContent = text;
  node.className = "message" + (kind ? " " + kind : "");
}

function inputToken() {
  return el("token").value.trim();
}

async function load() {
  fillSelects();
  const stored = await chrome.storage.local.get({ settings: null, token: "" });
  storedToken = stored.token || "";
  fillForm(validateSettings(stored.settings || {}).settings);
  el("token").placeholder = storedToken ? maskToken(storedToken) : "myna_...";
}
async function onSave(event) {
  event.preventDefault();
  clearErrors();
  const checked = validateSettings(collect());
  const tokenCheck = validateToken(inputToken() || storedToken);
  if (!checked.ok || !tokenCheck.ok) {
    const unplaced = showErrors(checked.errors);
    if (!tokenCheck.ok) {
      const node = el("token-error");
      if (node) node.textContent = tokenCheck.error;
      unplaced.push(tokenCheck.error);
    }
    setMessage(["Check the highlighted fields."].concat(unplaced).join(" "), "error");
    return;
  }

  // Asked before any await, so Chrome still counts this as the click.
  let permission = null;
  try {
    permission = chrome.permissions.request({ origins: [permissionPatternFor(checked.settings.serverUrl)] });
  } catch {
    permission = null;
  }
  let granted = true;
  if (permission) {
    try {
      granted = (await permission) !== false;
    } catch {
      granted = false;
    }
  }
  if (!granted) {
    setMessage("Myna needs permission to talk to " + checked.settings.serverUrl + ". Chrome did not grant it, so nothing was saved.", "error");
    return;
  }

  await chrome.storage.local.set({ settings: checked.settings, token: tokenCheck.token });
  storedToken = tokenCheck.token;
  el("token").value = "";
  el("token").placeholder = maskToken(storedToken);
  syncServerWarning();
  const warning = insecureServerWarning(checked.settings.serverUrl);
  setMessage("Saved." + (checked.notes.length ? " " + checked.notes.join(" ") : "") + (warning ? " " + warning : ""), warning ? "error" : "ok");
}
async function onTest() {
  clearErrors();
  const checked = validateSettings(collect());
  const tokenCheck = validateToken(inputToken() || storedToken);
  if (!checked.ok || !tokenCheck.ok) {
    const unplaced = showErrors(checked.errors);
    if (!tokenCheck.ok) {
      const node = el("token-error");
      if (node) node.textContent = tokenCheck.error;
      unplaced.push(tokenCheck.error);
    }
    setMessage(["Fill the fields in and save first."].concat(unplaced).join(" "), "error");
    return;
  }
  setMessage("Asking the server...");
  const api = new MynaApi({ baseUrl: checked.settings.serverUrl, token: tokenCheck.token });
  try {
    const me = await api.me();
    setMessage("Connected as " + ((me && me.username) || "your account") + ".", "ok");
  } catch (error) {
    const hint = error && error.code === "network" ? " If you just changed the address, press Save first so Chrome grants permission." : "";
    setMessage((error && error.message ? error.message : "Myna couldn't reach the server.") + hint, "error");
  }
}

el("settings").addEventListener("submit", onSave);
el("test").addEventListener("click", onTest);
el("model").addEventListener("change", syncLanguage);
el("serverUrl").addEventListener("input", syncServerWarning);
el("show-token").addEventListener("click", () => {
  const field = el("token");
  const showing = field.type === "text";
  field.type = showing ? "password" : "text";
  el("show-token").textContent = showing ? "Show what I type" : "Hide what I type";
});
el("forget-token").addEventListener("click", async () => {
  if (!confirm("Remove the saved token from this computer?")) return;
  storedToken = "";
  await chrome.storage.local.set({ token: "" });
  el("token").value = "";
  el("token").placeholder = "myna_...";
  setMessage("The saved token was removed.", "ok");
});

void load();
