(() => {
  "use strict";

  const form = document.getElementById("admin-login-form");
  const errorBox = document.getElementById("login-error");
  const submit = document.getElementById("admin-login-submit");
  const password = document.getElementById("password");
  const toggleBtn = document.getElementById("toggle-password");
  const emailInput = document.getElementById("email");

  if (toggleBtn && password) {
    toggleBtn.addEventListener("click", () => {
      const show = password.type === "password";
      password.type = show ? "text" : "password";
      toggleBtn.setAttribute("aria-pressed", String(show));
      const useEl = toggleBtn.querySelector("use");
      if (useEl) {
        useEl.setAttribute("href", `/static/icons.svg#${show ? "eye-off" : "eye"}`);
      }
    });
  }

  if (form) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      errorBox.classList.add("hidden");
      errorBox.textContent = "";
      submit.disabled = true;
      submit.textContent = "Verifying...";
      try {
        const response = await fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: emailInput.value.trim(),
            password: password.value,
          }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data.detail || "Invalid admin credentials.");
        }
        window.location.replace("/admin");
      } catch (error) {
        errorBox.textContent = error.message || "Unable to sign in.";
        errorBox.classList.remove("hidden");
        submit.disabled = false;
        submit.textContent = "Admin sign in";
      }
    });
  }
})();
