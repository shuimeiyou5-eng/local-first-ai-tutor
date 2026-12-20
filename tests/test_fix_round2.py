"""Regression tests for fix round 2 (third-party re-check findings)."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tutor_agent import (
    LearningStore,
    Problem,
    ProblemValidationError,
    StorageUnavailableError,
    UserProblemStore,
    build_user_problem,
)
from tutor_agent.__main__ import main, validate_serve_paths
from tutor_agent.storage import _backup_corrupt_file
from tutor_agent.web import _INDEX_HTML, VALIDATION_MESSAGES, TutorApp

SAMPLE = Problem(
    id="sample-1", unit_id="u1", prompt="Factor x^2-9.",
    expected_answer="(x-3)(x+3)", kind="math", required_form="factored",
)
PAYLOAD = {
    "prompt": "Factor x^2 - 9.", "expected_answer": "(x-3)(x+3)",
    "unit_id": "my-unit", "kind": "math", "required_form": "factored",
}


def _io_error_read_bytes(self):
    raise PermissionError("denied")


class TransientIoErrorTest(unittest.TestCase):
    def test_user_problems_io_error_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            original = '{"version": 1, "problems": []}'
            path.write_text(original, encoding="utf-8")
            with mock.patch.object(Path, "read_bytes", _io_error_read_bytes):
                store = UserProblemStore(path)
                self.assertEqual(store.status()["state"], "load_error")
                with self.assertRaises(StorageUnavailableError):
                    store.add(build_user_problem(PAYLOAD))
                with self.assertRaises(StorageUnavailableError):
                    store.delete("user-x")
            # Original untouched, no backup created, no empty overwrite.
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(Path(tmp).glob("*.bak")), [])

    def test_records_io_error_preserves_original_and_blocks_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning_records.json"
            original = '{"summaries": [], "units": {}}'
            path.write_text(original, encoding="utf-8")
            with mock.patch.object(Path, "read_bytes", _io_error_read_bytes):
                store = LearningStore(path)
                self.assertIsNotNone(store.load_error)
                with self.assertRaises(StorageUnavailableError):
                    store.export_records()
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(Path(tmp).glob("*.bak")), [])

    def test_corrupt_still_recovers_via_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{not json", encoding="utf-8")
            store = UserProblemStore(path)
            self.assertEqual(store.status()["state"], "recovery_pending")
            self.assertFalse(path.exists())


class ExportSafetyTest(unittest.TestCase):
    def _data(self, tmp):
        data = Path(tmp) / "learning_records.json"
        data.write_text('{"summaries": [], "units": {}}', encoding="utf-8")
        return data

    def test_export_refuses_overwrite_no_force_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            out = Path(tmp) / "keep.json"
            out.write_text("IMPORTANT", encoding="utf-8")
            self.assertEqual(
                main(["export", "--data", str(data), "--out", str(out)]), 2)
            self.assertEqual(out.read_text(encoding="utf-8"), "IMPORTANT")
            # No --force in v0.2.0: even a deliberate re-export to
            # the same name is refused; a new name is required.
            self.assertEqual(
                main(["export", "--data", str(data), "--out", str(out)]), 2)
            self.assertEqual(out.read_text(encoding="utf-8"), "IMPORTANT")
            fresh = Path(tmp) / "fresh.json"
            self.assertEqual(
                main(["export", "--data", str(data), "--out", str(fresh)]), 0)
            self.assertIn("warning", fresh.read_text(encoding="utf-8"))

    def test_export_never_overwrites_data_or_user_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            user = Path(tmp) / "user_problems.json"
            user.write_text("PROBLEMS", encoding="utf-8")
            for target in (data, user):
                self.assertEqual(
                    main(["export", "--data", str(data), "--out",
                          str(target)]), 2)
            self.assertEqual(user.read_text(encoding="utf-8"), "PROBLEMS")
            self.assertIn("summaries", data.read_text(encoding="utf-8"))

    def test_export_symlink_alias_to_data_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = self._data(tmp)
            link = Path(tmp) / "alias.json"
            try:
                os.symlink(data, link)
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertEqual(
                main(["export", "--data", str(data), "--out", str(link)]), 2)

    def test_empty_export_on_corrupt_records_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "learning_records.json"
            data.write_text("{corrupt", encoding="utf-8")
            out = Path(tmp) / "exp.json"
            self.assertEqual(
                main(["export", "--data", str(data), "--out", str(out)]), 2)
            self.assertFalse(out.exists())


class CorruptSchemaTest(unittest.TestCase):
    SHAPES = [
        {"summaries": [{"attempt_id": "1"}], "units": {}},
        {"summaries": [], "units": {"u": {"attempts": "x"}}},
        {"summaries": [], "units": {"u": {"attempts": 1, "correct": 2}}},
        {"summaries": [], "units": {}, "reviews": [{"interval_days": 1}]},
        {"summaries": [{"attempt_id": 1, "problem_id": 2, "unit_id": 3,
                        "correct": "yes", "hints_used": "x",
                        "attempted_at": 5}], "units": {}},
        {"summaries": [{"attempt_id": "a", "problem_id": "p",
                        "unit_id": "u", "correct": True, "hints_used": 0,
                        "attempted_at": "not-a-date"}], "units": {}},
        {"summaries": [], "units": {}, "reviews": [
            {"problem_id": "p", "unit_id": "u", "interval_days": True,
             "created_at": "2026-01-01T00:00:00+00:00",
             "due_at": "2026-01-02T00:00:00+00:00"}]},
        [1, 2, 3],
        {"summaries": {}, "units": []},
    ]

    def test_malformed_shapes_recover_not_raise(self):
        for shape in self.SHAPES:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "learning_records.json"
                path.write_text(json.dumps(shape), encoding="utf-8")
                store = LearningStore(path)  # must not raise KeyError
                self.assertIsNotNone(store.recovered_backup, shape)
                with self.assertRaises(StorageUnavailableError):
                    store.export_records()


class PathCollisionTest(unittest.TestCase):
    def test_symlink_and_hardlink_aliases_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data.json"
            data.write_text("{}", encoding="utf-8")
            for make in ("symlink", "hardlink"):
                alias = Path(tmp) / f"{make}.json"
                try:
                    if make == "symlink":
                        os.symlink(data, alias)
                    else:
                        os.link(data, alias)
                except OSError:
                    continue
                with self.assertRaises(ValueError):
                    validate_serve_paths(data, alias)

    def test_backup_fallback_exclusive_creation(self):
        # Simulate no hard links: fallback must still never overwrite.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.json"
            path.write_text("corrupt", encoding="utf-8")
            real_link = os.link

            def no_link(*a, **k):
                raise OSError("no hard links")

            with mock.patch("tutor_agent.storage.os.link", no_link):
                backup = _backup_corrupt_file(path)
            self.assertIsNotNone(backup)
            self.assertEqual(backup.read_text(encoding="utf-8"), "corrupt")
            self.assertFalse(path.exists())
            self.assertIsNotNone(real_link)


class PartialSuccessTest(unittest.TestCase):
    def _app(self, tmp):
        store = LearningStore(Path(tmp) / "learning_records.json")
        user = UserProblemStore(Path(tmp) / "user_problems.json")
        return TutorApp([SAMPLE], store, user_problem_store=user), store

    def test_grade_record_saved_but_schedule_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, store = self._app(tmp)
            with mock.patch.object(
                    LearningStore, "schedule_review",
                    side_effect=OSError("disk full")):
                result = app.grade_answer(SAMPLE.id, "(x-3)(x+3)")
            self.assertEqual(result["status"], "correct")
            self.assertTrue(result["record_saved"])
            self.assertFalse(result["review_scheduled"])
            self.assertIsNone(result["next_review_days"])
            self.assertEqual(len(store.summaries()), 1)

    def test_delete_schedule_cleanup_failure_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self._app(tmp)
            pid = app.add_user_problem(PAYLOAD)["problem"]["id"]
            with mock.patch.object(
                    LearningStore, "discard_reviews",
                    side_effect=OSError("disk full")):
                result = app.delete_user_problem(pid)
            self.assertTrue(result["deleted"])
            self.assertFalse(result["review_schedule_discarded"])
            self.assertNotIn(pid, [p["id"] for p in app.list_problems()])


class ValidationUnificationTest(unittest.TestCase):
    def _file_with(self, tmp, entry):
        path = Path(tmp) / "user_problems.json"
        path.write_text(json.dumps({"version": 1, "problems": [entry]}),
                        encoding="utf-8")
        return UserProblemStore(path)

    BASE = {
        "id": "user-abc", "unit_id": "u", "prompt": "p",
        "expected_answer": "5", "kind": "math",
    }

    def test_file_and_ui_reject_same_inconsistencies(self):
        bad_entries = [
            {**self.BASE, "kind": "exact", "required_form": "factored"},
            {**self.BASE, "kind": "math", "case_sensitive": False},
            {**self.BASE, "prompt": "  padded  "},
            {**self.BASE, "hints": [" ok", "fine"]},
            {**self.BASE, "accepted_answers": ["1/0"]},
            {**self.BASE, "accepted_answers": ["5 cm"]},
            {**self.BASE, "expected_answer": "5 cm"},
        ]
        for entry in bad_entries:
            with tempfile.TemporaryDirectory() as tmp:
                store = self._file_with(tmp, entry)
                self.assertEqual(store.list_problems(), [], entry)
                self.assertIsNotNone(store.recovered_backup, entry)

    def test_units_rejected_at_registration(self):
        for answer in ("5 cm", "5cm", "5 m", "10 kg"):
            with self.assertRaises(ProblemValidationError) as ctx:
                build_user_problem({**PAYLOAD, "expected_answer": answer,
                                    "required_form": "any"})
            self.assertEqual(ctx.exception.code,
                             "expected_answer_units_unsupported")
        for answer in ("5x", "5xy", "5"):
            problem = build_user_problem(
                {**PAYLOAD, "expected_answer": answer,
                 "required_form": "any"})
            self.assertEqual(problem.expected_answer, answer)


class DotsUxTest(unittest.TestCase):
    def test_due_review_has_prompt_excerpt_and_openable_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning_records.json")
            user = UserProblemStore(Path(tmp) / "user_problems.json")
            app = TutorApp([SAMPLE], store, user_problem_store=user)
            pid = app.add_user_problem(PAYLOAD)["problem"]["id"]
            app.grade_answer(pid, "wrong")
            store._reviews[0]["due_at"] = "2000-01-01T00:00:00+00:00"
            # Persist the backdated schedule through the store file.
            with store._locked():
                store._load_locked()
                store._reviews[0]["due_at"] = "2000-01-01T00:00:00+00:00"
                store._save_locked()
            due = app.review()["due_reviews"]
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0]["problem_id"], pid)
            self.assertIn("Factor x^2", due[0]["prompt_excerpt"])
            self.assertNotIn("(x-3)(x+3)", json.dumps(due))

    def test_ui_wording_and_load_error_disable(self):
        for needle in (
            "review schedule is discarded",
            "does not restore the schedule",
            "復習予定は破棄されます",
            "Both options send the problem prompt text",
            "どちらの方法でも問題文が送信されます",
            'st.state === "load_error"',
            "open_problem",
            "record_saved_review_failed",
        ):
            self.assertIn(needle, _INDEX_HTML)
        self.assertIn("expected_answer_units_unsupported",
                      VALIDATION_MESSAGES)


if __name__ == "__main__":
    unittest.main()
