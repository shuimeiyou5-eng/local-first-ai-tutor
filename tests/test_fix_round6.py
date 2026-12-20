"""Fix round 6 regressions: review cannot-show when only user
problems unreadable, rollback-when-absent docs/status, candidate
backup named on interrupted start-fresh, existence-gate messages,
case-insensitive export protection, partial-export removal."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tutor_agent.__main__ import _export_out_refusal, main
from tutor_agent.problems import load_problems
from tutor_agent.storage import (
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
    recovery_marker_path,
)
from tutor_agent.web import TutorApp, _INDEX_HTML, make_handler

EMPTY_RECORDS = '{"summaries": [], "units": {}, "reviews": []}'
EMPTY_PROBLEMS = '{"version": 1, "problems": []}'


def unlink_failing_for(target: Path):
    real_unlink = os.unlink

    def fake(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError("unlink denied (simulated)")
        return real_unlink(path, *args, **kwargs)

    return fake


def lstat_failing_for(target: Path):
    real_lstat = os.lstat

    def fake(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError("stat denied (simulated)")
        return real_lstat(path, *args, **kwargs)

    return fake


def pending_store(tmp, cls, name, candidate_content):
    path = Path(tmp) / name
    path.write_text("{corrupt", encoding="utf-8")
    store = cls(path)
    assert store.recovery_pending
    if candidate_content is not None:
        path.write_text(candidate_content, encoding="utf-8")
    return path, store


class ReviewUserProblemsUnreadableTest(unittest.TestCase):
    def _app(self, tmp, problems_content):
        records = Path(tmp) / "learning_records.json"
        records.write_text(EMPTY_RECORDS, encoding="utf-8")
        problems = Path(tmp) / "user_problems.json"
        if problems_content == "dir":
            problems.mkdir()
        elif problems_content is not None:
            problems.write_text(problems_content, encoding="utf-8")
        return TutorApp(
            load_problems(), LearningStore(records),
            user_problem_store=UserProblemStore(problems))

    def test_recovery_pending_user_problems_review_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            review = self._app(tmp, "{corrupt").review()
            self.assertEqual(review["records_state"], "ok")
            self.assertEqual(review["user_problems_state"],
                             "recovery_pending")
            self.assertFalse(review["reviews_available"])

    def test_load_error_user_problems_review_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            review = self._app(tmp, "dir").review()
            self.assertEqual(review["user_problems_state"], "load_error")
            self.assertFalse(review["reviews_available"])

    def test_ui_references_user_problems_state_en_ja(self):
        for needle in (
            "review_unavailable_user_problems_recovery",
            "review_unavailable_user_problems_load_error",
            'review.user_problems_state === "recovery_pending"',
            'review.user_problems_state === "load_error"',
            "does not mean nothing is due",
            "復習が無いという意味ではありません",
        ):
            self.assertIn(needle, _INDEX_HTML)
        # review_none is guarded by user-problems state too.
        guard = _INDEX_HTML.split('t("review_none")')[0][-400:]
        self.assertIn("user_problems_state", guard)


class RollbackAbsentTest(unittest.TestCase):
    def test_status_reports_data_file_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, store = pending_store(
                tmp, UserProblemStore, "user_problems.json", None)
            status = store.status()
            self.assertEqual(status["state"], "recovery_pending")
            self.assertEqual(status["data_file_state"], "absent")
            path.write_text(EMPTY_PROBLEMS, encoding="utf-8")
            self.assertEqual(store.status()["data_file_state"],
                             "present")

    def test_privacy_rollback_absent_numbered_steps(self):
        privacy = (Path(__file__).parent.parent / "PRIVACY.md").read_text(
            encoding="utf-8")
        for needle in (
            "was absent before the",
            "trial-rejected",
            "is itself the pre-restore state",
            "pre-start-fresh",
        ):
            self.assertIn(needle, privacy)


class CandidateBackupNamedOnFailureTest(unittest.TestCase):
    CASES = (
        (LearningStore, "learning_records.json", EMPTY_RECORDS),
        (UserProblemStore, "user_problems.json", EMPTY_PROBLEMS),
    )

    def test_marker_clear_failure_names_candidate_backup(self):
        for cls, name, valid in self.CASES:
            with self.subTest(store=cls.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    path, store = pending_store(tmp, cls, name, valid)
                    marker = recovery_marker_path(path)
                    with mock.patch(
                            "tutor_agent.storage.os.unlink",
                            unlink_failing_for(marker)):
                        with self.assertRaises(
                                StorageUnavailableError) as ctx:
                            store.resolve_recovery("start_fresh")
                    exc = ctx.exception
                    self.assertEqual(exc.code,
                                     "recovery_marker_clear_failed")
                    self.assertIsNotNone(exc.candidate_backup_file)
                    self.assertIn(exc.candidate_backup_file, str(exc))
                    self.assertTrue(
                        (Path(tmp) / exc.candidate_backup_file).exists())

    def test_interrupted_write_names_candidate_backup(self):
        for cls, name, valid in self.CASES:
            with self.subTest(store=cls.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    path, store = pending_store(tmp, cls, name, valid)
                    with mock.patch.object(
                            store, "_save_locked",
                            side_effect=OSError("disk full (simulated)")):
                        with self.assertRaises(
                                StorageUnavailableError) as ctx:
                            store.resolve_recovery("start_fresh")
                    exc = ctx.exception
                    self.assertEqual(
                        exc.code, "recovery_start_fresh_interrupted")
                    self.assertIsNotNone(exc.candidate_backup_file)
                    self.assertIn(exc.candidate_backup_file, str(exc))
                    self.assertTrue(
                        (Path(tmp) / exc.candidate_backup_file).exists())
                    self.assertTrue(store.recovery_pending)

    def test_cli_error_names_candidate_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _store = pending_store(
                tmp, UserProblemStore, "user_problems.json",
                EMPTY_PROBLEMS)
            marker = recovery_marker_path(path)
            stderr = io.StringIO()
            with mock.patch("tutor_agent.storage.os.unlink",
                            unlink_failing_for(marker)):
                with contextlib.redirect_stderr(stderr):
                    rc = main([
                        "recover", "--store", "user-problems",
                        "--action", "start-fresh",
                        "--data", str(Path(tmp) / "learning_records.json"),
                        "--user-problems", str(path),
                    ])
            self.assertEqual(rc, 2)
            self.assertIn(".pre-start-fresh-", stderr.getvalue())
            self.assertIn("not destroyed", stderr.getvalue())

    def test_http_error_payload_names_candidate_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, store = pending_store(
                tmp, UserProblemStore, "user_problems.json",
                EMPTY_PROBLEMS)
            records = Path(tmp) / "learning_records.json"
            records.write_text(EMPTY_RECORDS, encoding="utf-8")
            app = TutorApp(load_problems(), LearningStore(records),
                           user_problem_store=store)
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), make_handler(app, token="t"))
            thread = threading.Thread(
                target=server.serve_forever, daemon=True)
            thread.start()
            try:
                body = json.dumps(
                    {"store": "user_problems",
                     "action": "start_fresh"}).encode("utf-8")
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_address[1]}"
                    "/api/recovery/resolve",
                    data=body, method="POST")
                request.add_header("X-Tutor-Token", "t")
                request.add_header("Content-Type", "application/json")
                marker = recovery_marker_path(path)
                with mock.patch("tutor_agent.storage.os.unlink",
                                unlink_failing_for(marker)):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(request, timeout=5)
                payload = json.loads(ctx.exception.read())
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(ctx.exception.code, 503)
            candidate = payload["candidate_backup_file"]
            self.assertIn(".pre-start-fresh-", candidate)
            self.assertIn(candidate, payload["error"])
            self.assertIn(candidate, payload["error_ja"])


class RestoredFileGateTest(unittest.TestCase):
    def test_non_file_at_path_is_not_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, store = pending_store(
                tmp, UserProblemStore, "user_problems.json", None)
            path.mkdir()
            with self.assertRaises(StorageUnavailableError) as ctx:
                store.resolve_recovery("use_restored_file")
            self.assertEqual(
                ctx.exception.code,
                "recovery_restored_file_not_a_file")

    def test_unknown_existence_is_not_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, store = pending_store(
                tmp, LearningStore, "learning_records.json", None)
            with mock.patch("tutor_agent.storage.os.lstat",
                            lstat_failing_for(path)):
                with self.assertRaises(StorageUnavailableError) as ctx:
                    store.resolve_recovery("use_restored_file")
            self.assertEqual(ctx.exception.code,
                             "recovery_restored_file_unknown")

    def test_absent_still_no_restored_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            _path, store = pending_store(
                tmp, UserProblemStore, "user_problems.json", None)
            with self.assertRaises(StorageUnavailableError) as ctx:
                store.resolve_recovery("use_restored_file")
            self.assertEqual(ctx.exception.code,
                             "recovery_no_restored_file")


class ExportCheapItemsTest(unittest.TestCase):
    def test_protected_names_case_insensitive(self):
        for name in ("USER_PROBLEMS.JSON", "Learning_Records.Json",
                     "x.RECOVERY-PENDING.JSON",
                     "USER_PROBLEMS.JSON.LOCK"):
            self.assertIsNotNone(_export_out_refusal(Path(name)), name)

    def test_partial_export_removed_on_write_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "rec.json"
            data.write_text(EMPTY_RECORDS, encoding="utf-8")
            out = Path(tmp) / "exp.json"

            # Inject the failure into os.fsync only, so the real
            # os.fdopen handle owns and closes the real FD before the
            # incomplete file is unlinked (mocking fdopen leaked the
            # FD, which on Windows would block the unlink).
            stderr = io.StringIO()
            with mock.patch(
                    "tutor_agent.__main__.os.fsync",
                    side_effect=OSError("disk full (simulated)")):
                with contextlib.redirect_stderr(stderr):
                    rc = main(["export", "--data", str(data),
                               "--out", str(out)])
            self.assertEqual(rc, 2)
            self.assertFalse(out.exists())
            self.assertIn("incomplete export file was removed",
                          stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
