/* VocApp Web — the quiz: a flashcard flow with a focus countdown.

   One word shows at a time. Try to recall the meaning before the timer
   runs out (5/10/15 seconds, or off) — then the answer reveals itself
   and "ရှေ့ဆက်မည်" moves to the next word. */
"use strict";

import { state } from "./state.js";
import { $, el, playSound } from "./ui.js";
import { api } from "./api.js";

let quizWords = [];
let quizIndex = 0;
let timerId = null;
let remaining = 0;

export async function loadQuiz() {
  const params = new URLSearchParams({ category: state.category, limit: "10" });
  const data = await api("GET", "/api/quiz?" + params.toString());
  quizWords = data.words;
  quizIndex = 0;
  $("quizSubtitle").textContent = state.category
    ? state.category + " အမျိုးအစားမှ ကျပန်း စကားလုံး ၁၀ လုံး"
    : "သင့် စုစည်းမှုမှ ကျပန်း စကားလုံး ၁၀ လုံး";
  $("quizSummary").hidden = true;
  if (!quizWords.length) {
    stopTimer();
    $("quizCard").hidden = true;
    $("quizStatus").textContent = "";
    $("quizSummaryText").textContent = state.category
      ? state.category + " တွင် စကားလုံး မရှိသေး — ထည့်သွင်းပါ"
      : "သင့် စုစည်းမှု ဗလာဖြစ်နေသည် — စကားလုံး ထည့်သွင်းပါ";
    $("quizSummaryText").classList.add("mm");
    $("btnQuizRefresh").hidden = false;
    $("quizSummary").hidden = false;
    return;
  }
  $("quizStatus").textContent =
    data.total + " လုံးအနက် ကျပန်း " + quizWords.length + " လုံး";
  showQuestion(0);
}

function currentWord() {
  return quizWords[quizIndex];
}

function showQuestion(index) {
  quizIndex = index;
  const word = currentWord();
  $("quizCard").hidden = false;
  $("quizNumber").textContent = String(index + 1);
  $("quizEnglish").textContent = word.english;
  $("quizCategory").textContent = word.category;
  $("quizSound").hidden = !word.has_sound;
  $("quizAnswer").hidden = true;
  $("quizReveal").hidden = false;
  $("quizNext").hidden = true;
  $("quizProgress").textContent = (index + 1) + " / " + quizWords.length;
  startTimer();
}

function startTimer() {
  stopTimer();
  const seconds = Number($("quizTimerSelect").value) || 0;
  const display = $("quizTimer");
  if (!seconds) {
    display.hidden = true;
    return;
  }
  remaining = seconds;
  display.hidden = false;
  display.classList.toggle("low", remaining <= 3);
  display.textContent = String(remaining);
  timerId = setInterval(() => {
    remaining -= 1;
    if (remaining <= 0) {
      display.textContent = "0";
      stopTimer();
      revealAnswer();
      return;
    }
    display.classList.toggle("low", remaining <= 3);
    display.textContent = String(remaining);
  }, 1000);
}

export function stopTimer() {
  if (timerId !== null) {
    clearInterval(timerId);
    timerId = null;
  }
}

export function revealAnswer() {
  const wasRunning = timerId !== null;
  stopTimer();
  const display = $("quizTimer");
  if (!wasRunning) display.hidden = true;  /* answered before time ran out */
  const word = currentWord();
  $("quizMyanmar").textContent = word.myanmar;
  $("quizChinese").textContent = word.chinese || "—";
  $("quizAnswer").hidden = false;
  $("quizReveal").hidden = true;
  const last = quizIndex >= quizWords.length - 1;
  $("quizNext").textContent = last ? "ပြီးစေရန် ✓" : "ရှေ့ဆက်မည် →";
  $("quizNext").hidden = false;
}

function nextQuestion() {
  if (quizIndex >= quizWords.length - 1) {
    finishQuiz();
    return;
  }
  showQuestion(quizIndex + 1);
}

function finishQuiz() {
  stopTimer();
  $("quizCard").hidden = true;
  $("quizSummaryText").textContent =
    quizWords.length + " လုံး လေ့ကျင့်ပြီးပါပြီ။ နောက်ထပ် အသစ် ယူပါ!";
  $("quizSummary").hidden = false;
}

export function bindQuiz() {
  $("quizReveal").addEventListener("click", revealAnswer);
  $("quizNext").addEventListener("click", nextQuestion);
  $("btnQuizRefresh").addEventListener("click", loadQuiz);
  $("quizSound").addEventListener("click", () => playSound(currentWord()));
  /* Changing the pace restarts the current question's countdown (the
     answer must still be hidden for a timer to make sense). */
  $("quizTimerSelect").addEventListener("change", () => {
    if (!$("quizCard").hidden && $("quizAnswer").hidden) startTimer();
  });
}
