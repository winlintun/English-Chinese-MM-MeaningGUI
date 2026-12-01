/* VocApp Web — fetch wrapper for the FastAPI backend. */
"use strict";

import { markOffline } from "./ui.js";

export async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(path, opts);
  if (resp.status === 401) {
    showLogin();
    throw new Error("login required");
  }
  let data = {};
  try { data = await resp.json(); } catch (err) { /* non-JSON body */ }
  if (!resp.ok) {
    const detail = data && data.detail;
    /* 503 offline: the backend fell back to the read-only copy — surface
       the banner once and keep the message for the caller's toast. */
    if (detail && detail.code === "offline") markOffline();
    const message = (detail && (detail.message || detail)) || "request failed";
    const error = new Error(String(message));
    error.code = detail && detail.code;
    error.status = resp.status;
    throw error;
  }
  return data;
}

/* The login view is the only other screen besides the app itself. */
function showLogin() {
  document.getElementById("loginView").hidden = false;
  document.getElementById("appView").hidden = true;
}
