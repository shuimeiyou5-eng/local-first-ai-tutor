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
- The JSON API does not include expected answers (or accepted
  answers) in its responses to the browser, including error messages.
  Hints are revealed one at a time on request. This includes problems
  the learner added themselves: they can add and delete them, but the
  stored expected answer is not sent back, so there is no edit form
  that could pre-fill it (delete and re-add instead).
- Request bodies are size-limited and must be valid JSON objects.
- Switching problems resets the answer, AI-sharing consent,
  self-evaluation, support checkbox, and hint state, so consent given
  for one problem can never carry over to another.
- Ollama is contacted only when the learner explicitly presses the
  button, only at the configured loopback endpoint (the problem
  prompt is sent to that local endpoint; what that endpoint does
  beyond this app is outside this app's control), and its output is
  labelled a draft. If Ollama is absent, the UI says so instead of
  faking a reply.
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
from .problems import ProblemValidationError, build_user_problem
from .storage import (
    REVIEW_INTERVALS_DAYS,
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
)

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_BODY_BYTES = 65_536
MAX_ANSWER_CHARS = 1_000
TOKEN_HEADER = "X-Tutor-Token"


#: Clear English/Japanese messages for user-problem validation codes.
#: The API returns both; the UI shows the one matching its language.
VALIDATION_MESSAGES: dict[str, tuple[str, str]] = {
    "payload_invalid": (
        "Problem data must be an object.",
        "問題データの形式が正しくありません。",
    ),
    "unknown_field": (
        "Unknown fields were sent.",
        "不明な項目が送信されました。",
    ),
    "prompt_required": (
        "Please enter the problem prompt.",
        "問題文を入力してください。",
    ),
    "prompt_too_long": (
        "The prompt is too long (at most 2000 characters).",
        "問題文が長すぎます（2000文字まで）。",
    ),
    "prompt_invalid": (
        "The prompt contains characters that cannot be used.",
        "問題文に使えない文字が含まれています。",
    ),
    "expected_answer_required": (
        "Please enter the expected answer.",
        "正答を入力してください。",
    ),
    "expected_answer_too_long": (
        "The expected answer is too long (at most 1000 characters).",
        "正答が長すぎます（1000文字まで）。",
    ),
    "expected_answer_invalid": (
        "The expected answer contains characters that cannot be used.",
        "正答に使えない文字が含まれています。",
    ),
    "expected_answer_unparseable": (
        "The expected answer cannot be read as a math expression. "
        "Check the notation (for example x^2-5x+6 or (x-2)(x-3)).",
        "正答を数学の式として読み取れません。記法を確認してください"
        "（例：x^2-5x+6、(x-2)(x-3)）。",
    ),
    "unit_required": (
        "Please enter a unit name.",
        "単元名を入力してください。",
    ),
    "unit_too_long": (
        "The unit name is too long (at most 100 characters).",
        "単元名が長すぎます（100文字まで）。",
    ),
    "unit_invalid": (
        "The unit name contains characters that cannot be used.",
        "単元名に使えない文字が含まれています。",
    ),
    "kind_invalid": (
        "Kind must be math, English, or exact text.",
        "種類は「数学」「英語」「完全一致」のいずれかにしてください。",
    ),
    "required_form_invalid": (
        "Required form must be any, factored, expanded, or value.",
        "求める形は「指定なし」「因数分解」「展開」「数値」の"
        "いずれかにしてください。",
    ),
    "required_form_math_only": (
        "A required answer form applies to math problems only.",
        "求める形を指定できるのは数学の問題だけです。",
    ),
    "case_sensitive_invalid": (
        "Case sensitivity must be true or false.",
        "大文字・小文字の区別の指定が正しくありません。",
    ),
    "case_sensitive_english_only": (
        "Case-insensitive grading applies to English problems only.",
        "大文字・小文字を区別しない採点は英語の問題だけです。",
    ),
    "hints_invalid": (
        "Hints must be a list of strings.",
        "ヒントの形式が正しくありません。",
    ),
    "hint_required": (
        "A hint must not be empty.",
        "空のヒントは登録できません。",
    ),
    "hint_too_long": (
        "A hint is too long (at most 500 characters each).",
        "ヒントが長すぎます（1つ500文字まで）。",
    ),
    "hint_invalid": (
        "A hint contains characters that cannot be used.",
        "ヒントに使えない文字が含まれています。",
    ),
    "too_many_hints": (
        "At most 10 hints are allowed.",
        "ヒントは10個までです。",
    ),
    "too_many_problems": (
        "You can add at most 500 problems. Delete one first.",
        "追加できる問題は500問までです。先に1問削除してください。",
    ),
    "sample_cannot_delete": (
        "Bundled sample problems cannot be deleted.",
        "同梱のサンプル問題は削除できません。",
    ),
    "expected_answer_ungradable": (
        "The expected answer cannot be graded as correct (it may be "
        "undefined or too complex to check). Change it to an answer "
        "the checker can verify.",
        "正答を「正解」と判定できません（未定義、または判定には複雑"
        "すぎる可能性があります）。判定できる答えに変えてください。",
    ),
    "expected_answer_form_mismatch": (
        "The expected answer itself is not in the required form. "
        "Change the expected answer or the required form.",
        "正答自体が求める形になっていません。正答か求める形を"
        "変えてください。",
    ),
    "expected_answer_units_unsupported": (
        "Math answers with units (such as '5 cm') are not supported: "
        "the checker reads letters as variables. Register the plain "
        "value as math, or use exact text kind for an answer that "
        "includes a unit.",
        "単位付きの数学の答え（例：5 cm）には対応していません。"
        "判定では文字は変数として読まれます。数値だけを数学として"
        "登録するか、単位を含む答えは「完全一致」で登録してください。",
    ),
    "too_many_accepted_answers": (
        "Too many accepted answers.",
        "許容する答えが多すぎます。",
    ),
    "user_problems_unavailable": (
        "Adding problems is not available in this run.",
        "この実行では問題の追加は使えません。",
    ),
}


#: EN/JA messages per storage error code. Recovery-pending is NOT a
#: permission error and must never be reported as one.
STORAGE_ERROR_MESSAGES: dict[str, tuple[str, str]] = {
    "storage_unavailable": (
        "Local storage could not be read or written, so nothing was "
        "changed. Check the data file and its folder permissions, "
        "then try again.",
        "ローカルの保存先を読み書きできなかったため、変更は行われて"
        "いません。データファイルとフォルダの権限を確認して、もう"
        "一度試してください。",
    ),
    "records_recovery_pending": (
        "Your learning-records file was corrupt and was moved aside "
        "as a backup. Writing and export are paused until you choose "
        "in the banner below: use a restored/fixed records file, or "
        "start fresh (the backup is kept). This is not a permission "
        "error.",
        "学習記録ファイルが破損していたため、バックアップへ退避され"
        "ました。下の案内で「復旧したファイルを使う」か「空の状態"
        "から始める」（バックアップは保持）かを選ぶまで、記録と"
        "エクスポートは止まっています。権限のエラーではありません。",
    ),
    "user_problems_recovery_pending": (
        "Your added-problems file was corrupt and was moved aside as "
        "a backup. Adding and deleting are paused until you choose "
        "in the banner: use a restored/fixed problems file, or start "
        "fresh (the backup is kept). This is not a permission error.",
        "追加した問題のファイルが破損していたため、バックアップへ"
        "退避されました。案内で「復旧したファイルを使う」か「空の"
        "状態から始める」（バックアップは保持）かを選ぶまで、追加"
        "と削除は止まっています。権限のエラーではありません。",
    ),
    "records_load_error": (
        "Your learning-records file could not be read (permission/IO "
        "error, or corrupt and not movable), so recording and export "
        "are paused and the original file is left untouched. Check "
        "permissions, then reload. Do not delete the file.",
        "学習記録ファイルを読み取れなかったため（権限・IOエラー、"
        "または破損して退避不可）、記録とエクスポートを止め、元の"
        "ファイルには触れていません。権限を確認して再読み込みして"
        "ください。ファイルは削除しないでください。",
    ),
    "user_problems_load_error": (
        "Your added-problems file could not be read (permission/IO "
        "error, or corrupt and not movable), so adding and deleting "
        "are paused and the original file is left untouched. Check "
        "permissions, then reload. Do not delete the file.",
        "追加した問題のファイルを読み取れなかったため（権限・IO"
        "エラー、または破損して退避不可）、追加と削除を止め、元の"
        "ファイルには触れていません。権限を確認して再読み込みして"
        "ください。ファイルは削除しないでください。",
    ),
    "recovery_no_restored_file": (
        "No restored file is in place yet. Stop the server, copy "
        "your fixed/backup file into place (see PRIVACY.md), "
        "restart, then choose again — or start fresh.",
        "復旧したファイルがまだ置かれていません。サーバーを止め、"
        "直したファイル／バックアップを所定の場所にコピーして"
        "（PRIVACY.md参照）再起動してから、もう一度選んでください。"
        "または空の状態から始めてください。",
    ),
    "recovery_restored_file_invalid": (
        "The restored file is still not readable as valid data, so "
        "recovery stays pending and nothing was changed. Fix the "
        "file, or start fresh (the corrupt backup is kept).",
        "復旧したファイルがまだ正しいデータとして読み取れないため、"
        "復旧待ちのままで何も変更されていません。ファイルを直すか、"
        "空の状態から始めてください（破損バックアップは保持）。",
    ),
    "recovery_start_fresh_backup_failed": (
        "The file currently at the data path could not be backed "
        "up, so start-fresh was refused and nothing was changed. "
        "Check the folder permissions, then try again.",
        "所定の場所にあるファイルをバックアップできなかったため、"
        "空の状態から始める操作を止め、何も変更していません。"
        "フォルダの権限を確認して、もう一度試してください。",
    ),
    "recovery_restored_file_unknown": (
        "Whether a restored file is in place could not be "
        "determined (permission/IO error), so recovery stays "
        "pending and nothing was changed. Check the folder "
        "permissions, then choose again.",
        "復旧したファイルが置かれているか確認できませんでした"
        "（権限・IOエラー）。復旧待ちのままで何も変更されて"
        "いません。フォルダの権限を確認して、もう一度選んで"
        "ください。",
    ),
    "recovery_restored_file_not_a_file": (
        "A non-file (for example a folder) sits at the data path. "
        "Move it aside yourself (do not delete it), copy your "
        "fixed/backup file there, then choose again — or start "
        "fresh. Nothing was changed.",
        "所定の場所にファイルではないもの（フォルダなど）があり"
        "ます。自分で退避して（削除しないでください）、直した"
        "ファイル／バックアップをコピーしてから、もう一度選んで"
        "ください。または空の状態から始めてください。何も変更"
        "されていません。",
    ),
    "recovery_start_fresh_interrupted": (
        "Start-fresh was interrupted while writing empty data, so "
        "recovery stays pending. Check the folder permissions, "
        "then choose start-fresh again.",
        "空のデータを書く途中で中断したため、復旧待ちのまま"
        "です。フォルダの権限を確認して、もう一度「空の状態"
        "から始める」を選んでください。",
    ),
    "no_recovery_pending": (
        "No recovery is pending; nothing to resolve.",
        "復旧待ちはありません。解決するものはありません。",
    ),
    "recovery_marker_clear_failed": (
        "Recovery could not be completed because the recovery "
        "marker file could not be removed, so recovery stays "
        "pending. Check the folder permissions, then choose "
        "again. Nothing was treated as resolved.",
        "復旧マーカーのファイルを削除できなかったため、復旧は"
        "完了せず、復旧待ちのままです。フォルダの権限を確認して、"
        "もう一度選んでください。解決済みとしては扱われていません。",
    ),
    "user_problems_unavailable": (
        "Adding problems is not available in this run.",
        "この実行では問題の追加は使えません。",
    ),
}


class TutorApp:
    """Pure application logic behind the HTTP layer (unit-testable)."""

    def __init__(
        self,
        problems: list[Problem],
        store: LearningStore,
        ollama_factory: Optional[Callable[[str], OllamaAdapter]] = None,
        user_problem_store: Optional[UserProblemStore] = None,
    ) -> None:
        if not problems:
            raise ValueError("at least one problem is required")
        self._sample_problems = {p.id: p for p in problems}
        self._user_problem_store = user_problem_store
        self._store = store
        self._ollama_factory = ollama_factory or (
            lambda model: OllamaAdapter(model=model)
        )

    def _user_problems(self) -> list[Problem]:
        if self._user_problem_store is None:
            return []
        return self._user_problem_store.list_problems()

    def _all_problems(self) -> dict[str, Problem]:
        """Bundled samples plus the learner's own problems, merged.

        User ids are ``user-<uuid>`` so they can never shadow a sample.
        The user store is re-read on each call, so problems added or
        deleted (here or by another local process) show up immediately
        in grading, hints, quest, weak units and records alike.
        """
        merged = dict(self._sample_problems)
        for problem in self._user_problems():
            merged.setdefault(problem.id, problem)
        return merged

    def _problem(self, problem_id: object) -> Problem:
        problems = self._all_problems()
        if not isinstance(problem_id, str) or problem_id not in problems:
            raise KeyError(f"unknown problem_id: {problem_id!r}")
        return problems[problem_id]

    @staticmethod
    def _check_answer(answer: object) -> str:
        if not isinstance(answer, str):
            raise ValueError("answer must be a string")
        if len(answer) > MAX_ANSWER_CHARS:
            raise ValueError("answer is too long")
        return answer

    @staticmethod
    def _public_problem(problem: Problem, source: str) -> dict:
        # Never include expected/accepted answers or hint text here.
        return {
            "id": problem.id,
            "unit_id": problem.unit_id,
            "kind": problem.kind,
            "prompt": problem.prompt,
            "required_form": problem.required_form,
            "hints_available": len(problem.hints),
            "source": source,
            "deletable": source == "user",
        }

    def list_problems(self) -> list[dict]:
        """Problem list for the browser. No expected answers, no hints."""
        listed = [
            self._public_problem(p, "sample")
            for p in self._sample_problems.values()
        ]
        listed.extend(
            self._public_problem(p, "user") for p in self._user_problems()
        )
        return listed

    def user_problem_status(self) -> dict:
        if self._user_problem_store is None:
            return {"state": "unavailable", "backup_file": None}
        return self._user_problem_store.status()

    def records_status(self) -> dict:
        return self._store.status()

    def resolve_recovery(self, store: object, action: object) -> dict:
        if action not in ("start_fresh", "use_restored_file"):
            raise ValueError(
                "action must be 'start_fresh' or 'use_restored_file'")
        if store == "records":
            return {"store": "records",
                    **self._store.resolve_recovery(action)}
        if store == "user_problems":
            if self._user_problem_store is None:
                raise StorageUnavailableError(
                    "adding problems is not available in this run",
                    code="user_problems_unavailable",
                )
            return {"store": "user_problems",
                    **self._user_problem_store.resolve_recovery(action)}
        raise ValueError("store must be 'records' or 'user_problems'")

    def add_user_problem(self, payload: object) -> dict:
        """Validate and store one problem the learner added.

        Invalid input raises ProblemValidationError and writes nothing.
        The response is the public view: no expected answer, no hints.
        """
        if self._user_problem_store is None:
            raise ProblemValidationError(
                "user_problems_unavailable",
                "adding problems is not available in this run",
            )
        problem = build_user_problem(payload)
        self._user_problem_store.add(problem)
        return {"problem": self._public_problem(problem, "user")}

    def delete_user_problem(self, problem_id: object) -> dict:
        """Delete one of the learner's own problems (never a sample).

        Learning-record summaries and unit progress for the deleted
        problem are kept as history, but its pending review-schedule
        entries are discarded, and quest/weak-unit/review views only
        show units and problems that still exist -- so a deleted
        problem leaves no phantom due items or quest units.
        """
        if isinstance(problem_id, str) and problem_id in self._sample_problems:
            raise ProblemValidationError(
                "sample_cannot_delete",
                "bundled sample problems cannot be deleted",
            )
        if (
            self._user_problem_store is None
            or not isinstance(problem_id, str)
            or not self._user_problem_store.delete(problem_id)
        ):
            raise KeyError(f"unknown problem_id: {problem_id!r}")
        schedule_discarded = True
        try:
            self._store.discard_reviews(problem_id)
        except (OSError, StorageUnavailableError):
            # Partial success, reported as such: the problem is
            # deleted (do not retry the delete), only the schedule
            # cleanup failed. review()/quest() filter out entries
            # for problems that no longer exist, so no phantom items.
            schedule_discarded = False
        return {
            "deleted": True,
            "id": problem_id,
            "review_schedule_discarded": schedule_discarded,
        }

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
        # The record above is already saved. If scheduling the next
        # review fails, report partial success instead of plain
        # failure, so the learner does not retry and duplicate the
        # record.
        try:
            next_review_days: Optional[int] = self._schedule_next_review(
                problem, result.status)
            review_scheduled = True
        except (OSError, StorageUnavailableError):
            next_review_days = None
            review_scheduled = False
        return {
            "record_saved": True,
            "review_scheduled": review_scheduled,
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
        # Only units that still have at least one problem: a unit
        # whose problems were all deleted keeps its history in the
        # records/export, but must not appear as a quest target.
        unit_ids = {p.unit_id for p in self._all_problems().values()}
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
        existing = self._all_problems()
        existing_units = {p.unit_id for p in existing.values()}
        due = [
            {
                **entry,
                # Prompt excerpt so the item is recognisable and can
                # be opened; never the expected answer.
                "prompt_excerpt": existing[entry["problem_id"]].prompt[:80],
                "source": (
                    "user" if entry["problem_id"].startswith("user-")
                    else "sample"
                ),
            }
            for entry in self._store.due_reviews()
            if entry["problem_id"] in existing
        ]
        upcoming = sum(
            1 for entry in self._store.reviews()
            if entry["problem_id"] in existing
        ) - len(due)
        records_state = self._store.status()["state"]
        user_problems_state = (
            self._user_problem_store.status()["state"]
            if self._user_problem_store is not None else "unavailable")
        return {
            # Distinguish "nothing due" (state ok, empty lists)
            # from "cannot load" (recovery_pending / load_error):
            # an unreadable store must never look like a day with
            # no reviews due.
            "state": records_state,
            "records_state": records_state,
            "user_problems_state": user_problems_state,
            # Available only when BOTH stores loaded: due reviews
            # for added problems are hidden while that file is
            # unreadable, so the list would be incomplete.
            "reviews_available": (
                records_state == "ok"
                and user_problems_state in ("ok", "unavailable")
            ),
            "weak_units": [
                {
                    "unit_id": u.unit_id,
                    "attempts": u.attempts,
                    "correct": u.correct,
                    "mastery": round(u.mastery, 3),
                }
                for u in self._store.weak_units()
                if u.unit_id in existing_units
            ],
            "due_reviews": due,
            "upcoming_review_count": max(upcoming, 0),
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
textarea, input, select { width: 100%; max-width: 100%; min-width: 0;
       margin: .25rem 0; padding: .45rem; font-size: 1rem; }
select { text-overflow: ellipsis; }
label { display: block; min-width: 0; }
input[type="checkbox"] { width: auto; }
pre { white-space: pre-wrap; word-break: break-word; background: #f4f4f4;
      padding: .75rem; border-radius: .5rem; overflow-x: auto; }
.muted { color: #555; font-size: .9em; }
.topbar { display: flex; flex-wrap: wrap; align-items: center;
          justify-content: space-between; gap: .5rem; }
.topbar select { width: auto; max-width: 45vw; }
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
<p class="muted" data-i18n="intro">The server and grading run on this
machine, and your answers stay here by default. Exceptions you trigger
yourself: including an answer in a copy-paste request for an external AI
service, and sending the problem prompt to the configured local Ollama
endpoint. Summary sync is designed but not implemented yet. AI output,
when you ask for it, is a draft.</p>

<section>
<h2 data-i18n="quest_title">Today's quest</h2>
<label><span data-i18n="minutes">Minutes available</span>
<input id="quest-minutes" type="number" value="25" min="1" max="240"></label>
<button id="quest-btn" data-i18n="show_quest">Show quest</button>
<p id="quest-status" role="alert"></p>
<ul id="quest-list"></ul>
<h3 data-i18n="weak_title">Weak units to review</h3>
<p id="review-status" role="alert"></p>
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
<button id="delete-problem-btn" data-i18n="delete_problem" hidden>Delete this problem (added by you)</button>
<p id="delete-problem-status" role="status"></p>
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
<p id="review-schedule-status" role="status"></p>
</section>

<section>
<h2 data-i18n="add_title">Add your own problem</h2>
<p class="muted" data-i18n="add_note">Your problem is stored in a JSON file on this machine (by default data/user_problems.json; only that default location in a repository checkout is gitignored, so a custom path may be tracked or synced by other tools). The expected answer is used for local grading and is not included in responses to the browser, so problems cannot be edited afterwards — delete and re-add to change one. Only add problems you made yourself or are allowed to use; do not paste textbook or exam material without permission.</p>
<p id="user-problems-status" role="alert"></p>
<button id="user-problems-restore-btn" data-i18n="recovery_use_restored" hidden>Use restored/fixed file</button>
<button id="user-problems-fresh-btn" data-i18n="recovery_start_fresh" hidden>Start fresh (keep backup)</button>
<label><span data-i18n="new_prompt">Problem prompt</span>
<textarea id="new-prompt" rows="3" maxlength="2000"></textarea></label>
<label><span data-i18n="new_expected">Expected answer</span>
<input id="new-expected" type="text" autocomplete="off" maxlength="1000"></label>
<label><span data-i18n="new_unit">Unit</span>
<input id="new-unit" type="text" autocomplete="off" maxlength="100"
 data-i18n-placeholder="new_unit_ph" placeholder="e.g. math-quadratic"></label>
<label><span data-i18n="new_kind">Kind</span>
<select id="new-kind">
<option value="math" data-i18n="kind_math">Math (exact equivalence)</option>
<option value="english" data-i18n="kind_english">English (whitespace-tolerant)</option>
<option value="exact" selected data-i18n="kind_exact">Exact text</option>
</select></label>
<label><span data-i18n="new_form">Required form (math only)</span>
<select id="new-required-form">
<option value="any" data-i18n="form_any">Any equivalent form</option>
<option value="factored" data-i18n="form_factored_opt">Factored</option>
<option value="expanded" data-i18n="form_expanded_opt">Expanded</option>
<option value="value" data-i18n="form_value_opt">Plain numeric value</option>
</select></label>
<label><input id="new-case-sensitive" type="checkbox" checked>
<span data-i18n="new_case">Case-sensitive (English only; untick to ignore upper/lower case)</span></label>
<label><span data-i18n="new_hints">Hints (optional, one per line, up to 10)</span>
<textarea id="new-hints" rows="3"></textarea></label>
<button id="add-problem-btn" data-i18n="add_btn">Add problem</button>
<p id="add-problem-status" role="status"></p>
</section>

<section>
<h2 data-i18n="records_title">Your records</h2>
<p class="muted" data-i18n="export_note">Export contains your learning records
(problem/unit ids, timestamps, correctness, hint use) — not your submitted
answers and not the problems you added, but still personal data. Store it
somewhere private and do not publish it. To back up added problems, copy
data/user_problems.json separately (see PRIVACY.md).</p>
<p id="records-status" role="alert"></p>
<button id="records-restore-btn" data-i18n="recovery_use_restored" hidden>Use restored/fixed file</button>
<button id="records-fresh-btn" data-i18n="recovery_start_fresh" hidden>Start fresh (keep backup)</button>
<button id="export-btn" data-i18n="export_btn">Export records (JSON)</button>
<pre id="export-out"></pre>
</section>

<section>
<h2 data-i18n="ai_title">Ask an AI (optional)</h2>
<p class="muted" data-i18n="ai_note">Both options send the problem
prompt text: the copy-paste request contains it (and your answer only if
you tick the box), and asking Ollama sends it to the configured local
Ollama endpoint. Pasting the request into an external AI service sends
whatever it contains, prompt included, to that service.</p>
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
    intro: "The server and grading run on this machine, and your answers stay here by default. Exceptions you trigger yourself: including an answer in a copy-paste request for an external AI service, and sending the problem prompt to the configured local Ollama endpoint. Summary sync is designed but not implemented yet. AI output, when you ask for it, is a draft.",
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
    export_note: "Export contains your learning records (problem/unit ids, timestamps, correctness, hint use) — not your submitted answers and not the problems you added, but still personal data. Store it somewhere private and do not publish it. To back up added problems, copy data/user_problems.json separately (see PRIVACY.md).",
    export_btn: "Export records (JSON)", ai_title: "Ask an AI (optional)",
    ai_note: "Both options send the problem prompt text: the copy-paste request contains it (and your answer only if you tick the box), and asking Ollama sends it to the configured local Ollama endpoint. Pasting the request into an external AI service sends whatever it contains, prompt included, to that service.",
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
    ollama_label: "AI draft — check it yourself",
    delete_problem: "Delete this problem (added by you)",
    delete_confirm: "Delete this problem you added? Your learning records stay, but its review schedule is discarded; re-adding the same problem later does not restore the schedule.",
    deleted: "Problem deleted. Its review schedule was discarded.",
    deleted_schedule_failed: "Problem deleted, but its review schedule could not be cleaned up. Do not delete again; the schedule entry is hidden automatically.",
    open_problem: "Open",
    record_saved_review_failed: "Your answer was recorded, but the next review could not be scheduled. Do not submit again.",
    mine_prefix: "[mine]",
    add_title: "Add your own problem",
    add_note: "Your problem is stored in a JSON file on this machine (by default data/user_problems.json; only that default location in a repository checkout is gitignored, so a custom path may be tracked or synced by other tools). The expected answer is used for local grading and is not included in responses to the browser, so problems cannot be edited afterwards — delete and re-add to change one. Only add problems you made yourself or are allowed to use; do not paste textbook or exam material without permission.",
    new_prompt: "Problem prompt", new_expected: "Expected answer",
    new_unit: "Unit", new_unit_ph: "e.g. math-quadratic",
    new_kind: "Kind", kind_math: "Math (exact equivalence)",
    kind_english: "English (whitespace-tolerant)", kind_exact: "Exact text",
    new_form: "Required form (math only)", form_any: "Any equivalent form",
    form_factored_opt: "Factored", form_expanded_opt: "Expanded",
    form_value_opt: "Plain numeric value",
    new_case: "Case-sensitive (English only; untick to ignore upper/lower case)",
    new_hints: "Hints (optional, one per line, up to 10)",
    add_btn: "Add problem", added: "Problem added. It is selected above.",
    added_refresh_failed: "Problem saved, but the list could not be refreshed. Reload the page to see it.",
    deleted_refresh_failed: "Problem deleted, but the list could not be refreshed. Reload the page.",
    user_problems_recovery_pending: "Your added-problems file was corrupt and was moved aside as a backup ({f}). Adding and deleting are paused, even after restarting, until you choose below: put a restored/fixed user_problems.json in place (stop the server, copy it in, restart; see PRIVACY.md) and choose \u201cUse restored/fixed file\u201d, or start fresh (the backup is kept).",
    user_problems_load_error: "Your added-problems file could not be read (permission/IO error, or corrupt and not movable), so adding and deleting are paused and the original file is left untouched. Check the file and folder permissions, then reload this page. Do not delete the file.",
    records_recovery_pending: "Your learning-records file was corrupt and was moved aside as a backup ({f}). Recording, review scheduling and export are paused, even after restarting, until you choose below: put a restored/fixed learning_records.json in place (stop the server, copy it in, restart; see PRIVACY.md) and choose \u201cUse restored/fixed file\u201d, or start fresh (the backup is kept).",
    records_load_error: "Your learning-records file could not be read (permission/IO error, or corrupt and not movable), so recording and export are paused and the original file is left untouched. Check the file and folder permissions, then reload this page. Do not delete the file.",
    recovery_use_restored: "Use restored/fixed file",
    recovery_start_fresh: "Start fresh (keep backup)",
    recovery_fresh_confirm: "Start with empty data? The corrupt backup file is kept, and any file currently at the data path is backed up first (not destroyed), but the current list/records stay empty until you add new ones. This cannot bring the old data back by itself.",
    recovery_resolved: "Recovery resolved. You can continue.",
    recovery_resolved_candidate: "Recovery resolved. The file that was at the data path was backed up as {f} (not destroyed). You can continue.",
    recovery_resolved_reload_failed: "Recovery resolved, but the page could not be refreshed. Reload the page.",
    recovery_backup_unknown: "backup name unknown (marker unreadable)",
    quest_load_failed: "Could not load today's quest (the list below was cleared so stale items are not shown as current): ",
    review_load_failed: "Could not load weak units / due reviews (the list below was cleared so stale items are not shown as current): ",
    review_scheduled: "Review scheduled.",
    review_none: "No weak units or reviews due right now.",
    review_unavailable_recovery: "Reviews cannot be shown: learning-records recovery is pending (see the records banner below). This does not mean nothing is due.",
    review_unavailable_load_error: "Reviews cannot be shown: the learning-records file could not be loaded (see the records banner below). This does not mean nothing is due.",
    review_unavailable_user_problems_recovery: "Reviews cannot be shown in full: added-problems recovery is pending, so reviews for your added problems are hidden (see the added-problems banner below). This does not mean nothing is due.",
    review_unavailable_user_problems_load_error: "Reviews cannot be shown in full: the added-problems file could not be loaded, so reviews for your added problems are hidden (see the added-problems banner below). This does not mean nothing is due.",
    recovery_heading: "Data recovery needed"
  },
  ja: {
    language: "言語",
    intro: "サーバーと採点はこの端末で動き、答案は既定ではここに留まります。自分で操作した場合の例外として、外部AIサービス向けコピペ依頼文に答えを含めることと、設定されたローカルOllamaの接続先へ問題文を送ることがあります。要約同期は設計のみで未実装です。AIの出力は、頼んだ場合でも下書きです。",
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
    export_note: "エクスポートには学習記録（問題・単元ID、日時、正誤、ヒント使用）が含まれます。提出した答案も、自分で追加した問題も含まれません。個人データなので非公開の場所に保管してください。追加した問題のバックアップは data/user_problems.json を別にコピーしてください（PRIVACY.md参照）。",
    export_btn: "記録をエクスポート（JSON）", ai_title: "AIに聞く（任意）",
    ai_note: "どちらの方法でも問題文が送信されます。コピー＆ペースト用依頼文には問題文が含まれ（答えはチェックを入れた場合のみ）、Ollamaに聞くと設定されたローカルOllamaの接続先へ問題文が送られます。依頼文を外部AIサービスに貼り付けると、問題文を含む内容がそのサービスに送信されます。",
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
    ollama_label: "AIの下書き — 自分で確認してください",
    delete_problem: "この問題を削除する（自分で追加した問題）",
    delete_confirm: "自分で追加したこの問題を削除しますか？学習記録は残りますが、復習予定は破棄されます。後で同じ問題を追加し直しても復習予定は戻りません。",
    deleted: "問題を削除しました。復習予定も破棄されました。",
    deleted_schedule_failed: "問題は削除されましたが、復習予定の整理に失敗しました。もう一度削除しないでください。予定は自動で非表示になります。",
    open_problem: "開く",
    record_saved_review_failed: "答えは記録されましたが、次の復習を予約できませんでした。もう一度提出しないでください。",
    mine_prefix: "［自分の問題］",
    add_title: "自分の問題を追加",
    add_note: "追加した問題は、この端末内のJSONファイル（既定では data/user_problems.json）に保存されます。gitignoreの対象はリポジトリ内のその既定の場所だけなので、カスタムパスではgit管理や同期の対象になる場合があります。正答はローカル採点に使われ、ブラウザへの応答には含まれません。そのため追加後の編集はできません。直したいときは削除して追加し直してください。自分で作った問題や、利用が認められている問題だけを追加し、教科書や試験問題を無断で貼り付けないでください。",
    new_prompt: "問題文", new_expected: "正答",
    new_unit: "単元", new_unit_ph: "例：二次関数",
    new_kind: "種類", kind_math: "数学（正確な同値判定）",
    kind_english: "英語（空白の揺れを吸収）", kind_exact: "完全一致",
    new_form: "求める形（数学のみ）", form_any: "同値ならどの形でも可",
    form_factored_opt: "因数分解した形", form_expanded_opt: "展開した形",
    form_value_opt: "数値",
    new_case: "大文字・小文字を区別する（英語のみ。外すと区別しません）",
    new_hints: "ヒント（任意、1行に1つ、10個まで）",
    add_btn: "問題を追加する", added: "問題を追加しました。上の演習で選択されています。",
    added_refresh_failed: "問題は保存されましたが、一覧を更新できませんでした。ページを再読み込みしてください。",
    deleted_refresh_failed: "問題は削除されましたが、一覧を更新できませんでした。ページを再読み込みしてください。",
    user_problems_recovery_pending: "追加した問題のファイルが破損していたため、バックアップ（{f}）へ退避されました。再起動しても、以下で選ぶまで追加と削除は止まっています。復旧した user_problems.json を所定の場所に置いて（サーバーを止めてコピーし、再起動。PRIVACY.md参照）「復旧したファイルを使う」を選ぶか、空の状態から始めてください（バックアップは保持）。",
    user_problems_load_error: "追加した問題のファイルを読み取れなかったため（権限・IOエラー、または破損して退避不可）、追加と削除を止め、元のファイルには触れていません。ファイルとフォルダの権限を確認して、このページを再読み込みしてください。ファイルは削除しないでください。",
    records_recovery_pending: "学習記録ファイルが破損していたため、バックアップ（{f}）へ退避されました。再起動しても、以下で選ぶまで記録・復習予約・エクスポートは止まっています。復旧した learning_records.json を所定の場所に置いて（サーバーを止めてコピーし、再起動。PRIVACY.md参照）「復旧したファイルを使う」を選ぶか、空の状態から始めてください（バックアップは保持）。",
    records_load_error: "学習記録ファイルを読み取れなかったため（権限・IOエラー、または破損して退避不可）、記録とエクスポートを止め、元のファイルには触れていません。ファイルとフォルダの権限を確認して、このページを再読み込みしてください。ファイルは削除しないでください。",
    recovery_use_restored: "復旧したファイルを使う",
    recovery_start_fresh: "空の状態から始める（バックアップ保持）",
    recovery_fresh_confirm: "空のデータから始めますか？破損バックアップは保持され、所定の場所にファイルがあれば先にバックアップされます（消えません）。ただし古いデータが自動で戻ることはありません。",
    recovery_resolved: "復旧が完了しました。続けられます。",
    recovery_resolved_candidate: "復旧が完了しました。所定の場所にあったファイルは {f} としてバックアップされています（消えていません）。続けられます。",
    recovery_resolved_reload_failed: "復旧は完了しましたが、画面を更新できませんでした。ページを再読み込みしてください。",
    recovery_backup_unknown: "バックアップ名不明（マーカーが読めません）",
    quest_load_failed: "今日のクエストを読み込めませんでした（古い一覧が現在の一覧に見えないよう消しました）: ",
    review_load_failed: "苦手単元・復習予定を読み込めませんでした（古い一覧が現在の一覧に見えないよう消しました）: ",
    review_scheduled: "復習を予約しました。",
    review_none: "今は苦手単元も、時期の来た復習もありません。",
    review_unavailable_recovery: "復習を表示できません。学習記録の復旧待ちです（下の記録の案内を見てください）。復習が無いという意味ではありません。",
    review_unavailable_load_error: "復習を表示できません。学習記録ファイルを読み込めませんでした（下の記録の案内を見てください）。復習が無いという意味ではありません。",
    review_unavailable_user_problems_recovery: "復習を全部は表示できません。追加した問題の復旧待ちのため、追加した問題の復習が隠れています（下の追加した問題の案内を見てください）。復習が無いという意味ではありません。",
    review_unavailable_user_problems_load_error: "復習を全部は表示できません。追加した問題のファイルを読み込めなかったため、追加した問題の復習が隠れています（下の追加した問題の案内を見てください）。復習が無いという意味ではありません。",
    recovery_heading: "データの復旧が必要です"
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
let userProblemsState = {};
let recordsState = {};
function setStatusText(el, key, vars) {
  el.dataset.statusKey = key;
  el.dataset.statusVars = JSON.stringify(vars || {});
  el.textContent = t(key, vars);
}
function renderUserProblemsStatus() {
  const st = userProblemsState;
  const el = $("user-problems-status");
  if (st.state === "recovery_pending" || st.state === "load_error") {
    delete el.dataset.statusKey;
    el.textContent = t("recovery_heading") + ": " + (
      st.state === "recovery_pending"
        ? t("user_problems_recovery_pending", {f: st.backup_file || t("recovery_backup_unknown")})
        : t("user_problems_load_error"));
  } else if (!el.dataset.statusKey) {
    el.textContent = "";
  }
  $("add-problem-btn").disabled =
    st.state === "load_error" || st.state === "recovery_pending";
  $("user-problems-restore-btn").hidden = st.state !== "recovery_pending";
  $("user-problems-fresh-btn").hidden = st.state !== "recovery_pending";
}
function renderRecordsStatus() {
  const st = recordsState;
  const el = $("records-status");
  if (st.state === "recovery_pending" || st.state === "load_error") {
    delete el.dataset.statusKey;
    el.textContent = t("recovery_heading") + ": " + (
      st.state === "recovery_pending"
        ? t("records_recovery_pending", {f: st.backup_file || t("recovery_backup_unknown")})
        : t("records_load_error"));
  } else if (!el.dataset.statusKey) {
    el.textContent = "";
  }
  $("records-restore-btn").hidden = st.state !== "recovery_pending";
  $("records-fresh-btn").hidden = st.state !== "recovery_pending";
}
async function resolveRecovery(store, action, statusEl) {
  if (action === "start_fresh" && !confirm(t("recovery_fresh_confirm"))) return;
  let result;
  try {
    result = await post("/api/recovery/resolve",
                        {store: store, action: action});
  } catch (e) {
    statusEl.textContent = errorText(e);
    return;
  }
  // Reload first, then show the completion message, so the status
  // re-render inside loadProblems cannot overwrite it.
  try {
    await loadProblems();
  } catch (e) {
    setStatusText(statusEl, "recovery_resolved_reload_failed");
    return;
  }
  if (result.candidate_backup_file) {
    setStatusText(statusEl, "recovery_resolved_candidate",
                  {f: result.candidate_backup_file});
  } else {
    setStatusText(statusEl, "recovery_resolved");
  }
  loadQuest().catch(() => {});
}
let hintsShown = 0;
let problemStartedAt = Date.now();

function applyLanguage() {
  document.documentElement.lang = lang;
  $("lang-select").value = lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.dataset.i18n);
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.placeholder = t(el.dataset.i18nPlaceholder);
  });
  showFormNote();
  renderUserProblemsStatus();
  renderRecordsStatus();
  document.querySelectorAll("[data-status-key]").forEach((el) => {
    try {
      el.textContent = t(el.dataset.statusKey,
        JSON.parse(el.dataset.statusVars || "{}"));
    } catch (e) {}
  });
}
$("lang-select").addEventListener("change", () => {
  lang = $("lang-select").value;
  localStorage.setItem("tutor-lang", lang);
  applyLanguage();
  renderProblemOptions($("problem-select").value);
  loadQuest().catch(() => {});
});

async function api(path, options) {
  const opts = options || {};
  opts.headers = Object.assign({}, opts.headers, {"X-Tutor-Token": TOKEN});
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) {
    const err = new Error(data.error || ("HTTP " + res.status));
    err.data = data;
    throw err;
  }
  return data;
}
function errorText(err) {
  if (lang === "ja" && err.data && err.data.error_ja) return err.data.error_ja;
  return err.message;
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
  $("delete-problem-btn").hidden = !(p && p.deletable);
}
function renderProblemOptions(selectedId) {
  const select = $("problem-select");
  select.replaceChildren(...problems.map((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = (p.source === "user" ? t("mine_prefix") + " " : "") +
      p.unit_id + " — " + p.prompt.slice(0, 60);
    return opt;
  }));
  if (selectedId && problems.some((p) => p.id === selectedId)) {
    select.value = selectedId;
  }
}
async function loadProblems(selectedId) {
  const data = await api("/api/problems");
  problems = data.problems;
  userProblemsState = data.user_problems || {};
  recordsState = data.records || {};
  renderUserProblemsStatus();
  renderRecordsStatus();
  renderProblemOptions(selectedId);
  showProblem();
}
async function loadQuest() {
  const minutes = Number($("quest-minutes").value);
  let data;
  try {
    data = await api("/api/quest?minutes=" + encodeURIComponent(minutes));
  } catch (e) {
    // Clear both lists: stale items must not look current.
    $("quest-list").replaceChildren();
    $("review-list").replaceChildren();
    $("quest-status").textContent = t("quest_load_failed") + errorText(e);
    $("review-status").textContent = t("review_load_failed") + errorText(e);
    return;
  }
  $("quest-status").textContent = "";
  $("quest-list").replaceChildren(...data.quest.map((item) => {
    const li = document.createElement("li");
    li.textContent = item.unit_id + " — " + item.minutes + " " + t("min_unit") +
      " (" + t("reason_" + item.reason_code,
               {c: item.correct, a: item.attempts}) + ")";
    return li;
  }));
  let review;
  try {
    review = await api("/api/review");
  } catch (e) {
    $("review-status").textContent = t("review_load_failed") + errorText(e);
    $("review-list").replaceChildren();
    return;
  }
  if (review.state === "recovery_pending") {
    $("review-status").textContent = t("review_unavailable_recovery");
  } else if (review.state === "load_error") {
    $("review-status").textContent = t("review_unavailable_load_error");
  } else if (review.user_problems_state === "recovery_pending") {
    $("review-status").textContent =
      t("review_unavailable_user_problems_recovery");
  } else if (review.user_problems_state === "load_error") {
    $("review-status").textContent =
      t("review_unavailable_user_problems_load_error");
  } else {
    $("review-status").textContent = "";
  }
  const items = review.weak_units.map((u) => {
    const li = document.createElement("li");
    li.textContent = t("weak_item",
      {u: u.unit_id, c: u.correct, a: u.attempts, m: u.mastery});
    return li;
  });
  for (const due of review.due_reviews) {
    const li = document.createElement("li");
    li.textContent = t("review_due",
      {p: due.prompt_excerpt || due.problem_id, u: due.unit_id}) + " ";
    const openBtn = document.createElement("button");
    openBtn.textContent = t("open_problem");
    openBtn.addEventListener("click", () => {
      $("problem-select").value = due.problem_id;
      showProblem();
      $("problem-prompt").scrollIntoView();
    });
    li.appendChild(openBtn);
    items.push(li);
  }
  if (review.upcoming_review_count > 0) {
    const li = document.createElement("li");
    li.textContent = t("upcoming", {n: review.upcoming_review_count});
    items.push(li);
  }
  if (items.length === 0 && review.state === "ok" &&
      (review.user_problems_state === "ok" ||
       review.user_problems_state === "unavailable")) {
    const li = document.createElement("li");
    li.textContent = t("review_none");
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
  let data;
  try {
    data = await post("/api/grade", {problem_id: p.id,
    answer: $("answer").value, hints_used: hintsShown,
    mode: $("mode-select").value,
    duration_seconds: Math.round((Date.now() - problemStartedAt) / 1000),
    self_declared_support: $("support-used").checked,
    self_evaluation: selfEval === "" ? null : Number(selfEval)});
  let text = t(data.status) + " (" +
    (data.verified ? t("verified")
      : data.provisional ? t("provisional") : t("not_verified")) + ")";
  if (data.method === "math_form") text += " " + t("form_mismatch");
  text += data.review_scheduled === false
    ? " " + t("record_saved_review_failed")
    : " " + t("next_review", {n: data.next_review_days});
  $("grade-result").textContent = text;
  loadQuest().catch(() => {});
  } catch (e) {
    $("grade-result").textContent = errorText(e);
  }
});
$("review-btn").addEventListener("click", async () => {
  const p = currentProblem();
  try {
    await post("/api/review/schedule", {problem_id: p.id,
      interval_days: Number($("review-interval").value)});
    $("review-schedule-status").textContent = t("review_scheduled");
    loadQuest().catch(() => {});
  } catch (e) {
    $("review-schedule-status").textContent = errorText(e);
  }
});
$("records-restore-btn").addEventListener("click", () =>
  resolveRecovery("records", "use_restored_file", $("records-status")));
