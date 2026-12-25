/* VocApp Web — fetch wrapper for the FastAPI backend. */
"use strict";

import { markOffline } from "./ui.js";

export async function api(method, path, body, extraOpts) {
  const opts = { method, headers: {} };
  if (extraOpts && extraOpts.signal) {
    opts.signal = extraOpts.signal;
  }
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
    let message = "request failed";
    if (Array.isArray(detail)) {
      message = detail.map((item) => (item && item.msg) || String(item)).join("; ");
    } else if (detail && typeof detail === "object") {
      message = detail.message || JSON.stringify(detail);
    } else if (detail) {
      message = String(detail);
    }
    const error = new Error(message);
    error.code = detail && !Array.isArray(detail) ? detail.code : undefined;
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
