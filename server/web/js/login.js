import { apiFetch, ApiError } from "./api.js";

const form = document.getElementById("login-form");
const error = document.getElementById("login-error");
const submit = form.querySelector("button[type='submit']");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  error.hidden = true;
  const data = new FormData(form);
  submit.disabled = true;
  try {
    await apiFetch("/api/login", {
      method: "POST",
      body: {
        username: String(data.get("username") || ""),
        password: String(data.get("password") || ""),
      },
    });
    window.location.assign("/");
  } catch (problem) {
    submit.disabled = false;
    let message = "Could not sign in. Check the server is running and try again.";
    if (problem instanceof ApiError) {
      if (problem.status === 401) {
        message = "That username or password was not right.";
      } else if (problem.status === 429) {
        message = "Too many failed attempts. Wait a little, then try again.";
      } else {
        message = problem.message;
      }
    }
    error.textContent = message;
    error.hidden = false;
  }
});