$("records-fresh-btn").addEventListener("click", () =>
  resolveRecovery("records", "start_fresh", $("records-status")));
$("user-problems-restore-btn").addEventListener("click", () =>
  resolveRecovery("user_problems", "use_restored_file",
    $("user-problems-status")));
$("user-problems-fresh-btn").addEventListener("click", () =>
  resolveRecovery("user_problems", "start_fresh",
    $("user-problems-status")));
$("export-btn").addEventListener("click", async () => {
  try {
    const data = await api("/api/export");
    $("export-out").textContent = JSON.stringify(data, null, 2);
  } catch (e) {
    $("export-out").textContent = errorText(e);
  }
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
function syncAddForm() {
  const kind = $("new-kind").value;
  $("new-required-form").disabled = kind !== "math";
  if (kind !== "math") $("new-required-form").value = "any";
  $("new-case-sensitive").disabled = kind !== "english";
  if (kind !== "english") $("new-case-sensitive").checked = true;
}
$("new-kind").addEventListener("change", syncAddForm);
$("add-problem-btn").addEventListener("click", async () => {
  const btn = $("add-problem-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  const status = $("add-problem-status");
  const hints = $("new-hints").value.split("\\n")
    .map((line) => line.trim()).filter((line) => line !== "");
  try {
    const data = await post("/api/problems/user", {
      prompt: $("new-prompt").value,
      expected_answer: $("new-expected").value,
      unit_id: $("new-unit").value,
      kind: $("new-kind").value,
      required_form: $("new-required-form").value,
      case_sensitive: $("new-case-sensitive").checked,
      hints: hints
    });
    $("new-prompt").value = "";
    $("new-expected").value = "";
    $("new-hints").value = "";
    try {
      await loadProblems(data.problem.id);
      setStatusText(status, "added");
    } catch (e) {
      setStatusText(status, "added_refresh_failed");
    }
    loadQuest().catch(() => {});
  } catch (e) {
    delete status.dataset.statusKey;
    status.textContent = errorText(e);
  } finally {
    btn.disabled = userProblemsState.state === "load_error" ||
      userProblemsState.state === "recovery_pending";
  }
});
$("delete-problem-btn").addEventListener("click", async () => {
  const btn = $("delete-problem-btn");
  const p = currentProblem();
  if (!p || !p.deletable || btn.disabled) return;
  if (!confirm(t("delete_confirm"))) return;
  btn.disabled = true;
  const status = $("delete-problem-status");
  try {
    const result = await post("/api/problems/user/delete",
      {problem_id: p.id});
    try {
      await loadProblems();
      setStatusText(status,
        result.review_schedule_discarded === false
          ? "deleted_schedule_failed" : "deleted");
    } catch (e) {
      setStatusText(status, "deleted_refresh_failed");
    }
    loadQuest().catch(() => {});
  } catch (e) {
    delete status.dataset.statusKey;
    status.textContent = errorText(e);
  } finally {
    btn.disabled = false;
  }
});
syncAddForm();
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
    # Compare as bytes: compare_digest rejects non-ASCII str input,
    # and a malformed header must be a clean 403, not a crash.
    if not secrets.compare_digest(
        provided.encode("utf-8", "surrogatepass"), token.encode("utf-8")
    ):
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
                    self._send_json(200, {
                        "problems": app.list_problems(),
                        "user_problems": app.user_problem_status(),
                        "records": app.records_status(),
                    })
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
            except ProblemValidationError as exc:
                self._send_validation_error(exc)
            except StorageUnavailableError as exc:
                self._send_storage_error(exc)
            except OSError:
                self._send_storage_error()
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})

        def _send_storage_error(
            self, exc: Optional[StorageUnavailableError] = None
        ) -> None:
            code = exc.code if exc is not None else "storage_unavailable"
            messages = STORAGE_ERROR_MESSAGES.get(
                code, STORAGE_ERROR_MESSAGES["storage_unavailable"])
            payload = {
                "error": messages[0],
                "error_ja": messages[1],
                "error_code": code,
            }
            candidate = getattr(exc, "candidate_backup_file", None)
            if candidate:
                payload["candidate_backup_file"] = candidate
                payload["error"] += (
                    " The file that was at the data path was "
                    f"backed up as {candidate} (not destroyed).")
                payload["error_ja"] += (
                    f" 所定の場所にあったファイルは {candidate} "
                    "としてバックアップされています"
                    "（消えていません）。")
            self._send_json(503, payload)

        def _send_validation_error(
            self, exc: ProblemValidationError
        ) -> None:
            english, japanese = VALIDATION_MESSAGES.get(
                exc.code, (str(exc), str(exc))
            )
            self._send_json(400, {
                "error": english,
                "error_ja": japanese,
                "error_code": exc.code,
            })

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
                elif parsed.path == "/api/problems/user":
                    result = app.add_user_problem(body)
                elif parsed.path == "/api/recovery/resolve":
                    result = app.resolve_recovery(
                        body.get("store"), body.get("action"))
                elif parsed.path == "/api/problems/user/delete":
                    result = app.delete_user_problem(body.get("problem_id"))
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
            except ProblemValidationError as exc:
                self._send_validation_error(exc)
            except StorageUnavailableError as exc:
                self._send_storage_error(exc)
            except OSError:
                self._send_storage_error()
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
