/* Per-job consent for Groq overflow, shown only when the server offers it. */

import { apiFetch } from "./api.js";

const LABEL =
  "If the queue is long, I allow sending this audio to Groq for faster transcription";

export async function addOverflowConsent(form) {
  if (!form) {
    return null;
  }
  let status;
  try {
    status = await apiFetch("/api/overflow");
  } catch (error) {
    return null;
  }
  if (!status || status.available !== true) {
    return null;
  }
  const field = document.createElement("div");
  field.className = "field";
  const label = document.createElement("label");
  label.className = "checkbox";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.name = "allow_overflow";
  box.value = "1";
  label.append(box, document.createTextNode(` ${LABEL}`));
  field.append(label);
  const submit = form.querySelector("button[type='submit']");
  if (submit) {
    form.insertBefore(field, submit);
  } else {
    form.append(field);
  }
  return box;
}