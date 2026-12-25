/* Signing in and out. The form opens over a page that needs an account; the
 * home page and the anonymous game review work without one. */
(function () {
  "use strict";

  const { api } = window.ChessMax;
  const el = (id) => document.getElementById(id);
  const overlay = el("auth-overlay");
  const password = el("auth-password");
  const confirm = el("auth-confirm");
  const errorBox = el("auth-error");
  const submit = el("auth-submit");
  let registering = false;

  function setError(text) {
    errorBox.textContent = text;
    errorBox.classList.toggle("hidden", !text);
  }

  function setMode(register) {
    registering = register;
    el("auth-subtitle").textContent = register ? "Create your account" : "Sign in to your account";
    submit.textContent = register ? "Sign up" : "Log in";
    el("auth-toggle-text").textContent = register ? "Already have an account?" : "No account?";
    el("auth-toggle-btn").textContent = register ? "Log in" : "Create one";
    password.autocomplete = register ? "new-password" : "current-password";
    confirm.classList.toggle("hidden", !register);
    el("auth-confirm-label").classList.toggle("hidden", !register);
    setError("");
  }

  window.ChessMax.setSignInShown = (shown) => {
    const opening = shown && overlay.classList.contains("hidden");
    overlay.classList.toggle("hidden", !shown);
    if (opening) el("auth-email").focus();
  };

  el("auth-toggle-btn").addEventListener("click", () => setMode(!registering));
  el("login-btn").addEventListener("click", () => window.ChessMax.setSignInShown(true));
  /** Reminders name opponents, so they stop on a browser that signs out. */
  async function forgetDevice() {
    const worker = await navigator.serviceWorker?.getRegistration();
    const device = await worker?.pushManager?.getSubscription();
    if (!device) return;
    await api("/api/reminders/devices/forget", { method: "POST", body: { endpoint: device.endpoint } });
    await device.unsubscribe();
  }

  el("logout-btn").addEventListener("click", async () => {
    await forgetDevice().catch(() => {});
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    window.location.assign("/");
  });
  // On a page that is open to everyone the form can simply be closed.
  overlay.querySelector("a[href='/']").addEventListener("click", () => window.ChessMax.setSignInShown(false));

  el("auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const email = el("auth-email").value.trim();
    if (!email || !password.value) { setError("Enter your email and password."); return; }
    if (registering && password.value !== confirm.value) { setError("The passwords do not match."); return; }
    setError("");
    submit.disabled = true;
    try {
      await api(`/api/auth/${registering ? "register" : "login"}`, {
        method: "POST", body: { email, password: password.value },
      });
      window.location.reload();
    } catch (error) {
      setError(error.message);
      submit.disabled = false;
    }
  });

  async function start() {
    const response = await fetch("/api/auth/me").catch(() => null);
    const user = response && response.ok ? await response.json() : null;
    if (!response) {
      el("bootError").textContent = "ChessMax cannot be reached. Check your connection and reload the page.";
      el("bootError").classList.remove("hidden");
    }
    el("shell-user").classList.toggle("hidden", !user);
    el("logout-btn").classList.toggle("hidden", !user);
    el("login-btn").classList.toggle("hidden", Boolean(user));
    if (user) {
      window.ChessMax.user = user;
      el("shell-user").title = user.email || "";
    } else {
      // The very first visitor has no account to log in to.
      const status = await api("/api/auth/status").catch(() => ({ has_accounts: true }));
      setMode(!status.has_accounts);
    }
    return user;
  }

  window.ChessMax.authReady = start();
})();
