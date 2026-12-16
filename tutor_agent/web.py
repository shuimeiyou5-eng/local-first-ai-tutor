"""A tiny local web UI (standard library only).

Safety rules:

- The server binds to a loopback address only; non-loopback binds are
  refused outright.
- Every request's ``Host`` header must be a loopback host (DNS-rebinding
  defence). API requests additionally require a per-session token
  (``X-Tutor-Token``, embedded in the page, never in a URL), a loopback
  ``Origin``/``Referer`` when those headers are present, and — for POST —
  an ``application/json`` Content-Type. Together these block cross-site
  form posts and other CSRF shapes against the local server.
- The JSON API never sends expected answers (or accepted answers) to the
  browser. Hints are revealed one at a time on request.
- Request bodies are size-limited and must be valid JSON objects.
- Switching problems resets the answer, AI-sharing consent,
  self-evaluation, support checkbox, and hint state, so consent given
  for one problem can never carry over to another.
- Ollama is contacted only when the learner explicitly presses the
  button, only over loopback, and its output is labelled a draft. If
  Ollama is absent, the UI says so instead of faking a reply.
- The UI is available in English and Japanese with a language toggle;
  only the language preference is kept in localStorage.
"""

from __future__ import annotations

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from .core import (
    AttemptSummary,
    CopyPasteAdapter,
    OllamaAdapter,
    OllamaUnavailableError,
    Problem,
    UnitProgress,
    grade,
    plan_quest,
    preview_math,
)
from .storage import REVIEW_INTERVALS_DAYS, LearningStore

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_BODY_BYTES = 16_384
MAX_ANSWER_CHARS = 1_000
TOKEN_HEADER = "X-Tutor-Token"


