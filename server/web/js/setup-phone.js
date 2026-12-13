/* Show the current HTTPS address on the certificate setup page. */

const origin = document.getElementById("phone-origin");
if (origin) {
  origin.textContent = window.location.origin;
}