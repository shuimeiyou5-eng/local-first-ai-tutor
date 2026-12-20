import json
import os
from unittest import mock
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from tutor_agent import (
    LearningStore,
    Problem,
    ProblemValidationError,
    StorageUnavailableError,
    UserProblemStore,
    grade,
    preview_math,
    __version__,
    build_user_problem,
)
from tutor_agent.__main__ import validate_serve_paths
from tutor_agent.web import (
    _INDEX_HTML,
    TutorApp,
    _HttpError,
    _validate_token,
    make_handler,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

SAMPLE = Problem(
    id="sample-factor",
    unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.",
    expected_answer="(x-2)(x-3)",
    hints=("sample hint",),
    kind="math",
    required_form="factored",
)

MATH_PAYLOAD = {
    "prompt": "Factor x^2 - 9.",
    "expected_answer": "(x-3)(x+3)",
    "unit_id": "my-quadratic",
    "kind": "math",
    "required_form": "factored",
    "hints": ["Difference of squares.", "9 is 3 squared."],
}


class UserProblemStoreTest(unittest.TestCase):
    def test_add_list_delete_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "user_problems.json"
            store = UserProblemStore(path)
            self.assertEqual(store.list_problems(), [])
            problem = build_user_problem(MATH_PAYLOAD)
            self.assertTrue(problem.id.startswith("user-"))
            store.add(problem)

            reloaded = UserProblemStore(path)
            listed = reloaded.list_problems()
            self.assertEqual([p.id for p in listed], [problem.id])
            self.assertEqual(listed[0].expected_answer, "(x-3)(x+3)")
            self.assertEqual(listed[0].hints, tuple(MATH_PAYLOAD["hints"]))

            self.assertTrue(reloaded.delete(problem.id))
            self.assertFalse(reloaded.delete(problem.id))
            self.assertEqual(UserProblemStore(path).list_problems(), [])

    def test_missing_and_corrupt_file_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            self.assertEqual(UserProblemStore(path).list_problems(), [])
            path.write_text("{not json", encoding="utf-8")
            store = UserProblemStore(path)
            self.assertEqual(store.list_problems(), [])
            self.assertIsNotNone(store.recovered_backup)
            self.assertEqual(
                store.recovered_backup.read_text(encoding="utf-8"),
                "{not json",
            )
            # Recovery is pending until explicitly resolved.
            self.assertEqual(store.status()["state"], "recovery_pending")
            store.resolve_recovery("start_fresh")
            store.add(build_user_problem(MATH_PAYLOAD))
            self.assertEqual(len(store.list_problems()), 1)

    def test_file_with_non_user_id_is_backed_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text(json.dumps({
                "version": 1,
                "problems": [{
                    "id": "sample-factor", "unit_id": "u",
                    "prompt": "?", "expected_answer": "a",
                }],
            }), encoding="utf-8")
            store = UserProblemStore(path)
            self.assertEqual(store.list_problems(), [])
            self.assertIsNotNone(store.recovered_backup)

    def test_count_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            entries = [
                {
                    "id": f"user-{i}", "unit_id": "u",
                    "prompt": f"q{i}?", "expected_answer": "a",
                }
                for i in range(500)
            ]
            path.write_text(
                json.dumps({"version": 1, "problems": entries}),
                encoding="utf-8",
            )
            store = UserProblemStore(path)
            self.assertEqual(len(store.list_problems()), 500)
            with self.assertRaises(ProblemValidationError) as ctx:
                store.add(build_user_problem(MATH_PAYLOAD))
            self.assertEqual(ctx.exception.code, "too_many_problems")
            self.assertEqual(len(store.list_problems()), 500)

    def test_concurrent_adds_from_separate_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"

            def add_one(i):
                payload = dict(MATH_PAYLOAD, prompt=f"Factor x^2 - {i}.")
                UserProblemStore(path).add(build_user_problem(payload))

            threads = [
                threading.Thread(target=add_one, args=(i,))
                for i in range(20)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(UserProblemStore(path).list_problems()), 20)


class UserProblemValidationTest(unittest.TestCase):
    def test_invalid_payloads_raise_with_codes(self):
        cases = [
            (dict(MATH_PAYLOAD, prompt="  "), "prompt_required"),
            (dict(MATH_PAYLOAD, prompt="x" * 2001), "prompt_too_long"),
            (dict(MATH_PAYLOAD, expected_answer=""), "expected_answer_required"),
            (dict(MATH_PAYLOAD, expected_answer="x" * 1001),
             "expected_answer_too_long"),
            (dict(MATH_PAYLOAD, unit_id=""), "unit_required"),
            (dict(MATH_PAYLOAD, unit_id="u" * 101), "unit_too_long"),
            (dict(MATH_PAYLOAD, kind="science"), "kind_invalid"),
            (dict(MATH_PAYLOAD, required_form="sideways"),
             "required_form_invalid"),
            (dict(MATH_PAYLOAD, kind="exact"), "required_form_math_only"),
            (dict(MATH_PAYLOAD, case_sensitive=False),
             "case_sensitive_english_only"),
            (dict(MATH_PAYLOAD, case_sensitive="no"),
             "case_sensitive_invalid"),
            (dict(MATH_PAYLOAD, hints=["h"] * 11), "too_many_hints"),
            (dict(MATH_PAYLOAD, hints=["h" * 501]), "hint_too_long"),
            (dict(MATH_PAYLOAD, hints=[""]), "hint_required"),
            (dict(MATH_PAYLOAD, hints="not-a-list"), "hints_invalid"),
            (dict(MATH_PAYLOAD, expected_answer="the answer"),
             "expected_answer_unparseable"),
            (dict(MATH_PAYLOAD, surprise=True), "unknown_field"),
            ("not-a-dict", "payload_invalid"),
        ]
        for payload, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ProblemValidationError) as ctx:
                    build_user_problem(payload)
                self.assertEqual(ctx.exception.code, code)

    def test_invalid_add_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            app = self._app(tmp)
            with self.assertRaises(ProblemValidationError):
                app.add_user_problem(dict(MATH_PAYLOAD, prompt=""))
            self.assertFalse(path.exists())

    def _app(self, tmp):
        return TutorApp(
            [SAMPLE],
            LearningStore(Path(tmp) / "records.json"),
            user_problem_store=UserProblemStore(
                Path(tmp) / "user_problems.json"
            ),
        )


class UserProblemAppTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.records_path = tmp / "records.json"
        self.user_path = tmp / "user_problems.json"
        self.store = LearningStore(self.records_path)
        self.app = TutorApp(
            [SAMPLE],
            self.store,
            user_problem_store=UserProblemStore(self.user_path),
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_then_grade_correct_incorrect_undecided(self):
        added = self.app.add_user_problem(MATH_PAYLOAD)["problem"]
        problem_id = added["id"]
        self.assertEqual(added["source"], "user")
        self.assertTrue(added["deletable"])

        correct = self.app.grade_answer(problem_id, "(x+3)(x-3)")
        self.assertEqual(correct["status"], "correct")
        self.assertTrue(correct["verified"])
        incorrect = self.app.grade_answer(problem_id, "(x-1)(x+9)")
        self.assertEqual(incorrect["status"], "incorrect")
        undecided = self.app.grade_answer(problem_id, "I don't know")
        self.assertEqual(undecided["status"], "undecided")

        # Hints work the same as for samples, study mode only.
        self.assertEqual(
            self.app.hint(problem_id, 0, mode="study")["hint"],
            "Difference of squares.",
        )
        with self.assertRaises(ValueError):
            self.app.hint(problem_id, 0, mode="practice")

    def test_expected_answer_and_hints_never_in_payloads(self):
        added = self.app.add_user_problem(MATH_PAYLOAD)
        for payload in (added, self.app.list_problems()):
            text = json.dumps(payload)
            self.assertNotIn("(x-3)(x+3)", text)
            self.assertNotIn("expected_answer", text)
            self.assertNotIn("accepted_answers", text)
            self.assertNotIn("Difference of squares.", text)

    def test_merged_quest_weak_units_and_records(self):
        problem_id = self.app.add_user_problem(MATH_PAYLOAD)["problem"]["id"]
        self.app.grade_answer(problem_id, "(x-1)(x+9)")
        quest_units = {item["unit_id"] for item in self.app.quest(50)}
        self.assertIn("my-quadratic", quest_units)
        weak = {u["unit_id"] for u in self.app.review()["weak_units"]}
        self.assertIn("my-quadratic", weak)
        # Submitted answers are never stored; the expected answer lives
        # only in the user-problem file, by design.
        self.assertNotIn(
            "(x-1)(x+9)", self.records_path.read_text(encoding="utf-8")
        )
        self.assertNotIn(
            "(x-1)(x+9)", self.user_path.read_text(encoding="utf-8")
        )

    def test_delete_user_problem_keeps_records(self):
        problem_id = self.app.add_user_problem(MATH_PAYLOAD)["problem"]["id"]
        self.app.grade_answer(problem_id, "(x-3)(x+3)")
        self.assertEqual(
            self.app.delete_user_problem(problem_id),
            {"deleted": True, "id": problem_id,
             "review_schedule_discarded": True},
        )
        ids = [p["id"] for p in self.app.list_problems()]
        self.assertNotIn(problem_id, ids)
        with self.assertRaises(KeyError):
            self.app.grade_answer(problem_id, "(x-3)(x+3)")
        self.assertEqual(len(self.store.summaries()), 1)

    def test_sample_cannot_be_deleted(self):
        with self.assertRaises(ProblemValidationError) as ctx:
            self.app.delete_user_problem(SAMPLE.id)
        self.assertEqual(ctx.exception.code, "sample_cannot_delete")
        with self.assertRaises(KeyError):
            self.app.delete_user_problem("user-does-not-exist")

    def test_english_case_insensitive_option(self):
        problem_id = self.app.add_user_problem({
            "prompt": "Past tense of go?",
            "expected_answer": "went",
            "unit_id": "my-english",
            "kind": "english",
            "case_sensitive": False,
        })["problem"]["id"]
        self.assertEqual(
            self.app.grade_answer(problem_id, "Went")["status"], "correct"
        )


class UserProblemHttpTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.app = TutorApp(
            [SAMPLE],
            LearningStore(tmp / "records.json"),
            user_problem_store=UserProblemStore(tmp / "user_problems.json"),
        )
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, token="test-token")
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _request(self, method, path, body=None, token="test-token"):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        if token is not None:
            request.add_header("X-Tutor-Token", token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_add_list_grade_delete_over_http(self):
        status, added = self._request(
            "POST", "/api/problems/user", MATH_PAYLOAD
        )
        self.assertEqual(status, 200)
        problem_id = added["problem"]["id"]
        self.assertNotIn("(x-3)(x+3)", json.dumps(added))

        status, listed = self._request("GET", "/api/problems")
        self.assertEqual(status, 200)
        self.assertNotIn("(x-3)(x+3)", json.dumps(listed))
        self.assertIn(problem_id, [p["id"] for p in listed["problems"]])

        status, graded = self._request("POST", "/api/grade", {
            "problem_id": problem_id, "answer": "(x+3)(x-3)",
        })
        self.assertEqual((status, graded["status"]), (200, "correct"))

        status, deleted = self._request(
            "POST", "/api/problems/user/delete",
            {"problem_id": problem_id},
        )
        self.assertEqual((status, deleted["deleted"]), (200, True))

    def test_invalid_input_returns_bilingual_error(self):
        status, body = self._request(
            "POST", "/api/problems/user", dict(MATH_PAYLOAD, prompt="")
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error_code"], "prompt_required")
        self.assertIn("prompt", body["error"])
        self.assertIn("問題文", body["error_ja"])

    def test_add_requires_session_token(self):
        status, _ = self._request(
            "POST", "/api/problems/user", MATH_PAYLOAD, token=None
        )
        self.assertEqual(status, 403)

    def test_storage_write_error_is_clean_503(self):
        def boom(problem):
            raise OSError("disk full (simulated)")
        self.app._user_problem_store.add = boom
        status, body = self._request(
            "POST", "/api/problems/user", MATH_PAYLOAD
        )
        self.assertEqual(status, 503)
        self.assertEqual(body["error_code"], "storage_unavailable")
        self.assertIn("保存先", body["error_ja"])

    def test_problems_response_includes_user_problems_status(self):
        status, body = self._request("GET", "/api/problems")
        self.assertEqual(status, 200)
        self.assertEqual(body["user_problems"]["state"], "ok")

    def test_delete_sample_over_http_is_rejected(self):
        status, body = self._request(
            "POST", "/api/problems/user/delete",
            {"problem_id": SAMPLE.id},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error_code"], "sample_cannot_delete")


class AddProblemUiTest(unittest.TestCase):
    def test_add_form_present_and_script_has_no_literal_newline_split(self):
        for element_id in (
            "new-prompt", "new-expected", "new-unit", "new-kind",
            "new-required-form", "new-case-sensitive", "new-hints",
            "add-problem-btn", "delete-problem-btn",
        ):
            self.assertIn(f'id="{element_id}"', _INDEX_HTML)
        # A literal newline inside a JS string would break the script.
        self.assertNotIn('split("\n")', _INDEX_HTML.replace("\\n", ""))
        self.assertIn('split("\\n")', _INDEX_HTML)


class VersionTest(unittest.TestCase):
    def test_version_matches_pyproject(self):
        text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{__version__}"', text)
        self.assertEqual(__version__, "0.2.0")


class ReviewFixRegressionTest(unittest.TestCase):
    """Regressions for the v0.2.0 third-party review must-fix list."""

    def _app(self, tmp):
        return TutorApp(
            [SAMPLE],
            LearningStore(Path(tmp) / "records.json"),
            user_problem_store=UserProblemStore(
                Path(tmp) / "user_problems.json"
            ),
        )

    def test_corrupt_backups_never_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{first corrupt", encoding="utf-8")
            first = UserProblemStore(path)
            self.assertEqual(first.status()["state"], "recovery_pending")
            first.resolve_recovery("start_fresh")
            path.write_text("{second corrupt", encoding="utf-8")
            second = UserProblemStore(path)
            self.assertNotEqual(
                first.recovered_backup, second.recovered_backup
            )
            self.assertEqual(
                first.recovered_backup.read_text(encoding="utf-8"),
                "{first corrupt",
            )
            self.assertEqual(
                second.recovered_backup.read_text(encoding="utf-8"),
                "{second corrupt",
            )

    def test_load_error_blocks_add_and_delete_and_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text("{not json", encoding="utf-8")
            with mock.patch(
                "tutor_agent.storage._move_file_aside",
                return_value=None,
            ):
                store = UserProblemStore(path)
                self.assertEqual(store.status()["state"], "load_error")
                self.assertEqual(store.list_problems(), [])
                with self.assertRaises(StorageUnavailableError):
                    store.add(build_user_problem(MATH_PAYLOAD))
                with self.assertRaises(StorageUnavailableError):
                    store.delete("user-whatever")
            # Original file untouched: not treated as empty/overwritten.
            self.assertEqual(
                path.read_text(encoding="utf-8"), "{not json"
            )

    def test_directory_path_is_load_error_not_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.mkdir()
            store = UserProblemStore(path)
            self.assertEqual(store.status()["state"], "load_error")
            with self.assertRaises(StorageUnavailableError):
                store.add(build_user_problem(MATH_PAYLOAD))
            self.assertTrue(path.is_dir())

    def test_serve_path_collisions_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "same.json"
            with self.assertRaises(ValueError):
                validate_serve_paths(data, data)
            with self.assertRaises(ValueError):
                validate_serve_paths(
                    Path(tmp) / "a.json", Path(tmp) / "b.json",
                    Path(tmp) / "a.json",
                )
            target = Path(tmp) / "real.json"
            target.write_text("{}", encoding="utf-8")
            link = Path(tmp) / "link.json"
            try:
                os.symlink(target, link)
            except (OSError, NotImplementedError):
                pass
            else:
                with self.assertRaises(ValueError):
                    validate_serve_paths(target, link)
            validate_serve_paths(
                Path(tmp) / "a.json", Path(tmp) / "b.json",
                Path(tmp) / "c.json",
            )  # distinct paths pass

    def test_ungradable_math_expected_answers_rejected(self):
        cases = [
            ("1/0", "any", "expected_answer_ungradable"),
            ("sqrt(-1)", "any", "expected_answer_ungradable"),
            ("10^400", "any", "expected_answer_ungradable"),
            ("x^100", "any", "expected_answer_ungradable"),
            ("x^2-5x+6", "factored", "expected_answer_form_mismatch"),
            ("(x-2)(x-3)", "expanded", "expected_answer_form_mismatch"),
            ("2^7", "value", "expected_answer_form_mismatch"),
        ]
        for expected, form, code in cases:
            with self.subTest(expected=expected, form=form):
                with self.assertRaises(ProblemValidationError) as ctx:
                    build_user_problem({
                        "prompt": "p", "expected_answer": expected,
                        "unit_id": "u", "kind": "math",
                        "required_form": form,
                    })
                self.assertEqual(ctx.exception.code, code)

    def test_saved_file_with_ungradable_answer_is_not_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user_problems.json"
            path.write_text(json.dumps({
                "version": 1,
                "problems": [{
                    "id": "user-bad", "unit_id": "u", "prompt": "?",
                    "expected_answer": "1/0", "kind": "math",
                }],
            }), encoding="utf-8")
            store = UserProblemStore(path)
            self.assertEqual(store.list_problems(), [])
            self.assertIsNotNone(store.recovered_backup)

    def test_grading_errors_do_not_leak_expected_answer_detail(self):
        for expected in ("1/0", "sqrt(-12345)", "secretfn(1)"):
            problem = Problem(
                id="t", unit_id="u", prompt="p",
                expected_answer=expected, kind="math",
            )
            result = grade(problem, "1")
            self.assertEqual(result.status, "undecided")
            for leaked in ("division by zero", "square root",
                           "12345", "secretfn"):
                self.assertNotIn(leaked, result.reason)

    def test_preview_huge_exact_value_does_not_overflow(self):
        preview = preview_math("(10^30)^30")
        self.assertTrue(preview["ok"])
        self.assertIsNotNone(preview["exact_value"])

    def test_non_ascii_token_is_clean_403_not_crash(self):
        class Headers(dict):
            def get(self, name, default=None):
                return super().get(name, default)
        with self.assertRaises(_HttpError) as ctx:
            _validate_token(
                Headers({"X-Tutor-Token": "あいうえお"}), "real-token"
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_delete_leaves_no_phantom_review_quest_or_weak_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            problem_id = app.add_user_problem(MATH_PAYLOAD)["problem"]["id"]
            app.grade_answer(problem_id, "(x-1)(x+9)")  # schedules review
            # Make the scheduled review due.
            records = Path(tmp) / "records.json"
            data = json.loads(records.read_text(encoding="utf-8"))
            self.assertEqual(len(data["reviews"]), 1)
            data["reviews"][0]["due_at"] = "2020-01-01T00:00:00+00:00"
            records.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(len(app.review()["due_reviews"]), 1)

            app.delete_user_problem(problem_id)
            review = app.review()
            self.assertEqual(review["due_reviews"], [])
            self.assertEqual(review["upcoming_review_count"], 0)
            self.assertNotIn(
                "my-quadratic",
                {u["unit_id"] for u in review["weak_units"]},
            )
            self.assertNotIn(
                "my-quadratic",
                {item["unit_id"] for item in app.quest(50)},
            )
            # History is kept; schedule entries are gone.
            export = app.export_records()
            self.assertEqual(len(export["summaries"]), 1)
            self.assertEqual(export["reviews"], [])
            self.assertIn("does not contain problems you added",
                          export["warning"])

    def test_ui_review_fixes_present(self):
        # Delete confirmation/status sits next to the delete button.
        self.assertIn('id="delete-problem-status"', _INDEX_HTML)
        self.assertIn('$("delete-problem-status")', _INDEX_HTML)
        self.assertNotIn(
            '$("add-problem-status").textContent = t("deleted")',
            _INDEX_HTML,
        )
        # Load-error/recovered banner + double-submit guard +
        # save-vs-refresh distinction.
        self.assertIn('id="user-problems-status"', _INDEX_HTML)
        self.assertIn("btn.disabled = true", _INDEX_HTML)
        self.assertIn("added_refresh_failed", _INDEX_HTML)
        self.assertIn("deleted_refresh_failed", _INDEX_HTML)
        # Export note says added problems are not included (EN + JA).
        self.assertIn("not the problems you added", _INDEX_HTML)
        self.assertIn("追加した問題も含まれません", _INDEX_HTML)
        # Mobile select overflow guard.
        self.assertIn("min-width: 0", _INDEX_HTML)
        self.assertIn("max-width: 100%", _INDEX_HTML)
        # Qualified wording, no absolute gitignore/never claims in UI.
        self.assertNotIn("never committed", _INDEX_HTML)
        self.assertIn("custom path may be tracked", _INDEX_HTML)
        self.assertIn("自分で作った問題や、利用が認められている問題",
                      _INDEX_HTML)


if __name__ == "__main__":
    unittest.main()