class TutorApp:
    """Pure application logic behind the HTTP layer (unit-testable)."""

    def __init__(
        self,
        problems: list[Problem],
        store: LearningStore,
        ollama_factory: Optional[Callable[[str], OllamaAdapter]] = None,
    ) -> None:
        if not problems:
            raise ValueError("at least one problem is required")
        self._problems = {p.id: p for p in problems}
        self._store = store
        self._ollama_factory = ollama_factory or (
            lambda model: OllamaAdapter(model=model)
        )

    def _problem(self, problem_id: object) -> Problem:
        if not isinstance(problem_id, str) or problem_id not in self._problems:
            raise KeyError(f"unknown problem_id: {problem_id!r}")
        return self._problems[problem_id]

    @staticmethod
    def _check_answer(answer: object) -> str:
        if not isinstance(answer, str):
            raise ValueError("answer must be a string")
        if len(answer) > MAX_ANSWER_CHARS:
            raise ValueError("answer is too long")
        return answer

    def list_problems(self) -> list[dict]:
        """Problem list for the browser. No expected answers, no hints."""
        return [
            {
                "id": p.id,
                "unit_id": p.unit_id,
                "kind": p.kind,
                "prompt": p.prompt,
                "required_form": p.required_form,
                "hints_available": len(p.hints),
            }
            for p in self._problems.values()
        ]

    def hint(
        self, problem_id: object, index: object, mode: object = "study"
    ) -> dict:
        # Hints exist only in study mode; practice/mock are unaided.
        # Hint content is hidden until requested here, and the learner's
        # hint count is recorded separately from correctness.
        if mode not in ("study", "practice", "mock"):
            raise ValueError("mode must be 'study', 'practice' or 'mock'")
        if mode != "study":
            raise ValueError(f"hints are not available in {mode} mode")
        problem = self._problem(problem_id)
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("hint index must be a non-negative integer")
        if index >= len(problem.hints):
            return {"hint": None, "hints_remaining": 0}
        return {
            "hint": problem.hints[index],
            "hints_remaining": len(problem.hints) - index - 1,
        }

    def preview(self, problem_id: object, answer: object) -> dict:
        """Show how a math answer will be read, before submitting."""
        problem = self._problem(problem_id)
        answer = self._check_answer(answer)
        if problem.kind != "math":
            return {"ok": True, "message": "text answer; no preview needed",
                    "message_code": "text"}
        return preview_math(answer)

    def grade_answer(
        self,
        problem_id: object,
        answer: object,
        hints_used: object = 0,
        mode: object = "practice",
        duration_seconds: object = None,
        self_declared_support: object = False,
        self_evaluation: object = None,
    ) -> dict:
        problem = self._problem(problem_id)
        answer = self._check_answer(answer)
        if isinstance(hints_used, bool) or not isinstance(hints_used, int):
            raise ValueError("hints_used must be an integer")
        if hints_used < 0 or hints_used > len(problem.hints):
            raise ValueError("hints_used is out of range")
        if mode not in ("study", "practice", "mock"):
            raise ValueError("mode must be 'study', 'practice' or 'mock'")
        if mode != "study" and hints_used:
            raise ValueError(f"hints cannot be used in {mode} mode")
        if duration_seconds is not None and (
            isinstance(duration_seconds, bool)
            or not isinstance(duration_seconds, int)
            or duration_seconds < 0
            or duration_seconds > 7 * 24 * 3600
        ):
            raise ValueError("duration_seconds must be a non-negative integer")
        if not isinstance(self_declared_support, bool):
            raise ValueError("self_declared_support must be a bool")
        if isinstance(self_evaluation, bool) or (
            self_evaluation is not None and self_evaluation not in (1, 2, 3)
        ):
            raise ValueError("self_evaluation must be 1, 2 or 3")

        first_attempt = not self._store.has_attempted(problem.id)
        result = grade(problem, answer)
        self._store.record(
            AttemptSummary.from_attempt(
                problem,
                result,
                hints_used=hints_used,
                duration_seconds=duration_seconds,
                mode=mode,
                first_attempt=first_attempt,
                self_declared_support=self_declared_support,
                self_evaluation=self_evaluation,
            )
        )
        next_review_days = self._schedule_next_review(problem, result.status)
        return {
            "status": result.status,
            "verified": result.verified,
            "provisional": result.provisional,
            "form_ok": result.form_ok,
            "method": result.method,
            "reason": result.reason,
            "first_attempt": first_attempt,
            "next_review_days": next_review_days,
        }

    def _schedule_next_review(self, problem: Problem, status: str) -> int:
        """Spaced review: wrong/undecided retries tomorrow; a correct
        answer steps up the 1/3/7/14/30-day ladder."""
        if status != "correct":
            interval = REVIEW_INTERVALS_DAYS[0]
        else:
            last = self._store.last_review_interval(problem.id)
            if last is None:
                interval = REVIEW_INTERVALS_DAYS[1]
            else:
                index = REVIEW_INTERVALS_DAYS.index(last)
                interval = REVIEW_INTERVALS_DAYS[
                    min(index + 1, len(REVIEW_INTERVALS_DAYS) - 1)
                ]
        self._store.schedule_review(problem.id, problem.unit_id, interval)
        return interval

    def schedule_review(
        self, problem_id: object, interval_days: object
    ) -> dict:
        problem = self._problem(problem_id)
        if isinstance(interval_days, bool) or (
            interval_days not in REVIEW_INTERVALS_DAYS
        ):
            raise ValueError(
                f"interval_days must be one of {REVIEW_INTERVALS_DAYS}"
            )
        return self._store.schedule_review(
            problem.id, problem.unit_id, int(interval_days)
        )

    def export_records(self) -> dict:
        return self._store.export_records()

    def _all_unit_progress(self) -> list[UnitProgress]:
        unit_ids = {p.unit_id for p in self._problems.values()}
        unit_ids |= {u.unit_id for u in self._store.unit_progress()}
        return [self._store.progress_for(unit_id) for unit_id in sorted(unit_ids)]

    def quest(self, minutes: object = 25) -> list[dict]:
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValueError("minutes must be an integer")
        if minutes < 0 or minutes > 24 * 60:
            raise ValueError("minutes must be between 0 and 1440")
        return [
            {
                "unit_id": item.unit_id,
                "minutes": item.minutes,
                "reason": item.reason,
                "reason_code": item.reason_code,
                "attempts": item.attempts,
                "correct": item.correct,
            }
            for item in plan_quest(
                self._all_unit_progress(), minutes_budget=minutes
            )
        ]

    def review(self) -> dict:
        """Weak units plus reviews that are due now.

        Future reviews stay hidden until their scheduled time; only
        their count is shown.
        """
        return {
            "weak_units": [
                {
                    "unit_id": u.unit_id,
                    "attempts": u.attempts,
                    "correct": u.correct,
                    "mastery": round(u.mastery, 3),
                }
                for u in self._store.weak_units()
            ],
            "due_reviews": self._store.due_reviews(),
            "upcoming_review_count": self._store.upcoming_review_count(),
        }

    def copy_paste_request(
        self,
        problem_id: object,
        answer: object = None,
        include_answer: object = False,
    ) -> dict:
        problem = self._problem(problem_id)
        if not isinstance(include_answer, bool):
            raise ValueError("include_answer must be a bool")
        if answer is not None:
            answer = self._check_answer(answer)
        text = CopyPasteAdapter().build_request(
            problem, submitted=answer, include_answer=include_answer
        )
        return {"request": text, "includes_answer": include_answer}

    def ollama_explain(self, problem_id: object, model: object,
                       language: object = "en") -> dict:
        """Explicit, learner-triggered local-AI draft explanation."""
        problem = self._problem(problem_id)
        if (
            not isinstance(model, str)
            or not model.strip()
            or len(model) > 100
            or any(ch.isspace() or ord(ch) < 32 for ch in model)
        ):
            raise ValueError("model must be a short model name")
        if language not in ("en", "ja"):
            raise ValueError("language must be 'en' or 'ja'")
        adapter = self._ollama_factory(model.strip())
        prompt = CopyPasteAdapter().build_request(
            problem, language=language  # type: ignore[arg-type]
        )
        try:
            reply = adapter.generate(prompt)
        except OllamaUnavailableError as exc:
            return {
                "available": False,
                "message": (
                    "Local Ollama is unavailable, so no AI draft was "
                    "generated. Check that Ollama is installed and "
                    f"running on this machine, then try again. ({exc})"
                ),
            }
        return {
            "available": True,
            "draft": reply,
            "label": "AI draft — check it yourself",
        }


