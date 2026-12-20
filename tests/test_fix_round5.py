"""Fix round 5 regressions: export has no --force, existence-unknown
is load_error (never fresh/no-recovery), marker-clear failure keeps
recovery pending, review empty-vs-unreadable, recovery i18n."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tutor_agent.__main__ import main
from tutor_agent.core import AttemptSummary
from tutor_agent.problems import build_user_problem, load_problems
from tutor_agent.storage import (
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
    recovery_marker_path,
)
from tutor_agent.web import TutorApp, _INDEX_HTML

EMPTY_RECORDS = '{"summaries": [], "units": {}, "reviews": []}'
PAYLOAD = {
    "prompt": "2+2?", "expected_answer": "4", "unit_id": "math",
    "kind": "math", "required_form": "value",
    "case_sensitive": True, "hints": [],
}


def summary() -> AttemptSummary:
    return AttemptSummary(
        attempt_id="a1", problem_id="sample-factor",
        unit_id="math-quadratic", correct=True, hints_used=0,
        attempted_at=datetime.now(timezone.utc).isoformat(),
        status="correct", verified=True,
    )


def lstat_failing_for(target: Path):
    real_lstat = os.lstat

    def fake(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError("stat denied (simulated)")
        return real_lstat(path, *args, **kwargs)

    return fake


def unlink_failing_for(target: Path):
    real_unlink = os.unlink

    def fake(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError("unlink denied (simulated)")
        return real_unlink(path, *args, **kwargs)

    return fake


class ExportNoForceTest(unittest.TestCase):
    def _data(self, tmp):
        data = Path(tmp) / "rec.json"
        data.write_text(EMPTY_RECORDS, encoding="utf-8")
        return data

    def test_force_flag_no_longer_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            out = Path(tmp) / "exp.json"
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    main(["export", "--data", str(data),
                          "--out", str(out), "--force"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertFalse(out.exists())

    def test_existing_target_refused_en_ja_choose_new_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            out = Path(tmp) / "old-export.json"
            out.write_text(json.dumps({
                "warning": "personal", "exported_at": "2026-01-01",
                "summaries": [], "units": {}, "reviews": [],
            }), encoding="utf-8")
            before = out.read_text(encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = main(["export", "--data", str(data),
                           "--out", str(out)])
            self.assertEqual(rc, 2)
            self.assertEqual(out.read_text(encoding="utf-8"), before)
            message = stderr.getvalue()
            self.assertIn("choose a new file name", message)
            self.assertIn("新しいファイル名を選んでください", message)


class ExistenceUnknownTest(unittest.TestCase):
    def test_records_data_path_unknown_is_load_error_not_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text(EMPTY_RECORDS, encoding="utf-8")
            with mock.patch("tutor_agent.storage.os.lstat",
                            lstat_failing_for(path)):
                store = LearningStore(path)
                self.assertEqual(store.status()["state"], "load_error")
                self.assertFalse(store.recovery_pending)
                with self.assertRaises(StorageUnavailableError):
                    store.record(summary())
                with self.assertRaises(StorageUnavailableError):
                    store.export_records()
            self.assertEqual(path.read_text(encoding="utf-8"),
                             EMPTY_RECORDS)

    def test_user_problems_data_path_unknown_is_load_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text('{"version": 1, "problems": []}',
                            encoding="utf-8")
            with mock.patch("tutor_agent.storage.os.lstat",
                            lstat_failing_for(path)):
                store = UserProblemStore(path)
                self.assertEqual(store.status()["state"], "load_error")
                with self.assertRaises(StorageUnavailableError):
                    store.add(build_user_problem(PAYLOAD))
            self.assertIn('"problems": []',
                          path.read_text(encoding="utf-8"))

    def test_marker_path_unknown_is_load_error_not_no_recovery(self):
        for store_cls, name in ((LearningStore, "learning_records.json"),
                                (UserProblemStore, "user_problems.json")):
            with self.subTest(store=store_cls.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / name  # data file absent
                    marker = recovery_marker_path(path)
                    with mock.patch("tutor_agent.storage.os.lstat",
                                    lstat_failing_for(marker)):
                        store = store_cls(path)
                        self.assertEqual(store.status()["state"],
                                         "load_error")
                        self.assertFalse(store.recovery_pending)
                    # Nothing was created as a fresh store.
                    self.assertFalse(path.exists())


class MarkerClearFailureTest(unittest.TestCase):
    def _pending_store(self, tmp, store_cls, name, valid_content):
        path = Path(tmp) / name
        path.write_text("{corrupt", encoding="utf-8")
        store = store_cls(path)
        self.assertTrue(store.recovery_pending)
        return path, store, valid_content

    def test_use_restored_marker_clear_failure_stays_pending(self):
        cases = (
            (LearningStore, "learning_records.json", EMPTY_RECORDS),
            (UserProblemStore, "user_problems.json",
             '{"version": 1, "problems": []}'),
        )
        for store_cls, name, valid in cases:
            with self.subTest(store=store_cls.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    path, store, _ = self._pending_store(
                        tmp, store_cls, name, valid)
                    path.write_text(valid, encoding="utf-8")
                    marker = recovery_marker_path(path)
                    with mock.patch(
                            "tutor_agent.storage.os.unlink",
                            unlink_failing_for(marker)):
                        with self.assertRaises(
                                StorageUnavailableError) as ctx:
                            store.resolve_recovery("use_restored_file")
                    self.assertEqual(ctx.exception.code,
                                     "recovery_marker_clear_failed")
                    self.assertTrue(store.recovery_pending)
                    self.assertTrue(marker.exists())
                    # Retry without the failure resolves cleanly.
                    result = store.resolve_recovery("use_restored_file")
                    self.assertEqual(result["state"], "ok")
                    self.assertFalse(marker.exists())

    def test_start_fresh_marker_clear_failure_stays_pending(self):
        cases = (
            (LearningStore, "learning_records.json"),
            (UserProblemStore, "user_problems.json"),
        )
        for store_cls, name in cases:
            with self.subTest(store=store_cls.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    path, store, _ = self._pending_store(
                        tmp, store_cls, name, None)
                    marker = recovery_marker_path(path)
                    with mock.patch(
                            "tutor_agent.storage.os.unlink",
                            unlink_failing_for(marker)):
                        with self.assertRaises(
                                StorageUnavailableError) as ctx:
                            store.resolve_recovery("start_fresh")
                    self.assertEqual(ctx.exception.code,
                                     "recovery_marker_clear_failed")
                    self.assertTrue(store.recovery_pending)
                    self.assertTrue(marker.exists())
                    result = store.resolve_recovery("start_fresh")
                    self.assertEqual(result["state"], "ok")
                    self.assertFalse(marker.exists())


class ReviewEmptyVsUnreadableTest(unittest.TestCase):
    def _app(self, tmp, records_content):
        records = Path(tmp) / "learning_records.json"
        if records_content is not None:
            records.write_text(records_content, encoding="utf-8")
        return TutorApp(
            load_problems(), LearningStore(records),
            user_problem_store=UserProblemStore(
                Path(tmp) / "user_problems.json"))

    def test_ok_empty_review_state_is_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            review = self._app(tmp, EMPTY_RECORDS).review()
            self.assertEqual(review["state"], "ok")
            self.assertTrue(review["reviews_available"])
            self.assertEqual(review["due_reviews"], [])

    def test_recovery_pending_review_is_not_empty_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            review = self._app(tmp, "{corrupt").review()
            self.assertEqual(review["state"], "recovery_pending")
            self.assertEqual(review["records_state"],
                             "recovery_pending")
            self.assertFalse(review["reviews_available"])
            self.assertEqual(review["due_reviews"], [])

    def test_load_error_review_is_not_empty_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp) / "learning_records.json"
            records.mkdir()  # exists but not a file -> load_error
            app = TutorApp(
                load_problems(), LearningStore(records),
                user_problem_store=UserProblemStore(
                    Path(tmp) / "user_problems.json"))
            review = app.review()
            self.assertEqual(review["state"], "load_error")
            self.assertFalse(review["reviews_available"])

    def test_ui_strings_distinguish_and_follow_language(self):
        for needle in (
            "review_none", "review_unavailable_recovery",
            "review_unavailable_load_error", "recovery_heading",
            "データの復旧が必要です",
            "復習が無いという意味ではありません",
            'setStatusText(statusEl, "recovery_resolved")',
            't("recovery_heading")',
            'review.state === "recovery_pending"',
            'review.state === "load_error"',
        ):
            self.assertIn(needle, _INDEX_HTML)


if __name__ == "__main__":
    unittest.main()
