/* VocApp Web — tiny DOM helpers, toast, hints, sound, theme, offline banner. */
"use strict";

import { state } from "./state.js";

export const $ = (id) => document.getElementById(id);

let toastTimer = null;

export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 2600);
}

export function setHint(text, isError) {
  const hint = $("editorHint");
  hint.textContent = text || "";
  hint.classList.toggle("error", Boolean(isError));
  hint.hidden = !text;
}

/* Pronunciation plays from the stored MP3; fetching is a read too, so
   sounds keep working in offline read-only mode. */
export function playSound(word) {
  const player = $("player");
  player.src = "/api/words/" + word.id + "/audio?fetch=1";
  player.play().catch(() => toast("“" + word.english + "” အသံ မရပါ"));
  toast("“" + word.english + "” အသံ ဖွင့်နေ…");
}

/* ---------- theme ---------- */

export function applySavedTheme() {
  const saved = localStorage.getItem("vocapp-theme");
  if (saved) document.documentElement.dataset.theme = saved;
  syncThemeButton();
}

export function toggleTheme() {
  const dark = document.documentElement.dataset.theme !== "light";
  const next = dark ? "light" : "black";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("vocapp-theme", next);
  syncThemeButton();
}

export function syncThemeButton() {
  const dark = document.documentElement.dataset.theme !== "light";
  $("themeToggle").textContent = dark ? "☀ အလင်း" : "☾ အမှောင်";
}

/* ---------- offline read-only mode ---------- */

export function markOffline() {
  if (state.readOnly) return;
  state.readOnly = true;
  $("offlineBanner").hidden = false;
  $("btnSave").disabled = true;
  /* Rows already on screen: their write buttons go dark immediately;
     rows rendered later check state.readOnly while building. */
  document.querySelectorAll(".row .actions button").forEach((btn) => {
    if (!btn.classList.contains("sound")) btn.disabled = true;
  });
}

export function offlineNotice() {
  return "Server offline — ဖတ်ရုံသက်သက် (server ပြန်လာမှ ပြင်ဆင်/ဖျက် နိုင်မည်)";
}