_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>local-first-ai-tutor</title>
<style>
* { box-sizing: border-box; }
body { font-family: system-ui, sans-serif; margin: 1rem auto; max-width: 44rem;
       padding: 0 1rem; line-height: 1.5; }
section { border: 1px solid #ccc; border-radius: .5rem; padding: 1rem; margin: 1rem 0; }
button { margin: .25rem .25rem .25rem 0; padding: .5rem .9rem; min-height: 2.5rem; }
textarea, input, select { width: 100%; margin: .25rem 0; padding: .45rem; font-size: 1rem; }
input[type="checkbox"] { width: auto; }
pre { white-space: pre-wrap; word-break: break-word; background: #f4f4f4;
      padding: .75rem; border-radius: .5rem; overflow-x: auto; }
.muted { color: #555; font-size: .9em; }
.topbar { display: flex; flex-wrap: wrap; align-items: center;
          justify-content: space-between; gap: .5rem; }
.topbar select { width: auto; }
@media (max-width: 600px) {
  body { margin: .5rem auto; padding: 0 .6rem; }
  section { padding: .8rem; }
  button { width: 100%; margin: .35rem 0; }
  h1 { font-size: 1.35rem; }
}
</style>
</head>
<body>
<div class="topbar">
<h1>local-first-ai-tutor</h1>
<label><span data-i18n="language">Language</span>
<select id="lang-select">
<option value="en">English</option>
<option value="ja">日本語</option>
</select></label>
</div>
<p class="muted" data-i18n="intro">Runs entirely on this machine. Your answers
are graded locally and stay here by default — they leave only if you
explicitly opt in to including one in a copy-paste request for an external
AI service. Summary sync is designed but not implemented yet.
AI output, when you ask for it, is a draft.</p>

<section>
<h2 data-i18n="quest_title">Today's quest</h2>
<label><span data-i18n="minutes">Minutes available</span>
<input id="quest-minutes" type="number" value="25" min="1" max="240"></label>
<button id="quest-btn" data-i18n="show_quest">Show quest</button>
<ul id="quest-list"></ul>
<h3 data-i18n="weak_title">Weak units to review</h3>
<ul id="review-list"></ul>
</section>

<section>
<h2 data-i18n="practice_title">Practice</h2>
<label><span data-i18n="mode">Mode</span>
<select id="mode-select">
<option value="study" data-i18n="mode_study">Study (hints allowed)</option>
<option value="practice" selected data-i18n="mode_practice">Practice (unaided)</option>
<option value="mock" data-i18n="mode_mock">Mock (unaided, timed by you)</option>
</select></label>
<label><span data-i18n="problem">Problem</span>
<select id="problem-select"></select></label>
<p id="problem-prompt"></p>
<p id="form-note" class="muted"></p>
<button id="hint-btn" data-i18n="hint">Show a hint</button>
<ul id="hint-list"></ul>
<label><span data-i18n="answer">Your answer</span>
<input id="answer" type="text" autocomplete="off"></label>
<p id="answer-preview" class="muted"></p>
<label><input id="support-used" type="checkbox">
<span data-i18n="support">I used support (self-declared, recorded separately
from correctness)</span></label>
<label><span data-i18n="self_eval">Self-evaluation (optional)</span>
<select id="self-eval">
<option value="">—</option>
<option value="1" data-i18n="eval1">1: shaky</option>
<option value="2" data-i18n="eval2">2: mostly there</option>
<option value="3" data-i18n="eval3">3: confident</option>
</select></label>
<button id="grade-btn" data-i18n="grade">Grade locally</button>
<p id="grade-result" role="status"></p>
<label><span data-i18n="schedule">Schedule review in</span>
<select id="review-interval">
<option value="1" data-i18n="day1">1 day</option>
<option value="3" data-i18n="day3">3 days</option>
<option value="7" data-i18n="day7">7 days</option>
<option value="14" data-i18n="day14">14 days</option>
<option value="30" data-i18n="day30">30 days</option>
</select></label>
<button id="review-btn" data-i18n="schedule_btn">Schedule review</button>
</section>

<section>
<h2 data-i18n="records_title">Your records</h2>
<p class="muted" data-i18n="export_note">Export contains your learning records
(problem/unit ids, timestamps, correctness, hint use) — not your submitted
answers, but still personal data. Store it somewhere private and do not
publish it.</p>
<button id="export-btn" data-i18n="export_btn">Export records (JSON)</button>
<pre id="export-out"></pre>
</section>

<section>
<h2 data-i18n="ai_title">Ask an AI (optional)</h2>
<p class="muted" data-i18n="ai_note">The copy-paste request does not include
your answer unless you tick the box. Pasting it into an external AI service
sends whatever it contains to that service.</p>
<label><input id="include-answer" type="checkbox">
<span data-i18n="include_answer">Include my answer (sends it to the external
service if pasted)</span></label>
<button id="copy-btn" data-i18n="copy_btn">Build copy-paste request</button>
<pre id="copy-out"></pre>
<label><span data-i18n="ollama_model">Local Ollama model</span>
<input id="ollama-model" type="text" placeholder="e.g. llama3.1"></label>
<button id="ollama-btn" data-i18n="ollama_btn">Ask local Ollama (draft)</button>
<pre id="ollama-out"></pre>
</section>

<script>
"use strict";
const TOKEN = "__TUTOR_TOKEN__";
const STRINGS = {
  en: {
    language: "Language",
    intro: "Runs entirely on this machine. Your answers are graded locally and stay here by default — they leave only if you explicitly opt in to including one in a copy-paste request for an external AI service. Summary sync is designed but not implemented yet. AI output, when you ask for it, is a draft.",
    quest_title: "Today's quest", minutes: "Minutes available",
    show_quest: "Show quest", weak_title: "Weak units to review",
    practice_title: "Practice", mode: "Mode",
    mode_study: "Study (hints allowed)", mode_practice: "Practice (unaided)",
    mode_mock: "Mock (unaided, timed by you)", problem: "Problem",
    hint: "Show a hint", answer: "Your answer",
    support: "I used support (self-declared, recorded separately from correctness)",
    self_eval: "Self-evaluation (optional)",
    eval1: "1: shaky", eval2: "2: mostly there", eval3: "3: confident",
    grade: "Grade locally", schedule: "Schedule review in",
    day1: "1 day", day3: "3 days", day7: "7 days", day14: "14 days",
    day30: "30 days", schedule_btn: "Schedule review",
    records_title: "Your records",
    export_note: "Export contains your learning records (problem/unit ids, timestamps, correctness, hint use) — not your submitted answers, but still personal data. Store it somewhere private and do not publish it.",
    export_btn: "Export records (JSON)", ai_title: "Ask an AI (optional)",
    ai_note: "The copy-paste request does not include your answer unless you tick the box. Pasting it into an external AI service sends whatever it contains to that service.",
    include_answer: "Include my answer (sends it to the external service if pasted)",
    copy_btn: "Build copy-paste request", ollama_model: "Local Ollama model",
    ollama_btn: "Ask local Ollama (draft)",
    form_factored: "Answer in factored form (a product of factors).",
    form_expanded: "Answer in expanded form (a sum of terms).",
    form_value: "Answer with a plain numeric value.",
    no_more_hints: "No more hints.",
    correct: "Correct", incorrect: "Incorrect", undecided: "Undecided",
    verified: "verified", provisional: "provisional — not verified, does not count toward mastery",
    not_verified: "not verified",
    form_mismatch: "Equivalent, but not in the required form.",
    next_review: "Next review in {n} day(s).",
    min_unit: "min", reason_not_started: "not started yet",
    reason_weak_unit: "weak unit ({c}/{a} correct), needs review",
    reason_keep_fresh: "keep it fresh ({c}/{a} correct)",
    review_due: "Review due: {p} ({u})",
    upcoming: "{n} review(s) scheduled for later (hidden until due)",
    weak_item: "{u} — {c}/{a} correct (mastery {m})",
    preview_exact: "Read as the exact value {v}.",
    preview_number: "Read as a number: {v}.",
    preview_undefined: "Read as an expression, but its value is undefined.",
    preview_expression: "Read as an expression in {vars}; it will be compared by exact equivalence where possible.",
    preview_unparseable: "Cannot read this notation yet.",
    ollama_asking: "Asking local Ollama...",
    ollama_unavailable: "Local Ollama is unavailable, so no AI draft was generated. Check that Ollama is installed and running on this machine, then try again.",
    ollama_label: "AI draft — check it yourself"
  },
  ja: {
    language: "言語",
    intro: "すべてこの端末の中で動きます。答案はローカルで採点され、既定ではここに留まります。外に出るのは、外部AIサービス向けコピペ依頼文に自分の答えを含めることを明示的に選んだ場合だけです。要約同期は設計のみで未実装です。AIの出力は、頼んだ場合でも下書きです。",
    quest_title: "今日のクエスト", minutes: "使える時間（分）",
    show_quest: "クエストを表示", weak_title: "復習すべき苦手単元",
    practice_title: "演習", mode: "モード",
    mode_study: "学習（ヒント可）", mode_practice: "演習（自力）",
    mode_mock: "ミニ模試（自力・自分で計時）", problem: "問題",
    hint: "ヒントを見る", answer: "あなたの答え",
    support: "支援を使った（自己申告。正誤とは別に記録されます）",
    self_eval: "自己評価（任意）",
    eval1: "1: 不安", eval2: "2: だいたいできた", eval3: "3: 自信あり",
    grade: "ローカルで採点", schedule: "復習を予約",
    day1: "1日後", day3: "3日後", day7: "7日後", day14: "14日後",
    day30: "30日後", schedule_btn: "復習を予約する",
    records_title: "あなたの記録",
    export_note: "エクスポートには学習記録（問題・単元ID、日時、正誤、ヒント使用）が含まれます。提出した答案は含まれませんが、個人データなので非公開の場所に保管してください。",
    export_btn: "記録をエクスポート（JSON）", ai_title: "AIに聞く（任意）",
    ai_note: "コピー＆ペースト用依頼文には、チェックを入れない限りあなたの答えは含まれません。外部AIサービスに貼り付けると、含まれる内容がそのサービスに送信されます。",
    include_answer: "自分の答えを含める（貼り付けると外部サービスに送信されます）",
    copy_btn: "依頼文を作る", ollama_model: "ローカルOllamaモデル",
    ollama_btn: "ローカルOllamaに聞く（下書き）",
    form_factored: "因数分解した形（因数の積）で答えてください。",
    form_expanded: "展開した形（項の和）で答えてください。",
    form_value: "数値で答えてください。",
    no_more_hints: "ヒントはもうありません。",
    correct: "正解", incorrect: "不正解", undecided: "未判定",
    verified: "検証済み", provisional: "暫定判定（未検証・習熟度には数えません）",
    not_verified: "未検証",
    form_mismatch: "同値ですが、求められた形ではありません。",
    next_review: "次の復習は{n}日後です。",
    min_unit: "分", reason_not_started: "まだ始めていない",
    reason_weak_unit: "苦手単元（{a}問中{c}問正解）。復習が必要",
    reason_keep_fresh: "忘れないよう維持（{a}問中{c}問正解）",
    review_due: "復習の時期です: {p}（{u}）",
    upcoming: "今後の復習が{n}件あります（期日まで非表示）",
    weak_item: "{u} — {a}問中{c}問正解（習熟度 {m}）",
    preview_exact: "正確な値 {v} として読み取ります。",
    preview_number: "数値 {v} として読み取ります。",
    preview_undefined: "式として読み取りますが、値は定義されません。",
    preview_expression: "{vars} の式として読み取り、可能な場合は正確な同値判定で比較します。",
    preview_unparseable: "この記法はまだ読み取れません。",
    ollama_asking: "ローカルOllamaに問い合わせ中…",
    ollama_unavailable: "ローカルOllamaが使えないため、AIの下書きは生成されませんでした。OllamaがこのPCにインストールされ起動しているか確認して、もう一度試してください。",
    ollama_label: "AIの下書き — 自分で確認してください"
  }
};
let lang = localStorage.getItem("tutor-lang") ||
  ((navigator.language || "en").toLowerCase().startsWith("ja") ? "ja" : "en");
if (!STRINGS[lang]) lang = "en";
function t(key, vars) {
  let text = (STRINGS[lang] && STRINGS[lang][key]) || STRINGS.en[key] || key;
  for (const [name, value] of Object.entries(vars || {})) {
    text = text.replace("{" + name + "}", String(value));
  }
  return text;
}
const $ = (id) => document.getElementById(id);
let problems = [];
let hintsShown = 0;
let problemStartedAt = Date.now();

function applyLanguage() {
  document.documentElement.lang = lang;
  $("lang-select").value = lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.dataset.i18n);
  });
  showFormNote();
}
$("lang-select").addEventListener("change", () => {
  lang = $("lang-select").value;
  localStorage.setItem("tutor-lang", lang);
  applyLanguage();
  loadQuest().catch(() => {});
});

