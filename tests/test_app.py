import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tutor_agent import (
    AttemptSummary,
    LearningStore,
    OllamaUnavailableError,
    Problem,
    grade,
    load_problems,
    problems_from_data,
)
from tutor_agent.web import TutorApp, make_server

REPO_ROOT = Path(__file__).resolve().parent.parent

FACTOR = Problem(
    id="factor",
    unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.",
    expected_answer="(x-2)(x-3)",
    hints=("hint one", "hint two"),
    kind="math",
)
ENGLISH = Problem(
    id="english",
    unit_id="english-grammar",
    prompt="She ___ to school. (go / goes)",
    expected_answer="goes",
    kind="english",
)


class ProblemLoadingTest(unittest.TestCase):
    def test_bundled_samples_load_and_grade(self):
        problems = load_problems(REPO_ROOT / "examples" / "sample_problems.json")
        self.assertGreaterEqual(len(problems), 8)
        kinds = {p.kind for p in problems}
        self.assertIn("math", kinds)
        self.assertIn("english", kinds)
        for problem in problems:
            # Every sample's own expected answer must grade correct.
            self.assertEqual(
                grade(problem, problem.expected_answer).status, "correct",
                problem.id,
            )

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            problems_from_data([])
        with self.assertRaises(ValueError):
            problems_from_data([{"id": "p"}])  # missing keys
        with self.assertRaises(ValueError):
            problems_from_data([{
                "id": "p", "unit_id": "u", "prompt": "?", 
                "expected_answer": "a", "surprise": True,
            }])
        with self.assertRaises(ValueError):
            problems_from_data([
                {"id": "p", "unit_id": "u", "prompt": "?", "expected_answer": "a"},
                {"id": "p", "unit_id": "u", "prompt": "?", "expected_answer": "b"},
            ])
        with self.assertRaises(ValueError):
            problems_from_data([{
                "id": "p", "unit_id": "u", "prompt": "?",
                "expected_answer": "a", "hints": "not a list",
            }])


class StorageTest(unittest.TestCase):
    def test_roundtrip_in_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "records.json"
            store = LearningStore(path)
            result = grade(FACTOR, "(x-3)(x-2)")
            store.record(AttemptSummary.from_attempt(FACTOR, result, hints_used=1))
            result = grade(ENGLISH, "go")
            store.record(AttemptSummary.from_attempt(ENGLISH, result))

            reloaded = LearningStore(path)
            self.assertEqual(len(reloaded.summaries()), 2)
            progress = {u.unit_id: u for u in reloaded.unit_progress()}
            self.assertEqual(progress["math-quadratic"].correct, 1)
            self.assertEqual(progress["english-grammar"].attempts, 1)
            self.assertEqual(
                [u.unit_id for u in reloaded.weak_units()], ["english-grammar", "math-quadratic"]
            )
            # Stored file must not contain submitted answers.
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("(x-3)(x-2)", text)

    def test_corrupt_file_is_backed_up_not_destroyed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.json"
            path.write_text("{not json", encoding="utf-8")
            store = LearningStore(path)
            self.assertEqual(store.summaries(), [])
            self.assertIsNotNone(store.recovered_backup)
            self.assertTrue(store.recovered_backup.is_file())
            self.assertEqual(
                store.recovered_backup.read_text(encoding="utf-8"), "{not json"
            )


class WebAppLogicTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(Path(self._tmp.name) / "records.json")
        self.app = TutorApp([FACTOR, ENGLISH], self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def test_problem_list_never_exposes_expected_answers(self):
        payload = json.dumps(self.app.list_problems())
        self.assertNotIn("(x-2)(x-3)", payload)
        self.assertNotIn("expected_answer", payload)
        self.assertNotIn("accepted_answers", payload)
        self.assertNotIn("hint one", payload)

    def test_grading_endpoint_logic_records_summary(self):
        result = self.app.grade_answer(
            "factor", "(x-3)(x-2)", hints_used=1, mode="study"
        )
        self.assertEqual(result["status"], "correct")
        self.assertTrue(result["verified"])
        self.assertEqual(len(self.store.summaries()), 1)

    def test_undecided_through_app(self):
        result = self.app.grade_answer("factor", "???")
        self.assertEqual(result["status"], "undecided")

    def test_hint_reveal_is_staged_and_validated(self):
        self.assertEqual(self.app.hint("factor", 0)["hint"], "hint one")
        self.assertIsNone(self.app.hint("factor", 5)["hint"])
        with self.assertRaises(ValueError):
            self.app.hint("factor", -1)
        with self.assertRaises(KeyError):
            self.app.hint("nope", 0)

    def test_short_quest_and_review(self):
        self.app.grade_answer("english", "go")
        quest = self.app.quest(10)
        self.assertEqual(len(quest), 1)
        self.assertEqual(quest[0]["minutes"], 10)
        review = self.app.review()
        self.assertEqual(review["weak_units"][0]["unit_id"], "english-grammar")
        # The wrong answer scheduled a review for tomorrow: hidden for now.
        self.assertEqual(review["due_reviews"], [])
        self.assertEqual(review["upcoming_review_count"], 1)

    def test_copy_paste_privacy_through_app(self):
        result = self.app.copy_paste_request(
            "factor", answer="(x-1)(x-6)", include_answer=False
        )
        self.assertNotIn("(x-1)(x-6)", result["request"])
        self.assertFalse(result["includes_answer"])

    def test_ollama_unavailable_is_reported_not_faked(self):
        class DownAdapter:
            def generate(self, prompt):
                raise OllamaUnavailableError("connection refused")

        app = TutorApp(
            [FACTOR], self.store, ollama_factory=lambda model: DownAdapter()
        )
        result = app.ollama_explain("factor", "some-model")
        self.assertFalse(result["available"])
        self.assertIn("unavailable", result["message"])

    def test_server_refuses_non_loopback_bind(self):
        with self.assertRaises(ValueError):
            make_server(self.app, host="0.0.0.0", port=0)

    def test_viewing_and_hints_create_no_record(self):
        self.app.list_problems()
        self.app.hint("factor", 0, mode="study")
        self.app.preview("factor", "(x-2)(x-3)")
        self.assertEqual(self.store.summaries(), [])

    def test_hints_rejected_outside_study_mode(self):
        with self.assertRaises(ValueError):
            self.app.hint("factor", 0, mode="practice")
        with self.assertRaises(ValueError):
            self.app.grade_answer(
                "factor", "(x-2)(x-3)", hints_used=1, mode="mock"
            )

    def test_first_attempt_flag_and_review_ladder(self):
        first = self.app.grade_answer("factor", "(x-1)(x-6)")
        self.assertTrue(first["first_attempt"])
        self.assertEqual(first["next_review_days"], 1)
        second = self.app.grade_answer("factor", "(x-2)(x-3)")
        self.assertFalse(second["first_attempt"])
        self.assertEqual(second["next_review_days"], 3)

    def test_export_has_warning_and_no_answers(self):
        self.app.grade_answer("factor", "(x-1)(x-6)")
        export = self.app.export_records()
        self.assertIn("personal data", export["warning"])
        self.assertNotIn("(x-1)(x-6)", json.dumps(export))
        self.assertEqual(len(export["summaries"]), 1)

    def test_manual_review_schedule_validation(self):
        entry = self.app.schedule_review("factor", 7)
        self.assertEqual(entry["interval_days"], 7)
        with self.assertRaises(ValueError):
            self.app.schedule_review("factor", 2)


class CheckPublicTest(unittest.TestCase):
    def _load_scanner(self):
        spec = importlib.util.spec_from_file_location(
            "check_public", REPO_ROOT / "scripts" / "check_public.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_scanner_passes_on_repository(self):
        scanner = self._load_scanner()
        self.assertEqual(scanner.scan_tree(REPO_ROOT), [])

    def test_scanner_flags_secrets_and_emails(self):
        scanner = self._load_scanner()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "leak.txt").write_text(
                "token = 'ghp_" + "A" * 30 + "'\n",
                encoding="utf-8",
            )
            findings = scanner.scan_tree(root)
            self.assertTrue(any("GitHub token" in f for f in findings))
            # A real-looking email domain is flagged. The address is
            # assembled dynamically so this test file itself stays clean.
            fake_email = "person" + "@" + "school.ac.jp"
            (root / "mail.txt").write_text(
                f"mail me at {fake_email}\n", encoding="utf-8"
            )
            findings = scanner.scan_tree(root)
            self.assertTrue(any("email address" in f for f in findings))
            # Findings must not echo the secret value.
            self.assertNotIn("ghp_" + "A" * 30, "\n".join(findings))


if __name__ == "__main__":
    unittest.main()
