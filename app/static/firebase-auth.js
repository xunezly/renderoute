import { GoogleAuthProvider, signInWithPopup, signInWithRedirect, getRedirectResult } from "https://www.gstatic.com/firebasejs/11.10.0/firebase-auth.js";
import { auth } from "/static/firebase-client.js";

const button = document.getElementById("google-sign-in");
const errorBox = document.getElementById("login-error");
let signingIn = false;

function showError(message) {
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
  button.disabled = false;
  button.querySelector("span").textContent = "Continue with Google";
  signingIn = false;
}

async function establishSession(user) {
  const idToken = await user.getIdToken(true);
  const response = await fetch("/api/auth/firebase", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id_token: idToken }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Unable to create your session.");
  window.location.replace("/dashboard");
}

button.addEventListener("click", async () => {
  if (signingIn) return;
  signingIn = true;
  button.disabled = true;
  button.querySelector("span").textContent = "Connecting to Google…";
  errorBox.classList.add("hidden");
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });
  try {
    const credential = await signInWithPopup(auth, provider);
    await establishSession(credential.user);
  } catch (error) {
    if (error.code === "auth/popup-blocked" || error.code === "auth/operation-not-supported-in-this-environment") {
      await signInWithRedirect(auth, provider);
      return;
    }
    const messages = {
      "auth/popup-closed-by-user": "The Google sign-in window was closed. Please try again.",
      "auth/cancelled-popup-request": "The Google sign-in window was closed. Please try again.",
      "auth/unauthorized-domain": "Add this site's domain to Firebase Authentication's authorized domains.",
      "auth/operation-not-allowed": "Enable Google sign-in in the Firebase Authentication console.",
      "auth/network-request-failed": "Network error. Check your connection and try again.",
    };
    showError(messages[error.code] || error.message || "Google sign-in failed. Please try again.");
  }
});

(async () => {
  try {
    button.disabled = true;
    const result = await getRedirectResult(auth);
    if (result && result.user) {
      await establishSession(result.user);
      return;
    }
    await auth.authStateReady();
    if (auth.currentUser) {
      signingIn = true;
      button.querySelector("span").textContent = "Restoring your session…";
      await establishSession(auth.currentUser);
      return;
    }
    button.disabled = false;
  } catch (error) {
    if (error.code !== "auth/no-auth-event") showError(error.message || "Unable to restore your session.");
    else button.disabled = false;
  }
})();