async function api(path, options) {
  const opts = options || {};
  opts.headers = Object.assign({}, opts.headers, {"X-Tutor-Token": TOKEN});
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}
function post(path, body) {
  return api(path, {method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify(body)});
}
function currentProblem() {
  return problems.find((p) => p.id === $("problem-select").value);
}
function showFormNote() {
  const p = currentProblem();
  $("form-note").textContent =
    p && p.required_form && p.required_form !== "any"
      ? t("form_" + p.required_form) : "";
}
function resetProblemState() {
  // Consent and per-problem state must never carry across problems.
  $("answer").value = "";
  $("include-answer").checked = false;
  $("support-used").checked = false;
  $("self-eval").value = "";
  $("hint-list").replaceChildren();
  hintsShown = 0;
  problemStartedAt = Date.now();
  $("grade-result").textContent = "";
  $("answer-preview").textContent = "";
  $("copy-out").textContent = "";
  $("ollama-out").textContent = "";
}
function showProblem() {
  const p = currentProblem();
  $("problem-prompt").textContent = p ? p.prompt : "";
  resetProblemState();
  showFormNote();
  $("hint-btn").disabled = $("mode-select").value !== "study";
}
async function loadProblems() {
  problems = (await api("/api/problems")).problems;
  const select = $("problem-select");
  select.replaceChildren(...problems.map((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.unit_id + " — " + p.id;
    return opt;
  }));
  showProblem();
}
async function loadQuest() {
  const minutes = Number($("quest-minutes").value);
  const data = await api("/api/quest?minutes=" + encodeURIComponent(minutes));
  $("quest-list").replaceChildren(...data.quest.map((item) => {
    const li = document.createElement("li");
    li.textContent = item.unit_id + " — " + item.minutes + " " + t("min_unit") +
      " (" + t("reason_" + item.reason_code,
               {c: item.correct, a: item.attempts}) + ")";
    return li;
  }));
  const review = await api("/api/review");
  const items = review.weak_units.map((u) => {
    const li = document.createElement("li");
    li.textContent = t("weak_item",
      {u: u.unit_id, c: u.correct, a: u.attempts, m: u.mastery});
    return li;
  });
  for (const due of review.due_reviews) {
    const li = document.createElement("li");
    li.textContent = t("review_due", {p: due.problem_id, u: due.unit_id});
    items.push(li);
  }
  if (review.upcoming_review_count > 0) {
    const li = document.createElement("li");
    li.textContent = t("upcoming", {n: review.upcoming_review_count});
    items.push(li);
  }
  $("review-list").replaceChildren(...items);
}
$("problem-select").addEventListener("change", showProblem);
$("mode-select").addEventListener("change", showProblem);
let previewTimer = null;
$("answer").addEventListener("input", () => {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    const p = currentProblem();
    if (!p || p.kind !== "math" || !$("answer").value.trim()) {
      $("answer-preview").textContent = "";
      return;
    }
    try {
      const data = await post("/api/preview",
        {problem_id: p.id, answer: $("answer").value});
      if (!data.ok) {
        $("answer-preview").textContent = t("preview_unparseable");
      } else if (data.message_code === "exact_value") {
        $("answer-preview").textContent =
          t("preview_exact", {v: data.exact_value});
      } else if (data.message_code === "expression") {
        $("answer-preview").textContent =
          t("preview_expression", {vars: data.variables.join(", ")});
      } else if (data.message_code === "undefined") {
        $("answer-preview").textContent = t("preview_undefined");
      } else {
        $("answer-preview").textContent =
          t("preview_number", {v: data.value});
      }
    } catch (e) { $("answer-preview").textContent = ""; }
  }, 300);
});
$("quest-btn").addEventListener("click", () => loadQuest().catch((e) => alert(e.message)));
$("hint-btn").addEventListener("click", async () => {
  const p = currentProblem();
  const data = await post("/api/hint", {problem_id: p.id, index: hintsShown,
    mode: $("mode-select").value});
  if (data.hint === null) { alert(t("no_more_hints")); return; }
  const li = document.createElement("li");
  li.textContent = data.hint;
  $("hint-list").appendChild(li);
  hintsShown += 1;
});
$("grade-btn").addEventListener("click", async () => {
  const p = currentProblem();
  const selfEval = $("self-eval").value;
  const data = await post("/api/grade", {problem_id: p.id,
    answer: $("answer").value, hints_used: hintsShown,
    mode: $("mode-select").value,
    duration_seconds: Math.round((Date.now() - problemStartedAt) / 1000),
    self_declared_support: $("support-used").checked,
    self_evaluation: selfEval === "" ? null : Number(selfEval)});
  let text = t(data.status) + " (" +
    (data.verified ? t("verified")
      : data.provisional ? t("provisional") : t("not_verified")) + ")";
  if (data.method === "math_form") text += " " + t("form_mismatch");
  text += " " + t("next_review", {n: data.next_review_days});
  $("grade-result").textContent = text;
  loadQuest().catch(() => {});
});
$("review-btn").addEventListener("click", async () => {
  const p = currentProblem();
  await post("/api/review/schedule", {problem_id: p.id,
    interval_days: Number($("review-interval").value)});
  loadQuest().catch(() => {});
});
$("export-btn").addEventListener("click", async () => {
  const data = await api("/api/export");
  $("export-out").textContent = JSON.stringify(data, null, 2);
});
$("copy-btn").addEventListener("click", async () => {
  const p = currentProblem();
  const data = await post("/api/copy-paste", {problem_id: p.id,
    answer: $("answer").value, include_answer: $("include-answer").checked});
  $("copy-out").textContent = data.request;
});
$("ollama-btn").addEventListener("click", async () => {
  const p = currentProblem();
  $("ollama-out").textContent = t("ollama_asking");
  const data = await post("/api/ollama", {problem_id: p.id,
    model: $("ollama-model").value, language: lang});
  $("ollama-out").textContent = data.available
    ? t("ollama_label") + "\\n\\n" + data.draft : t("ollama_unavailable");
});
applyLanguage();
loadProblems().then(loadQuest).catch((e) => alert(e.message));
</script>
</body>
</html>
"""


class _HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _parse_host_header(value: Optional[str]) -> tuple[str, Optional[int]]:
    if not value or any(ch.isspace() for ch in value):
        raise _HttpError(400, "missing or invalid Host header")
    parsed = urlparse("//" + value)
    try:
        port = parsed.port
    except ValueError:
        raise _HttpError(400, "invalid Host header") from None
    if parsed.hostname is None or parsed.username or parsed.path not in ("", "/"):
        raise _HttpError(400, "invalid Host header")
    return parsed.hostname.lower(), port


def _validate_host(headers, server_port: int) -> None:
    hostname, port = _parse_host_header(headers.get("Host"))
    if hostname not in LOOPBACK_HOSTS:
        raise _HttpError(403, "Host header is not a loopback host")
    if port is not None and port != server_port:
        raise _HttpError(403, "Host header port does not match this server")


def _validate_origin(headers, server_port: int) -> None:
    for name in ("Origin", "Referer"):
        value = headers.get(name)
        if value is None:
            continue
        parsed = urlparse(value)
        try:
            port = parsed.port
        except ValueError:
            raise _HttpError(403, f"invalid {name} header") from None
        hostname = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "http"
            or hostname not in LOOPBACK_HOSTS
            or (port if port is not None else 80) != server_port
        ):
            raise _HttpError(403, f"{name} is not this local server")


def _validate_token(headers, token: str) -> None:
    provided = headers.get(TOKEN_HEADER) or ""
    if not secrets.compare_digest(provided, token):
        raise _HttpError(403, "missing or invalid session token")


def _validate_content_type(headers) -> None:
    value = headers.get("Content-Type")
    if value is None:
        raise _HttpError(415, "Content-Type must be application/json")
    parts = [part.strip() for part in value.split(";")]
    if parts[0].lower() != "application/json":
        raise _HttpError(415, "Content-Type must be application/json")
    for param in parts[1:]:
        if param.lower().startswith("charset=") and (
            param.split("=", 1)[1].strip().strip('"').lower() != "utf-8"
        ):
            raise _HttpError(415, "only UTF-8 JSON is accepted")


def make_handler(
    app: TutorApp, token: Optional[str] = None
) -> type[BaseHTTPRequestHandler]:
    """HTTP handler with CSRF/DNS-rebinding defences.

    ``token`` is the per-session API token; a fresh one is generated
    when not supplied (tests may pass a known token).
    """
    session_token = token or secrets.token_urlsafe(32)
    index_html = _INDEX_HTML.replace("__TUTOR_TOKEN__", session_token)

    class Handler(BaseHTTPRequestHandler):
        server_version = "local-first-ai-tutor"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass  # keep the learner's terminal quiet; never log tokens

        @property
        def _port(self) -> int:
            return int(self.server.server_address[1])

        def _send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict:
            if self.headers.get("Transfer-Encoding") is not None:
                raise _HttpError(400, "chunked request bodies are not accepted")
            length = self.headers.get("Content-Length")
            if length is None:
                raise _HttpError(400, "missing Content-Length")
            try:
                size = int(length)
            except ValueError:
                raise _HttpError(400, "invalid Content-Length") from None
            if size < 0 or size > MAX_BODY_BYTES:
                raise _HttpError(413, "request body too large")
            raw = self.rfile.read(size)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise _HttpError(
                    400, "request body must be valid JSON"
                ) from None
            if not isinstance(data, dict):
                raise _HttpError(400, "request body must be a JSON object")
            return data

        def _validate_api_request(self, *, post: bool) -> None:
            _validate_host(self.headers, self._port)
            _validate_origin(self.headers, self._port)
            _validate_token(self.headers, session_token)
            if post:
                _validate_content_type(self.headers)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            parsed = urlparse(self.path)
            try:
                if parsed.path == "/":
                    _validate_host(self.headers, self._port)
                    body = index_html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header(
                        "Content-Security-Policy",
                        "default-src 'self'; style-src 'unsafe-inline'; "
                        "script-src 'unsafe-inline'; base-uri 'none'; "
                        "form-action 'none'; frame-ancestors 'none'",
                    )
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if not parsed.path.startswith("/api/"):
                    self._send_json(404, {"error": "not found"})
                    return
                self._validate_api_request(post=False)
                if parsed.path == "/api/problems":
                    self._send_json(200, {"problems": app.list_problems()})
                elif parsed.path == "/api/quest":
                    raw = parse_qs(parsed.query).get("minutes", ["25"])[0]
                    try:
                        minutes = int(raw)
                    except ValueError:
                        raise ValueError("minutes must be an integer") from None
                    self._send_json(200, {"quest": app.quest(minutes)})
                elif parsed.path == "/api/review":
                    self._send_json(200, app.review())
                elif parsed.path == "/api/export":
                    self._send_json(200, app.export_records())
                else:
                    self._send_json(404, {"error": "not found"})
            except _HttpError as exc:
                self._send_json(exc.status, {"error": exc.message})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            parsed = urlparse(self.path)
            try:
                if not parsed.path.startswith("/api/"):
                    self._send_json(404, {"error": "not found"})
                    return
                self._validate_api_request(post=True)
                body = self._read_json_body()
                if parsed.path == "/api/grade":
                    result = app.grade_answer(
                        body.get("problem_id"),
                        body.get("answer"),
                        body.get("hints_used", 0),
                        mode=body.get("mode", "practice"),
                        duration_seconds=body.get("duration_seconds"),
                        self_declared_support=body.get(
                            "self_declared_support", False
                        ),
                        self_evaluation=body.get("self_evaluation"),
                    )
                elif parsed.path == "/api/preview":
                    result = app.preview(
                        body.get("problem_id"), body.get("answer")
                    )
                elif parsed.path == "/api/review/schedule":
                    result = app.schedule_review(
                        body.get("problem_id"), body.get("interval_days")
                    )
                elif parsed.path == "/api/hint":
                    result = app.hint(
                        body.get("problem_id"),
                        body.get("index"),
                        mode=body.get("mode", "study"),
                    )
                elif parsed.path == "/api/copy-paste":
                    result = app.copy_paste_request(
                        body.get("problem_id"),
                        body.get("answer"),
                        body.get("include_answer", False),
                    )
                elif parsed.path == "/api/ollama":
                    result = app.ollama_explain(
                        body.get("problem_id"), body.get("model"),
                        language=body.get("language", "en"),
                    )
                else:
                    self._send_json(404, {"error": "not found"})
                    return
                self._send_json(200, result)
            except _HttpError as exc:
                self._send_json(exc.status, {"error": exc.message})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})

        def _method_not_allowed(self) -> None:
            self._send_json(405, {"error": "method not allowed"})

        do_PUT = _method_not_allowed  # noqa: N815 - http.server API
        do_DELETE = _method_not_allowed  # noqa: N815
        do_PATCH = _method_not_allowed  # noqa: N815

    return Handler


def make_server(
    app: TutorApp, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    """Create (but do not start) the HTTP server. Loopback binds only."""
    if host not in LOOPBACK_HOSTS:
        raise ValueError(
            "refusing to bind to a non-loopback address: learner data must "
            "stay on this machine"
        )
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    return ThreadingHTTPServer((host, port), make_handler(app))


def serve(app: TutorApp, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = make_server(app, host=host, port=port)
    bound_host, bound_port = server.server_address[:2]
    print(f"local-first-ai-tutor: http://{bound_host}:{bound_port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
