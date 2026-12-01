/* VocApp Web — vanilla JS client for the FastAPI backend (no build step). */
"use strict";

const $ = (id) => document.getElementById(id);

const state = {
  categories: [],
  search: "",
  category: "",
  sort: "id",
  order: "asc",
  limit: 100,
  offset: 0,
  shown: 0,
  editingId: null,
  breakdownWordId: null,
};

let toastTimer = null;
let searchTimer = null;

/* ---------- tiny DOM helpers ---------- */

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 2600);
}

function setHint(text, isError) {
  const hint = $("editorHint");
  hint.textContent = text || "";
  hint.classList.toggle("error", Boolean(isError));
  hint.hidden = !text;
}

/* ---------- API ---------- */

async function api(method, path, body) {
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
    const message = (detail && (detail.message || detail)) || "request failed";
    const error = new Error(String(message));
    error.code = detail && detail.code;
    error.status = resp.status;
    throw error;
  }
  return data;
}

/* ---------- boot / views / theme ---------- */

function showLogin() {
  $("loginView").hidden = false;
  $("appView").hidden = true;
}

function showApp() {
  $("loginView").hidden = true;
  $("appView").hidden = false;
}

function applySavedTheme() {
  const saved = localStorage.getItem("vocapp-theme");
  if (saved) document.documentElement.dataset.theme = saved;
  syncThemeButton();
}

function syncThemeButton() {
  const dark = document.documentElement.dataset.theme !== "light";
  $("themeToggle").textContent = dark ? "☀ အလင်း" : "☾ အမှောင်";
}

