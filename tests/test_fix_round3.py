"""Fix round 3 regressions: recovery-pending persistence, records UI
notification, O_BINARY, export overwrite protection, naive datetimes."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tutor_agent.__main__ import main
from tutor_agent.core import AttemptSummary, Problem
from tutor_agent.problems import build_user_problem
from tutor_agent.storage import (
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
    recovery_marker_path,
)
from tutor_agent.web import STORAGE_ERROR_MESSAGES, TutorApp, _INDEX_HTML

FACTOR = Problem(
    id="sample-factor", unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.", expected_answer="(x-2)(x-3)",
    kind="math", required_form="factored",
)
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


class RecoveryPendingTest(unittest.TestCase):
    def test_records_pending_survives_restart_and_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text("{corrupt", encoding="utf-8")
            first = LearningStore(path)
            self.assertEqual(first.status()["state"], "recovery_pending")
            self.assertTrue(recovery_marker_path(path).is_file())
            # Restart: still blocked, export refused with distinct code.
            second = LearningStore(path)
            self.assertEqual(second.status()["state"], "recovery_pending")
            with self.assertRaises(StorageUnavailableError) as ctx:
                second.export_records()
            self.assertEqual(ctx.exception.code, "records_recovery_pending")
            with self.assertRaises(StorageUnavailableError):
                second.record(summary())
            # Explicit start-fresh clears marker; backup kept.
            backup = second.recovered_backup
            second.resolve_recovery("start_fresh")
            self.assertFalse(recovery_marker_path(path).exists())
            self.assertTrue(backup.is_file())
            third = LearningStore(path)
            self.assertEqual(third.status()["state"], "ok")
            third.record(summary())
            self.assertEqual(len(third.export_records()["summaries"]), 1)

    def test_user_problems_pending_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{corrupt", encoding="utf-8")
            UserProblemStore(path)
            second = UserProblemStore(path)
            self.assertEqual(second.status()["state"], "recovery_pending")
            with self.assertRaises(StorageUnavailableError) as ctx:
                second.add(build_user_problem(PAYLOAD))
            self.assertEqual(
                ctx.exception.code, "user_problems_recovery_pending")
            second.resolve_recovery("start_fresh")
            second.add(build_user_problem(PAYLOAD))
            self.assertEqual(len(second.list_problems()), 1)

    def test_use_restored_file_validates_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = LearningStore(path)
            # No restored file yet.
            with self.assertRaises(StorageUnavailableError) as ctx:
                store.resolve_recovery("use_restored_file")
            self.assertEqual(ctx.exception.code, "recovery_no_restored_file")
            # Invalid restored file: still pending, nothing changed.
            path.write_text("{still bad", encoding="utf-8")
            with self.assertRaises(StorageUnavailableError) as ctx:
                store.resolve_recovery("use_restored_file")
            self.assertEqual(
                ctx.exception.code, "recovery_restored_file_invalid")
            self.assertTrue(recovery_marker_path(path).is_file())
            self.assertEqual(path.read_text(encoding="utf-8"), "{still bad")
            # Valid restored file: unblocks with its data.
            good = {"summaries": [summary().to_sync_payload()],
                    "units": {}, "reviews": []}
            path.write_text(json.dumps(good), encoding="utf-8")
            store.resolve_recovery("use_restored_file")
            self.assertEqual(store.status()["state"], "ok")
            self.assertEqual(len(store.summaries()), 1)

    def test_corrupt_marker_blocks_but_start_fresh_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            recovery_marker_path(path).write_text("{bad marker",
                                                  encoding="utf-8")
            store = UserProblemStore(path)
            status = store.status()
            self.assertEqual(status["state"], "recovery_pending")
            self.assertTrue(status["marker_unreadable"])
            with self.assertRaises(StorageUnavailableError):
                store.add(build_user_problem(PAYLOAD))
            store.resolve_recovery("start_fresh")
            self.assertEqual(store.status()["state"], "ok")

    def test_fresh_first_run_no_marker_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning_records.json")
            self.assertEqual(store.status()["state"], "ok")
            store.record(summary())
            self.assertEqual(len(store.summaries()), 1)

    def test_cli_recover_start_fresh_and_no_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "learning_records.json"
            data.write_text("{corrupt", encoding="utf-8")
            LearningStore(data)
            rc = main(["recover", "--data", str(data),
                       "--store", "records", "--action", "start-fresh"])
            self.assertEqual(rc, 0)
            self.assertEqual(LearningStore(data).status()["state"], "ok")
            rc = main(["recover", "--data", str(data),
                       "--store", "records", "--action", "start-fresh"])
            self.assertEqual(rc, 2)  # nothing pending anymore


class RecordsUiNotificationTest(unittest.TestCase):
    def test_app_status_and_resolve_and_error_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp) / "learning_records.json"
            records.write_text("{corrupt", encoding="utf-8")
            app = TutorApp([FACTOR], LearningStore(records),
                           user_problem_store=UserProblemStore(
                               Path(tmp) / "user_problems.json"))
            self.assertEqual(app.records_status()["state"],
                             "recovery_pending")
            # Grade write is refused (503 code), not silently dropped.
            with self.assertRaises(StorageUnavailableError) as ctx:
                app.grade_answer("sample-factor", "(x-2)(x-3)")
            self.assertEqual(ctx.exception.code, "records_recovery_pending")
            en, ja = STORAGE_ERROR_MESSAGES["records_recovery_pending"]
            self.assertIn("not a permission error", en)
            self.assertIn("権限のエラーではありません", ja)
            app.resolve_recovery("records", "start_fresh")
            result = app.grade_answer("sample-factor", "(x-2)(x-3)")
            self.assertEqual(result["status"], "correct")

    def test_ui_has_banners_buttons_and_visible_errors(self):
        for needle in (
            'id="records-status"', 'id="records-restore-btn"',
            'id="records-fresh-btn"', 'id="user-problems-restore-btn"',
            'id="review-status"', 'id="review-schedule-status"',
            "records_recovery_pending", "records_load_error",
            "review_load_failed", "/api/recovery/resolve",
        ):
            self.assertIn(needle, _INDEX_HTML)
        # Grade/review handlers surface errors instead of no-op.
        self.assertIn('$("grade-result").textContent = errorText(e)',
                      _INDEX_HTML)
        self.assertIn(
            '$("review-schedule-status").textContent = errorText(e)',
            _INDEX_HTML)


class BinaryAndExportTest(unittest.TestCase):
    def test_backup_copy_uses_o_binary_and_preserves_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            raw = b"{corrupt\r\nline2\r\n"
            path.write_bytes(raw)
            real_open = os.open
            seen_flags = []

            def spy(p, flags, *a, **k):
                seen_flags.append(flags)
                return real_open(p, flags, *a, **k)

            # Force the copy fallback (no hard links).
            with mock.patch("tutor_agent.storage.os.link",
                            side_effect=OSError("no links")), \
                    mock.patch("tutor_agent.storage.os.open", spy):
                store = UserProblemStore(path)
            self.assertEqual(store.recovered_backup.read_bytes(), raw)
            if hasattr(os, "O_BINARY"):
                self.assertTrue(
                    any(f & os.O_BINARY for f in seen_flags),
                    "backup os.open must include O_BINARY",
                )

    def test_export_refuses_custom_user_problems_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "rec.json"
            data.write_text('{"summaries": [], "units": {}, "reviews": []}',
                            encoding="utf-8")
            custom = Path(tmp) / "elsewhere" / "my_problems.json"
            custom.parent.mkdir()
            custom.write_text('{"version": 1, "problems": []}',
                              encoding="utf-8")
            rc = main(["export", "--data", str(data),
                       "--user-problems", str(custom),
                       "--out", str(custom)])
            self.assertEqual(rc, 2)
            self.assertIn('"problems"', custom.read_text(encoding="utf-8"))
            link = Path(tmp) / "link.json"
            try:
                link.symlink_to(custom)
            except OSError:
                self.skipTest("symlinks unavailable")
            rc = main(["export", "--data", str(data),
                       "--user-problems", str(custom),
                       "--out", str(link)])
            self.assertEqual(rc, 2)
            self.assertIn('"problems"', custom.read_text(encoding="utf-8"))
            # Records file itself also refused.
            rc = main(["export", "--data", str(data),
                       "--out", str(data)])
            self.assertEqual(rc, 2)


class NaiveDatetimeTest(unittest.TestCase):
    def test_naive_schedule_is_corrupt_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text(json.dumps({
                "summaries": [], "units": {},
                "reviews": [{
                    "problem_id": "x", "unit_id": "u", "interval_days": 1,
                    "created_at": "2026-01-01T00:00:00",
                    "due_at": "2026-01-02T00:00:00",
                }],
            }), encoding="utf-8")
            store = LearningStore(path)
            self.assertEqual(store.status()["state"], "recovery_pending")
            self.assertEqual(store.due_reviews(), [])  # no TypeError

    def test_naive_attempted_at_is_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            entry = summary().to_sync_payload()
            entry["attempted_at"] = "2026-01-01T00:00:00"
            path.write_text(json.dumps(
                {"summaries": [entry], "units": {}, "reviews": []}),
                encoding="utf-8")
            self.assertEqual(
                LearningStore(path).status()["state"], "recovery_pending")

    def test_aware_schedule_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning_records.json")
            store.schedule_review("sample-factor", "math-quadratic", 1,
                                  now=datetime(2026, 1, 1,
                                               tzinfo=timezone.utc))
            due = store.due_reviews(
                now=datetime(2026, 1, 3, tzinfo=timezone.utc))
            self.assertEqual(len(due), 1)


if __name__ == "__main__":
    unittest.main()
