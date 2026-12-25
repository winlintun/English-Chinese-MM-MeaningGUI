/* VocApp Web — boot, views, offline banner wiring.

   Module split (no build step, served straight by FastAPI):
     state.js  — shared client state
     api.js    — fetch wrapper (401 → login, 503 offline → banner)
     ui.js     — DOM helpers, toast, theme, offline banner
     list.js   — library rows + dictionary fallback (+ refreshers)
     editor.js — add/edit/delete/lookup form
     quiz.js   — flashcard quiz with focus countdown
     breakdown.js — per-character modal
     app.js    — this file: orchestration only
*/
"use strict";

import { $, toast, applySavedTheme, toggleTheme, markOffline } from "./ui.js";
import { api } from "./api.js";
import { bindEditor } from "./editor.js";
import { bindList, refreshCategories, refreshStats, loadWords } from "./list.js";
import { bindQuiz, loadQuiz, stopTimer } from "./quiz.js";
import { bindBreakdown } from "./breakdown.js";

function showLogin() {
  $("loginView").hidden = false;
  $("appView").hidden = true;
}

function showApp() {
  $("loginView").hidden = true;
  $("appView").hidden = false;
}

/* The health endpoint is public and reports the database mode; when the
   home server is offline the backend serves the read-only fallback. */
async function checkBackendHealth() {
  try {
    const health = await api("GET", "/healthz");
    if (health.db_read_only) markOffline();
  } catch (err) {
    /* The login flow below reports unreachable servers. */
  }
}

async function startApp() {
  await Promise.all([
    refreshCategories(),
    refreshStats(),
    loadWords(true),
  ]);
}

function switchView(name) {
  const library = name === "library";
  $("viewLibrary").hidden = !library;
  $("viewQuiz").hidden = library;
  $("tabLibrary").classList.toggle("active", library);
  $("tabQuiz").classList.toggle("active", !library);
  if (library) {
    stopTimer();           /* leaving the quiz pauses its countdown */
  } else {
    loadQuiz();
  }
}

async function retryConnect() {
  try {
    const health = await api("GET", "/healthz?retry=1");
    if (!health.db_read_only) {
      location.reload();   /* back online — a fresh boot re-enables writes */
      return;
    }
  } catch (err) { /* still offline */ }
  toast("Server မရသေးပါ — နောက်မှ ပြန်စမ်းပါ");
}

async function doLogout() {
  try {
    await api("POST", "/api/auth/logout");
  } catch (err) { /* ignore */ }
  stopTimer();
  showLogin();
}

function bindApp() {
  $("loginCard").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    $("loginError").hidden = true;
    try {
      await api("POST", "/api/auth/login", { password: $("loginPassword").value });
      $("loginPassword").value = "";
      $("btnLogout").hidden = false;
      showApp();
      await startApp();
    } catch (err) {
      const box = $("loginError");
      box.textContent = (err && err.status === 429)
        ? (err.message || "ကြိုးစားမှု များလွန်းနေသည် — ခဏစောင့်ပြီး ပြန်စမ်းပါ")
        : "စကားဝှက် မှားနေသည် — ပြန်ရိုက်ပါ";
      box.hidden = false;
    }
  });

  $("tabLibrary").addEventListener("click", () => switchView("library"));
  $("tabQuiz").addEventListener("click", () => switchView("quiz"));
  $("themeToggle").addEventListener("click", toggleTheme);
  $("btnLogout").addEventListener("click", doLogout);
  $("btnRetryConnect").addEventListener("click", retryConnect);

  bindEditor();
  bindList();
  bindQuiz();
  bindBreakdown();
}

async function boot() {
  applySavedTheme();
  /* Bind everything up front so the login form works before the auth
     check, and post-login interactions never miss a listener. */
  bindApp();
  await checkBackendHealth();
  try {
    const status = await api("GET", "/api/auth/status");
    $("btnLogout").hidden = !status.auth_required;
    if (status.auth_required && !status.authenticated) {
      showLogin();
      return;
    }
  } catch (err) {
    showLogin();
    const box = $("loginError");
    box.textContent = "ဆာဗာနှင့် ချိတ်ဆက်၍မရပါ — နောက်မှ ပြန်စမ်းပါ။";
    box.hidden = false;
    return;
  }
  showApp();
  await startApp();
}

boot();