async function boot() {
  applySavedTheme();
  try {
    const status = await api("GET", "/api/auth/status");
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

async function startApp() {
  await refreshCategories();
  await refreshStats();
  await loadWords(true);
}

function switchView(name) {
  const library = name === "library";
  $("viewLibrary").hidden = !library;
  $("viewQuiz").hidden = library;
  $("tabLibrary").classList.toggle("active", library);
  $("tabQuiz").classList.toggle("active", !library);
  if (!library) loadQuiz();
}

/* ---------- categories, stats ---------- */

async function refreshCategories() {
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

async function refreshStats() {
  const data = await api("GET", "/api/stats");
  $("wordCount").textContent = "စကားလုံး " + data.total + " လုံး";
}

/* ---------- library list ---------- */

async function loadWords(reset) {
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
  const data = await api("GET", "/api/words?" + params.toString());
  renderWords(data, reset);
  await maybeLoadDictionary(data);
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
    link.addEventListener("click", () => openBreakdown(word.id));
    chineseCell.appendChild(link);
  }
  row.appendChild(chineseCell);

  row.appendChild(el("span", "cat", word.category));

  const myanmarCell = el("div", "myanmar-cell");
  myanmarCell.appendChild(el("span", "mm", word.myanmar));
  row.appendChild(myanmarCell);

  const actions = el("div", "actions");

  const soundBtn = el("button", "btn small" + (word.has_sound ? "" : " has-no-sound"), "🔊");
  soundBtn.type = "button";
  soundBtn.title = word.has_sound ? "အသံနားထောင်" : "အွန်လိုင်းမှ ယူ၍ နားထောင်";
  soundBtn.addEventListener("click", () => playSound(word));
  actions.appendChild(soundBtn);

  const editBtn = el("button", "btn small", "✎");
  editBtn.type = "button";
  editBtn.title = "ပြင်ဆင်";
  editBtn.addEventListener("click", () => startEdit(word));
  actions.appendChild(editBtn);

  const deleteBtn = el("button", "btn small danger", "✕");
  deleteBtn.type = "button";
  deleteBtn.title = "ဖျက်";
  deleteBtn.addEventListener("click", () => deleteWord(word));
  actions.appendChild(deleteBtn);

  row.appendChild(actions);
  return row;
}

async function maybeLoadDictionary(data) {
  const section = $("dictSection");
  const dictRows = $("dictRows");
  if (!state.search || !/[A-Za-z]/.test(state.search) || data.words.length > 0) {
    section.hidden = true;
    return;
  }
  dictRows.textContent = "";
  let results = [];
  try {
    const dict = await api("GET", "/api/dictionary?q=" + encodeURIComponent(state.search));
    results = dict.results;
  } catch (err) {
    results = [];
  }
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

/* ---------- editor CRUD ---------- */

function startEdit(word) {
  state.editingId = word.id;
  $("fEnglish").value = word.english;
  $("fMyanmar").value = word.myanmar;
  $("fChinese").value = word.chinese;
  if (state.categories.includes(word.category)) $("fCategory").value = word.category;
  $("btnSave").textContent = "ပြင်ဆင်သိမ်းမည်";
  $("btnCancelEdit").hidden = false;
  setHint("#" + word.id + " ကို ပြင်ဆင်နေ", false);
  window.scrollTo({ top: 0, behavior: "smooth" });
  $("fEnglish").focus();
}

function cancelEdit() {
  state.editingId = null;
  $("fEnglish").value = "";
  $("fMyanmar").value = "";
  $("fChinese").value = "";
  $("btnSave").textContent = "သိမ်းဆည်းမည်";
  $("btnCancelEdit").hidden = true;
  setHint("", false);
}

async function saveWord() {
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
    await refreshCategories();
    await refreshStats();
    await loadWords(true);
  } catch (err) {
    setHint(err.message || "မသိမ်းနိုင်ပါ — ပြန်စစ်ပါ", true);
  }
}

async function deleteWord(word) {
  if (!window.confirm("“" + word.english + "” စကားလုံးကို ဖျက်မလား?")) return;
  try {
    await api("DELETE", "/api/words/" + word.id);
    toast("ဖျက်ပြီး");
    await refreshCategories();
    await refreshStats();
    await loadWords(true);
  } catch (err) {
    toast(err.message || "မဖျက်နိုင်ပါ");
  }
}

async function runLookup() {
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

/* ---------- audio ---------- */

function playSound(word) {
  const player = $("player");
  player.src = "/api/words/" + word.id + "/audio?fetch=1";
  player.play().catch(() => toast("“" + word.english + "” အသံ မရပါ"));
  toast("“" + word.english + "” အသံ ဖွင့်နေ…");
}

/* ---------- quiz ---------- */

async function loadQuiz() {
  const params = new URLSearchParams({ category: state.category, limit: "10" });
  const data = await api("GET", "/api/quiz?" + params.toString());
  const host = $("quizList");
  host.textContent = "";
  $("quizSubtitle").textContent = state.category
    ? state.category + " အမျိုးအစားမှ ကျပန်း စကားလုံး ၁၀ လုံး"
    : "သင်၏ စုစည်းမှုမှ ကျပန်း စကားလုံး ၁၀ လုံး";
  if (!data.words.length) {
    host.appendChild(el("div", "empty-note mm",
      state.category ? state.category + " တွင် စကားလုံး မရှိသေး — ထည့်သွင်းပါ"
                      : "သင်၏ စုစည်းမှု ဗလာဖြစ်နေသည် — စကားလုံး ထည့်သွင်းပါ"));
    $("quizStatus").textContent = "";
    return;
  }
  data.words.forEach((word, index) => {
    const row = el("div", "quiz-row");
    row.appendChild(el("span", "num", String(index + 1)));
    row.appendChild(el("span", "q-english english", word.english));
    row.appendChild(el("span", "q-cat cat", word.category));
    row.appendChild(el("span", "q-myanmar mm", word.myanmar));
    row.appendChild(el("span", "q-chinese", word.chinese || "—"));
    const actions = el("div", "q-actions");
    if (word.has_sound) {
      const soundBtn = el("button", "btn small", "🔊");
      soundBtn.type = "button";
      soundBtn.addEventListener("click", () => playSound(word));
      actions.appendChild(soundBtn);
    }
    row.appendChild(actions);
    host.appendChild(row);
  });
  $("quizStatus").textContent =
    data.total + " လုံးအနက် ကျပန်း " + data.words.length + " လုံး ပြသနေ";
}

/* ---------- breakdown modal ---------- */

function closeModal() {
  $("modalOverlay").hidden = true;
}

async function openBreakdown(wordId) {
  let data;
  try {
    data = await api("GET", "/api/words/" + wordId + "/breakdown");
  } catch (err) {
    toast("ဤစကားလုံးတွင် ခွဲပြရန် တရုတ်စာ မရှိပါ");
    return;
  }
  state.breakdownWordId = wordId;
  $("bdTitle").textContent = data.chinese;
  $("bdWordMeaning").textContent =
    data.word_myanmar ? "စာလုံးတစ်ခုလုံး — " + data.word_myanmar : "";
  $("bdWholeToggle").checked = data.mode === "whole";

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
  if (source === "tombstone") return el("span", "chip", "အဓိပ္ပာယ်မရို");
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

  // Single characters can be curated from here, exactly like the GUI dialog.
  if (charRow.hanzi.length <= 1) {
    const editBtn = el("button", "btn small", "✎ အဓိပ္ပာယ် ပြင်");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => {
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

/* ---------- event wiring ---------- */

function bindEvents() {
  $("loginCard").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    $("loginError").hidden = true;
    try {
      await api("POST", "/api/auth/login", { password: $("loginPassword").value });
      $("loginPassword").value = "";
      showApp();
      await startApp();
    } catch (err) {
      const box = $("loginError");
      box.textContent = "စကားဝှက် မှားနေသည် — ပြန်ရိုက်ပါ";
      box.hidden = false;
    }
  });

  $("tabLibrary").addEventListener("click", () => switchView("library"));
  $("tabQuiz").addEventListener("click", () => switchView("quiz"));

  $("themeToggle").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme !== "light";
    const next = dark ? "light" : "black";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("vocapp-theme", next);
    syncThemeButton();
  });

  $("btnSave").addEventListener("click", saveWord);
  $("btnCancelEdit").addEventListener("click", cancelEdit);
  $("btnLookup").addEventListener("click", runLookup);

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

  $("btnQuizRefresh").addEventListener("click", loadQuiz);

  $("bdClose").addEventListener("click", closeModal);
  $("modalOverlay").addEventListener("click", (evt) => {
    if (evt.target === $("modalOverlay")) closeModal();
  });
  $("bdWholeToggle").addEventListener("change", async (evt) => {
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

boot();
