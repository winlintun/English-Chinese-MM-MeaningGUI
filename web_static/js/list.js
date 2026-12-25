/* VocApp Web — the library view: search, list rows, dictionary fallback,
   plus the shared category/stats refreshers.

   NOTE: this module and editor.js import each other's functions (rows
   open the editor; saving refreshes the list). ES module live bindings
   make that safe: both sides only call the imports at runtime, never
   while the modules are still evaluating. */
"use strict";

import { state } from "./state.js";
import { $, el, playSound } from "./ui.js";
import { api } from "./api.js";
import { startEdit, deleteWord } from "./editor.js";
import { openBreakdown } from "./breakdown.js";

export async function refreshCategories() {
  const data = await api("GET", "/api/categories");
  state.categories = data.categories;
  const editor = $("fCategory");
  const filter = $("filterCategory");
  const keepEditor = editor.value;
  const keepFilter = filter.value;
  editor.textContent = "";
  filter.textContent = "";
  filter.appendChild(el("option", "", "အမျိုးအစား အားလုံး")).value = "";
  state.categories.forEach((cat) => {
    const opt1 = el("option", "", cat);
    opt1.value = cat;
    editor.appendChild(opt1);
    const opt2 = el("option", "", cat);
    opt2.value = cat;
    filter.appendChild(opt2);
  });
  if (state.categories.includes(keepEditor)) editor.value = keepEditor;
  if (state.categories.includes(keepFilter)) filter.value = keepFilter;
}

export async function refreshStats() {
  const data = await api("GET", "/api/stats");
  $("wordCount").textContent = "စကားလုံး " + data.total + " လုံး";
}

export async function refreshLibrary() {
  await refreshCategories();
  await refreshStats();
  await loadWords(true);
}

let wordsRequestToken = 0;
let wordsAbortController = null;

export async function loadWords(reset) {
  const token = ++wordsRequestToken;
  if (wordsAbortController) wordsAbortController.abort();
  const controller = new AbortController();
  wordsAbortController = controller;

  if (reset) {
    state.offset = 0;
    state.shown = 0;
    $("wordList").textContent = "";
  }
  const params = new URLSearchParams({
    search: state.search,
    category: state.category,
    sort: state.sort,
    order: state.order,
    limit: String(state.limit),
    offset: String(state.offset),
  });
  let data;
  try {
    data = await api("GET", "/api/words?" + params.toString(), undefined, {
      signal: controller.signal,
    });
  } catch (err) {
    if (err && err.name === "AbortError") return;
    throw err;
  }
  if (token !== wordsRequestToken) return;
  if (reset) {
    state.shown = 0;
    $("wordList").textContent = "";
  }
  renderWords(data, reset);
  await maybeLoadDictionary(data, token, controller.signal);
}

function renderWords(data, reset) {
  const host = $("wordList");
  if (reset && data.words.length === 0) {
    const message = state.search
      ? "“" + state.search + "” နှင့် ကိုက်ညီသော စကားလုံး မရှိ — အခြား ရှာကြည့်ပါ"
      : "သင်၏ စုစည်းမှု ဗလာဖြစ်နေသည် — အထက်တွင် ပထမ စကားလုံး ထည့်ပါ";
    host.appendChild(el("div", "empty-note mm", message));
  }
  data.words.forEach((word, index) => {
    host.appendChild(buildWordRow(word, state.shown + index + 1));
  });
  state.shown += data.words.length;
  $("btnLoadMore").hidden = state.shown >= data.filtered;
}

function buildWordRow(word, number) {
  const row = el("div", "row");

  const num = el("span", "num", String(number));
  row.appendChild(num);

  const english = el("span", "english", word.english);
  row.appendChild(english);

  const chineseCell = el("div", "chinese-cell");
  if (word.chinese) {
    const link = el("button", "chinese-link", word.chinese);
    link.type = "button";
    link.title = "စာလုံးလိုက် အဓိပ္ပာယ် ကြည့်ရန်";
    /* The breakdown view is a read — allowed while offline. */
    link.addEventListener("click", () => openBreakdown(word.id));
    chineseCell.appendChild(link);
  }
  row.appendChild(chineseCell);

  row.appendChild(el("span", "cat", word.category));

  const myanmarCell = el("div", "myanmar-cell");
  myanmarCell.appendChild(el("span", "mm", word.myanmar));
  row.appendChild(myanmarCell);

  const actions = el("div", "actions");
  /* Rows rendered while offline start with the write buttons disabled;
     .sound keeps its class so markOffline() can spare it. */
  const blocked = state.readOnly;

  const soundBtn = el("button",
    "btn small sound" + (word.has_sound ? "" : " has-no-sound"), "🔊");
  soundBtn.type = "button";
  soundBtn.title = word.has_sound ? "အသံနားထောင်" : "အွန်လိုင်းမှ ယူ၍ နားထောင်";
  soundBtn.addEventListener("click", () => playSound(word));
  actions.appendChild(soundBtn);

  const editBtn = el("button", "btn small", "✎");
  editBtn.type = "button";
  editBtn.title = "ပြင်ဆင်";
  editBtn.disabled = blocked;
  editBtn.addEventListener("click", () => startEdit(word));
  actions.appendChild(editBtn);

  const removeBtn = el("button", "btn small danger", "✕");
  removeBtn.type = "button";
  removeBtn.title = "ဖျက်";
  removeBtn.disabled = blocked;
  removeBtn.addEventListener("click", () => deleteWord(word));
  actions.appendChild(removeBtn);

  row.appendChild(actions);
  return row;
}

async function maybeLoadDictionary(data, token, signal) {
  const section = $("dictSection");
  const dictRows = $("dictRows");
  if (!state.search || !/[A-Za-z]/.test(state.search) || data.words.length > 0) {
    section.hidden = true;
    return;
  }
  dictRows.textContent = "";
  let results = [];
  try {
    const dict = await api(
      "GET",
      "/api/dictionary?q=" + encodeURIComponent(state.search),
      undefined,
      signal ? { signal } : undefined
    );
    results = dict.results;
  } catch (err) {
    if (err && err.name === "AbortError") return;
    results = [];
  }
  if (token !== undefined && token !== wordsRequestToken) return;
  if (!results.length) {
    section.hidden = true;
    return;
  }
  results.forEach((item) => {
    const line = el("div", "dict-row");
    line.appendChild(el("span", "hw", item.headword));
    line.appendChild(el("span", "mm grow", item.definition));
    const addBtn = el("button", "btn small", "ထည့်မည်");
    addBtn.type = "button";
    addBtn.addEventListener("click", () => {
      $("fEnglish").value = item.headword;
      if (!$("fMyanmar").value.trim()) $("fMyanmar").value = item.definition;
      window.scrollTo({ top: 0, behavior: "smooth" });
      $("fEnglish").focus();
    });
    line.appendChild(addBtn);
    dictRows.appendChild(line);
  });
  section.hidden = false;
}

export function bindList() {
  let searchTimer = null;
  $("searchBox").addEventListener("input", (evt) => {
    state.search = evt.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadWords(true), 300);
  });
  $("filterCategory").addEventListener("change", (evt) => {
    state.category = evt.target.value;
    loadWords(true);
  });
  $("btnReset").addEventListener("click", () => {
    state.search = "";
    state.category = "";
    $("searchBox").value = "";
    $("filterCategory").value = "";
    loadWords(true);
  });
  $("btnLoadMore").addEventListener("click", () => {
    state.offset += state.limit;
    loadWords(false);
  });
}
