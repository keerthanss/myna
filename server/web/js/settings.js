import { apiFetch, ApiError } from "./api.js";
import { formatDate, formatDateTime } from "./format.js";
import { clearLocalAudio } from "./local-audio.js";

const usernameNode = document.getElementById("username");
const signOut = document.getElementById("sign-out");
const signOutStatus = document.getElementById("signout-status");
const form = document.getElementById("token-form");
const nameInput = document.getElementById("token-name");
const tokenStatus = document.getElementById("token-status");
const list = document.getElementById("token-list");
const empty = document.getElementById("tokens-empty");
const newToken = document.getElementById("new-token");
const tokenValue = document.getElementById("token-value");
const copyButton = document.getElementById("copy-token");

function setStatus(node, text, isError = false) {
  node.textContent = text || "";
  node.classList.toggle("error", Boolean(isError));
}

async function loadAccount() {
  try {
    const me = await apiFetch("/api/me");
    usernameNode.textContent = me.username;
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return;
    }
    usernameNode.textContent = "unavailable";
  }
}

function renderToken(token) {
  const item = document.createElement("li");
  item.className = "token";
  const name = document.createElement("span");
  name.className = "token-name";
  name.textContent = token.name;
  const meta = document.createElement("span");
  meta.className = "token-meta";
  const parts = [];
  if (token.created_at) {
    parts.push(`created ${formatDate(token.created_at)}`);
  }
  parts.push(
    token.last_used_at
      ? `last used ${formatDateTime(token.last_used_at)}`
      : "never used",
  );
  if (token.revoked_at) {
    parts.push("revoked");
  }
  meta.textContent = parts.join(" · ");
  item.append(name, meta);
  if (!token.revoked_at) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Revoke";
    button.addEventListener("click", () => revokeToken(token));
    item.append(button);
  }
  return item;
}

function renderTokens(tokens) {
  empty.hidden = tokens.length > 0;
  list.replaceChildren(...tokens.map(renderToken));
}

async function loadTokens() {
  try {
    const data = await apiFetch("/api/tokens");
    renderTokens(Array.isArray(data.tokens) ? data.tokens : []);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return;
    }
    setStatus(tokenStatus, "Could not load your tokens.", true);
  }
}
async function revokeToken(token) {
  const sure = window.confirm(
    `Revoke the token “${token.name}”? Anything using it stops working.`,
  );
  if (!sure) {
    return;
  }
  try {
    await apiFetch(`/api/tokens/${encodeURIComponent(String(token.id))}`, {
      method: "DELETE",
    });
    setStatus(tokenStatus, "Token revoked.");
    await loadTokens();
  } catch (error) {
    setStatus(tokenStatus, error.message || "Could not revoke the token.", true);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = nameInput.value.trim();
  if (!name) {
    setStatus(tokenStatus, "Give the token a name first.", true);
    return;
  }
  const submit = form.querySelector("button[type='submit']");
  submit.disabled = true;
  setStatus(tokenStatus, "Creating…");
  try {
    const data = await apiFetch("/api/tokens", {
      method: "POST",
      body: { name },
    });
    tokenValue.textContent = data.token;
    newToken.hidden = false;
    setStatus(tokenStatus, "Token created. Copy it now; it is not shown again.");
    form.reset();
    await loadTokens();
  } catch (error) {
    setStatus(tokenStatus, error.message || "Could not create the token.", true);
  } finally {
    submit.disabled = false;
  }
});

copyButton.addEventListener("click", async () => {
  const text = tokenValue.textContent || "";
  try {
    await navigator.clipboard.writeText(text);
    copyButton.textContent = "Copied";
  } catch (error) {
    const range = document.createRange();
    range.selectNodeContents(tokenValue);
    const selection = window.getSelection();
    if (selection) {
      selection.removeAllRanges();
      selection.addRange(range);
    }
    setStatus(tokenStatus, "Copy the selected token yourself.", true);
  }
});

signOut.addEventListener("click", async () => {
  signOut.disabled = true;
  try {
    await apiFetch("/api/logout", { method: "POST" });
    await clearLocalAudio();
    window.location.assign("/login");
  } catch (error) {
    signOut.disabled = false;
    setStatus(signOutStatus, "Could not sign out. Try again.", true);
  }
});

loadAccount();
loadTokens();