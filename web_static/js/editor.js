/* VocApp Web — the add/edit form: CRUD, delete, auto-lookup.

   NOTE: imports refreshLibrary from list.js, which imports startEdit
   back from here — a runtime-only cycle, safe with ES live bindings. */
"use strict";

import { state } from "./state.js";
import { $, toast, setHint, offlineNotice } from "./ui.js";
import { api } from "./api.js";
import { refreshLibrary } from "./list.js";

export function startEdit(word) {
  if (state.readOnly) {
    toast(offlineNotice());
    return;
  }
  state.editingId = word.id;
  $("fEnglish").value = word.english;
  $("fMyanmar").value = word.myanmar;
  $("fChinese").value = word.chinese;
  if (state.categories.includes(word.category)) $("fCategory").value = word.category;
  $("btnSave").textContent = "ပြင်ဆင်သိမ်းမည်";
  $("btnSave").disabled = false;
  $("btnCancelEdit").hidden = false;
  setHint("#" + word.id + " ကို ပြင်ဆင်နေ", false);
  window.scrollTo({ top: 0, behavior: "smooth" });
  $("fEnglish").focus();
}

export function cancelEdit() {
  state.editingId = null;
  $("fEnglish").value = "";
  $("fMyanmar").value = "";
  $("fChinese").value = "";
  $("btnSave").textContent = "သိမ်းဆည်းမည်";
  $("btnCancelEdit").hidden = true;
  setHint("", false);
}

export async function saveWord() {
  if (state.readOnly) {
    toast(offlineNotice());
    return;
  }
  const english = $("fEnglish").value.trim();
  const myanmar = $("fMyanmar").value.trim();
  if (!english || !myanmar) {
    setHint("အင်္ဂလိပ်နှင့် မြန်မာစာလုံး လိုအပ်ပါသည်။", true);
    return;
  }
  const body = {
    english: english,
    myanmar: myanmar,
    chinese: $("fChinese").value.trim(),
    category: $("fCategory").value,
  };
  try {
    if (state.editingId) {
      await api("PUT", "/api/words/" + state.editingId, body);
      toast("#" + state.editingId + " စကားလုံး ပြင်ပြီး");
    } else {
      await api("POST", "/api/words", body);
      toast("“" + english + "” သိမ်းပြီး");
    }
    cancelEdit();
    await refreshLibrary();
  } catch (err) {
    setHint(err.message || "မသိမ်းနိုင်ပါ — ပြန်စစ်ပါ", true);
  }
}

export async function deleteWord(word) {
  if (state.readOnly) {
    toast(offlineNotice());
    return;
  }
  if (!window.confirm("“" + word.english + "” စကားလုံးကို ဖျက်မလား?")) return;
  try {
    await api("DELETE", "/api/words/" + word.id);
    toast("ဖျက်ပြီး");
    await refreshLibrary();
  } catch (err) {
    toast(err.message || "မဖျက်နိုင်ပါ");
  }
}

/* Auto-lookup is a pure read (no DB writes) — works while offline. */
export async function runLookup() {
  const english = $("fEnglish").value.trim();
  if (!english) {
    setHint("အလိုအလျောက် ရှာရန် ပထမ အင်္ဂလိပ်စာလုံး ရိုက်ပါ", true);
    return;
  }
  $("btnLookup").disabled = true;
  setHint("ရှာနေ…", false);
  try {
    const data = await api("POST", "/api/lookup", { english: english });
    const filled = [];
    if (data.myanmar && !$("fMyanmar").value.trim()) {
      $("fMyanmar").value = data.myanmar;
      filled.push("မြန်မာ");
    }
    if (data.chinese && !$("fChinese").value.trim()) {
      $("fChinese").value = data.chinese;
      filled.push("တရုတ်");
    }
    if (filled.length) {
      setHint((data.myanmar_source === "offline" ? "အဘိဓာန်မှ" : "အွန်လိုင်းမှ") +
              " တွေ့ရှိ ✓ " + filled.join(" + "), false);
    } else {
      setHint("ရလဒ်မတွေ့ — ကိုယ်တိုင် ဖြည့်ပါ", true);
    }
  } catch (err) {
    setHint("ရှာ၍မရပါ — ကိုယ်တိုင် ဖြည့်ပါ", true);
  } finally {
    $("btnLookup").disabled = false;
  }
}

export function bindEditor() {
  $("btnSave").addEventListener("click", saveWord);
  $("btnCancelEdit").addEventListener("click", cancelEdit);
  $("btnLookup").addEventListener("click", runLookup);
}
