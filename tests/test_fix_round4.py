"""Fix round 4 regressions: marker-first quarantine, export overwrite
store-name/schema protection, marker/lock path collisions,
start-fresh candidate backup, stale quest/review lists."""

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

from tutor_agent.__main__ import main, validate_serve_paths
from tutor_agent.core import AttemptSummary
from tutor_agent.problems import build_user_problem, problem_to_data
from tutor_agent.storage import (
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
    recovery_marker_path,
    store_lock_path,
)
from tutor_agent.web import _INDEX_HTML

PAYLOAD = {
    "prompt": "2+2?", "expected_answer": "4", "unit_id": "math",
    "kind": "math", "required_form": "value",
    "case_sensitive": True, "hints": [],
}
EMPTY_RECORDS = '{"summaries": [], "units": {}, "reviews": []}'


def summary() -> AttemptSummary:
    return AttemptSummary(
        attempt_id="a1", problem_id="sample-factor",
        unit_id="math-quadratic", correct=True, hints_used=0,
        attempted_at=datetime.now(timezone.utc).isoformat(),
        status="correct", verified=True,
    )


class MarkerFirstQuarantineTest(unittest.TestCase):
    def test_marker_write_failure_keeps_original_both_stores(self):
        for cls, name in ((LearningStore, "learning_records.json"),
                          (UserProblemStore, "user_problems.json")):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / name
                path.write_text("{corrupt", encoding="utf-8")
                with mock.patch(
                        "tutor_agent.storage._write_recovery_marker",
                        side_effect=OSError("read-only folder")):
                    store = cls(path)
                    self.assertEqual(store.status()["state"], "load_error")
                    self.assertFalse(store.recovery_pending)
                # Original untouched, no backup, no marker: the next
                # start must detect the corruption again, never find
                # a fresh empty store.
                self.assertEqual(path.read_text(encoding="utf-8"),
                                 "{corrupt")
                self.assertFalse(recovery_marker_path(path).exists())
                self.assertEqual(list(Path(tmp).glob("*.bak")), [])
                again = cls(path)
                self.assertEqual(again.status()["state"],
                                 "recovery_pending")
                self.assertEqual(
                    again.recovered_backup.read_text(encoding="utf-8"),
                    "{corrupt")
                self.assertFalse(path.exists())

    def test_move_failure_clears_marker_and_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{corrupt", encoding="utf-8")
            with mock.patch("tutor_agent.storage._move_file_aside",
                            return_value=None):
                store = UserProblemStore(path)
                self.assertEqual(store.status()["state"], "load_error")
            self.assertEqual(path.read_text(encoding="utf-8"), "{corrupt")
            self.assertFalse(recovery_marker_path(path).exists())
            # Next start re-detects and quarantines for real.
            self.assertEqual(UserProblemStore(path).status()["state"],
                             "recovery_pending")


class ExportOverwriteProtectionTest(unittest.TestCase):
    def _data(self, tmp: str) -> Path:
        data = Path(tmp) / "rec.json"
        data.write_text(EMPTY_RECORDS, encoding="utf-8")
        return data

    def test_forgotten_flag_custom_user_problems_name_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            custom = Path(tmp) / "elsewhere" / "user_problems.json"
            custom.parent.mkdir()
            custom.write_text('{"version": 1, "problems": []}',
                              encoding="utf-8")
            # No --user-problems flag: name alone must protect it.
            rc = main(["export", "--data", str(data),
                       "--out", str(custom)])
            self.assertEqual(rc, 2)
            self.assertIn('"problems"', custom.read_text(encoding="utf-8"))

    def test_store_schema_and_marker_names_refused_anywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            for name, content in (
                ("my.json", '{"version": 1, "problems": []}'),
                ("mine.json", EMPTY_RECORDS),
                ("x.json.recovery-pending.json", "{}"),
                ("learning_records.json", EMPTY_RECORDS),
            ):
                out = Path(tmp) / "sub" / name
                out.parent.mkdir(exist_ok=True)
                out.write_text(content, encoding="utf-8")
                rc = main(["export", "--data", str(data),
                           "--out", str(out)])
                self.assertEqual(rc, 2, name)
                self.assertEqual(out.read_text(encoding="utf-8"), content)

    def test_default_location_refused_even_with_custom_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            default_dir = Path(tmp) / "data"
            default_dir.mkdir()
            default_problems = default_dir / "user_problems.json"
            default_problems.write_text(
                '{"version": 1, "problems": []}', encoding="utf-8")
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                rc = main(["export", "--data", str(data),
                           "--out", "data/user_problems.json"])
            finally:
                os.chdir(cwd)
            self.assertEqual(rc, 2)
            self.assertIn('"problems"',
                          default_problems.read_text(encoding="utf-8"))

    def test_previous_export_refresh_is_refused_no_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            out = Path(tmp) / "old-export.json"
            out.write_text(json.dumps({
                "warning": "personal", "exported_at": "2026-01-01",
                "summaries": [], "units": {}, "reviews": [],
            }), encoding="utf-8")
            before = out.read_text(encoding="utf-8")
            rc = main(["export", "--data", str(data),
                       "--out", str(out)])
            self.assertEqual(rc, 2)
            self.assertEqual(out.read_text(encoding="utf-8"), before)


class SidecarCollisionTest(unittest.TestCase):
    def test_validate_rejects_marker_and_lock_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "rec.json"
            user = Path(tmp) / "prob.json"
            for bad_user in (recovery_marker_path(data),
                             store_lock_path(data)):
                with self.assertRaises(ValueError):
                    validate_serve_paths(data, bad_user)
            for bad_data in (recovery_marker_path(user),
                             store_lock_path(user)):
                with self.assertRaises(ValueError):
                    validate_serve_paths(bad_data, user)
            with self.assertRaises(ValueError):
                validate_serve_paths(data, user,
                                     problems_path=store_lock_path(data))
            validate_serve_paths(data, user)  # sane pair still passes

    def test_recover_and_export_reject_sidecar_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "rec.json"
            data.write_text(EMPTY_RECORDS, encoding="utf-8")
            user = Path(tmp) / "prob.json"
            rc = main(["recover", "--data", str(data),
                       "--user-problems", str(recovery_marker_path(data)),
                       "--store", "records", "--action", "start-fresh"])
            self.assertEqual(rc, 2)
            for out in (store_lock_path(data),
                        recovery_marker_path(user),
                        store_lock_path(user)):
                out.write_text("keep", encoding="utf-8")
                rc = main(["export", "--data", str(data),
                           "--user-problems", str(user),
                           "--out", str(out)])
                self.assertEqual(rc, 2, str(out))
                self.assertEqual(out.read_text(encoding="utf-8"), "keep")


class StartFreshCandidateTest(unittest.TestCase):
    def test_records_candidate_backed_up_not_destroyed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = LearningStore(path)
            candidate = {"summaries": [summary().to_sync_payload()],
                         "units": {}, "reviews": []}
            path.write_text(json.dumps(candidate), encoding="utf-8")
            result = store.resolve_recovery("start_fresh")
            backup_name = result["candidate_backup_file"]
            self.assertIn(".pre-start-fresh-", backup_name)
            saved = json.loads(
                (Path(tmp) / backup_name).read_text(encoding="utf-8"))
            self.assertEqual(len(saved["summaries"]), 1)
            self.assertEqual(store.status()["state"], "ok")
            self.assertEqual(store.summaries(), [])
            self.assertFalse(recovery_marker_path(path).exists())

    def test_user_problems_candidate_backed_up_and_cli_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{corrupt", encoding="utf-8")
            UserProblemStore(path)
            candidate = {"version": 1, "problems": [
                problem_to_data(build_user_problem(PAYLOAD))]}
            path.write_text(json.dumps(candidate), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = main(["recover", "--data",
                           str(Path(tmp) / "rec.json"),
                           "--user-problems", str(path),
                           "--store", "user-problems",
                           "--action", "start-fresh"])
            self.assertEqual(rc, 0)
            self.assertIn("pre-start-fresh", out.getvalue())
            self.assertIn("not destroyed", out.getvalue())
            backups = list(Path(tmp).glob("*.pre-start-fresh-*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertIn('"problems"',
                          backups[0].read_text(encoding="utf-8"))
            self.assertEqual(UserProblemStore(path).list_problems(), [])

    def test_candidate_backup_failure_refuses_start_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = LearningStore(path)
            path.write_text(EMPTY_RECORDS, encoding="utf-8")
            with mock.patch("tutor_agent.storage._move_file_aside",
                            return_value=None):
                with self.assertRaises(StorageUnavailableError) as ctx:
                    store.resolve_recovery("start_fresh")
            self.assertEqual(
                ctx.exception.code,
                "recovery_start_fresh_backup_failed")
            # Candidate untouched, recovery still pending.
            self.assertEqual(path.read_text(encoding="utf-8"),
                             EMPTY_RECORDS)
            self.assertEqual(store.status()["state"], "recovery_pending")

    def test_no_candidate_no_extra_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = UserProblemStore(path)
            result = store.resolve_recovery("start_fresh")
            self.assertIsNone(result["candidate_backup_file"])
            self.assertEqual(
                list(Path(tmp).glob("*.pre-start-fresh-*.bak")), [])


class UiStaleListAndMessageTest(unittest.TestCase):
    def test_quest_failure_clears_stale_lists_en_ja(self):
        for needle in (
            'id="quest-status"', "quest_load_failed",
            "今日のクエストを読み込めませんでした",
            '$("quest-list").replaceChildren();',
            '$("review-list").replaceChildren();',
            '$("quest-status").textContent = t("quest_load_failed")',
        ):
            self.assertIn(needle, _INDEX_HTML)

    def test_recovery_message_after_reload_and_unknown_backup(self):
        self.assertIn("recovery_backup_unknown", _INDEX_HTML)
        self.assertIn("バックアップ名不明", _INDEX_HTML)
        self.assertNotIn('backup_file || ""', _INDEX_HTML)
        self.assertIn("recovery_resolved_candidate", _INDEX_HTML)
        # Completion message is set after the reload re-render.
        reload_at = _INDEX_HTML.index("await loadProblems();",
                                      _INDEX_HTML.index("resolveRecovery"))
        message_at = _INDEX_HTML.index(
            'setStatusText(statusEl, "recovery_resolved_candidate"')
        self.assertLess(reload_at, message_at)

    def test_privacy_docs_restore_order(self):
        privacy = (Path(__file__).resolve().parent.parent
                   / "PRIVACY.md").read_text(encoding="utf-8")
        flat = " ".join(privacy.split())
        self.assertIn("original data path is empty", flat)
        self.assertIn("only one of the two stores is recovery-pending",
                      flat)
        self.assertIn("Pre-restore backup (the rollback target)", flat)
        self.assertIn("Rollback, if anything looks wrong", flat)
        self.assertIn("pre-start-fresh", privacy)
        self.assertIn("marker is written first", privacy)


if __name__ == "__main__":
    unittest.main()
