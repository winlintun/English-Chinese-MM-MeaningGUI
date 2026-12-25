/* VocApp Web — the per-character breakdown modal (mirrors the GUI dialog). */
"use strict";

import { state } from "./state.js";
import { $, el, toast, offlineNotice } from "./ui.js";
import { api } from "./api.js";

export function closeModal() {
  $("modalOverlay").hidden = true;
}

export async function openBreakdown(wordId) {
  let data;
  try {
    data = await api("GET", "/api/words/" + wordId + "/breakdown");
  } catch (err) {
    toast(err && err.status === 404
      ? "ဤစကားလုံးတွင် ခွဲပြရန် တရုတ်စာ မရှိပါ"
      : (err && err.message) || "အချက်အလက် မယူနိုင်ပါ");
    return;
  }
  state.breakdownWordId = wordId;
  $("bdTitle").textContent = data.chinese;
  $("bdWordMeaning").textContent =
    data.word_myanmar ? "စာလုံးတစ်ခုလုံး — " + data.word_myanmar : "";
  $("bdWholeToggle").checked = data.mode === "whole";
  $("bdWholeToggle").disabled = state.readOnly;

  const host = $("bdCards");
  host.textContent = "";
  const grouped = {};
  data.rows.forEach((r) => {
    (grouped[r.entry_index] = grouped[r.entry_index] || []).push(r);
  });
  data.entries.forEach((entry) => {
    const group = grouped[entry.entry_index];
    if (!group) return;
    host.appendChild(el("div", "entry-label", entry.display));
    group.forEach((charRow) => host.appendChild(buildCharCard(charRow, data)));
  });
  $("modalOverlay").hidden = false;
}

function sourceChip(charRow, data) {
  const source = (data.sources[charRow.hanzi] || "").toLowerCase();
  if (source === "curated") return el("span", "chip curated", "စိစစ်ပြီး");
  if (source === "tombstone") return el("span", "chip", "အဓိပ္ပာယ်မရှိ");
  if (source === "note" && !charRow.myanmar) return el("span", "chip", "မှတ်ချက်");
  return el("span", "chip", "အလိုအလျောက်");
}

function buildCharCard(charRow, data) {
  const card = el("div", "char-card");

  const hanziCell = el("div");
  hanziCell.appendChild(el("div", "hanzi", charRow.hanzi));
  const simplified = data.simplified[charRow.hanzi];
  if (simplified) {
    hanziCell.appendChild(el("div", "simplified", "簡 " + simplified));
  }
  card.appendChild(hanziCell);

  const info = el("div");
  info.appendChild(el("div", "pinyin", charRow.pinyin || "—"));
  const gloss = el("div", "gloss");
  gloss.appendChild(el("span", "english-gloss", charRow.english || "—"));
  gloss.appendChild(sourceChip(charRow, data));
  info.appendChild(gloss);
  info.appendChild(el("div", "mm", charRow.myanmar || "—"));
  if (charRow.note) info.appendChild(el("div", "note", charRow.note));

  /* Single characters can be curated from here, exactly like the GUI. */
  if (charRow.hanzi.length <= 1) {
    const editBtn = el("button", "btn small", "✎ အဓိပ္ပာယ် ပြင်");
    editBtn.type = "button";
    editBtn.disabled = state.readOnly;
    editBtn.addEventListener("click", () => {
      if (state.readOnly) {
        toast(offlineNotice());
        return;
      }
      const editor = el("div", "gloss-editor");
      const input = el("input", "mm");
      input.value = charRow.myanmar || "";
      input.placeholder = "မြန်မာ အဓိပ္ပာယ် ရေးပါ…";
      const saveBtn = el("button", "btn small accent", "သိမ်းမည်");
      saveBtn.type = "button";
      saveBtn.addEventListener("click", async () => {
        try {
          const result = await api(
            "POST",
            "/api/hanzi/" + encodeURIComponent(charRow.hanzi) + "/gloss",
            { myanmar: input.value.trim() });
          toast(result.persisted ? "သိမ်းပြီး ✓" : result.message);
        } catch (err) {
          toast(err.message || "မသိမ်းနိုင်ပါ");
          return;
        }
        await openBreakdown(state.breakdownWordId);
      });
      editor.appendChild(input);
      editor.appendChild(saveBtn);
      info.appendChild(editor);
      editBtn.hidden = true;
      input.focus();
    });
    info.appendChild(editBtn);
  }
  card.appendChild(info);
  return card;
}

export function bindBreakdown() {
  $("bdClose").addEventListener("click", closeModal);
  $("modalOverlay").addEventListener("click", (evt) => {
    if (evt.target === $("modalOverlay")) closeModal();
  });
  $("bdWholeToggle").addEventListener("change", async (evt) => {
    if (state.readOnly) {
      evt.target.checked = !evt.target.checked;  /* keep the checkbox truthful */
      toast(offlineNotice());
      return;
    }
    const mode = evt.target.checked ? "whole" : "auto";
    try {
      await api("POST",
        "/api/words/" + state.breakdownWordId + "/breakdown_mode", { mode: mode });
      await openBreakdown(state.breakdownWordId);
    } catch (err) {
      toast(err.message || "မပြောင်းနိုင်ပါ");
    }
  });
  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape" && !$("modalOverlay").hidden) closeModal();
  });
}
