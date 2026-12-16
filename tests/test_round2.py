"""Round-2 regression tests: exact grading, form, domain, web security,
concurrent storage, and packaged sample data."""

import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

from tutor_agent import (
    AttemptSummary,
    LearningStore,
    Problem,
    UnitProgress,
    grade,
    load_problems,
)
from tutor_agent.problems import bundled_problems_text
from tutor_agent.web import TutorApp, _INDEX_HTML, make_handler

REPO_ROOT = Path(__file__).resolve().parent.parent


def math(expected, required_form="any"):
    return Problem("p", "u", "?", expected, kind="math",
                   required_form=required_form)


class ExactGradingTest(unittest.TestCase):
    def test_tiny_difference_is_not_equivalent(self):
        result = grade(math("0"), "0.0000000001")
        self.assertEqual(result.status, "incorrect")
        self.assertTrue(result.verified)

    def test_decimal_is_exact_fraction(self):
        self.assertEqual(grade(math("0.1+0.2"), "0.3").status, "correct")
        self.assertTrue(grade(math("0.1+0.2"), "0.3").verified)

    def test_domain_difference_is_undecided(self):
        for expected, submitted in [("1", "x/x"), ("x/x", "1"),
                                    ("x", "x^2/x")]:
            result = grade(math(expected), submitted)
            self.assertEqual(result.status, "undecided", (expected, submitted))
            self.assertFalse(result.verified)
            self.assertIn("domain", result.reason)

    def test_same_domain_restriction_is_verified(self):
        result = grade(math("1/x"), "2/(2x)")
        self.assertEqual(result.status, "correct")
        self.assertTrue(result.verified)

    def test_different_restrictions_undecided(self):
        result = grade(math("(x+1)/(x+1)"), "x/x")
        self.assertEqual(result.status, "undecided")

    def test_sqrt_coefficients_exact(self):
        self.assertEqual(grade(math("2sqrt(2)"), "sqrt(8)").status, "correct")
        self.assertTrue(grade(math("2sqrt(2)"), "sqrt(8)").verified)
        self.assertEqual(
            grade(math("5+2sqrt(6)"), "(sqrt(2)+sqrt(3))^2").status, "correct"
        )

    def test_sampling_is_provisional_never_verified(self):
        result = grade(math("x"), "sqrt(x)^2")
        self.assertEqual(result.status, "correct")
        self.assertFalse(result.verified)
        self.assertTrue(result.provisional)
        wrong = grade(math("x"), "sqrt(x^2)")
        self.assertEqual(wrong.status, "incorrect")
        self.assertFalse(wrong.verified)

    def test_provisional_does_not_count_toward_mastery(self):
        unit = UnitProgress("u", attempts=2, correct=1)
        unit.record("correct", verified=False)
        unit.record("incorrect", verified=False)
        self.assertEqual((unit.attempts, unit.correct), (2, 1))
        result = grade(math("x"), "sqrt(x)^2")
        summary = AttemptSummary.from_attempt(math("x"), result)
        self.assertFalse(summary.to_sync_payload()["verified"])

    def test_pathological_expressions_fail_fast_undecided(self):
        cases = [
            "9^9^9",
            "(" * 90 + "x" + ")" * 90,
            "x^1000",
            "9" * 100,
            "(2^64)^64",
            "(x+y+z+w)^64",
            "-" * 150 + "x",
            "2^2^2^2^2^2",
        ]
        start = time.monotonic()
        for text in cases:
            result = grade(math("1"), text)
            self.assertEqual(result.status, "undecided", text[:30])
            self.assertFalse(result.verified)
        self.assertLess(time.monotonic() - start, 2.0)


class FormJudgmentTest(unittest.TestCase):
    def test_factored_required_rejects_expanded(self):
        problem = math("(x-2)(x-3)", required_form="factored")
        result = grade(problem, "x^2-5x+6")
        self.assertEqual(result.status, "incorrect")
        self.assertFalse(result.form_ok)
        self.assertIn("equivalent", result.reason)
        self.assertIn("factored", result.reason)
        self.assertEqual(grade(problem, "(x-3)(x-2)").status, "correct")

    def test_expanded_required_rejects_product(self):
        problem = math("x^2+3x+2", required_form="expanded")
        result = grade(problem, "(x+1)(x+2)")
        self.assertEqual(result.status, "incorrect")
        self.assertFalse(result.form_ok)
        self.assertEqual(grade(problem, "x^2+3x+2").status, "correct")
        self.assertEqual(grade(problem, "2+3x+x^2").status, "correct")

    def test_value_required(self):
        problem = math("128", required_form="value")
        self.assertEqual(grade(problem, "128").status, "correct")
        result = grade(problem, "2^7")
        self.assertEqual(result.status, "incorrect")
        self.assertFalse(result.form_ok)

    def test_single_variable_factor_is_not_factored(self):
        problem = math("2x+6", required_form="factored")
        self.assertFalse(grade(problem, "2(x+3)").form_ok)
        problem2 = math("x^2+x", required_form="factored")
        self.assertEqual(grade(problem2, "x(x+1)").status, "correct")

    def test_any_form_accepts_expanded(self):
        self.assertEqual(
            grade(math("(x-2)(x-3)"), "x^2-5x+6").status, "correct"
        )

    def test_required_form_validation(self):
        with self.assertRaises(ValueError):
            math("1", required_form="pretty")
        with self.assertRaises(ValueError):
            Problem("p", "u", "?", "goes", kind="english",
                    required_form="factored")


class PackagedDataTest(unittest.TestCase):
    def test_bundled_samples_match_examples(self):
        bundled = bundled_problems_text()
        self.assertIsNotNone(bundled)
        examples = (REPO_ROOT / "examples" / "sample_problems.json").read_text(
            encoding="utf-8"
        )
        self.assertEqual(json.loads(bundled), json.loads(examples))

    def test_default_load_uses_bundled_samples(self):
        problems = load_problems()
        self.assertGreaterEqual(len(problems), 8)
        forms = {p.id: p.required_form for p in problems}
        self.assertEqual(forms["math-quadratic-factor-p01"], "factored")
        self.assertEqual(forms["math-quadratic-expand-p01"], "expanded")


class ConcurrentStorageTest(unittest.TestCase):
    def _summary(self, index):
        problem = Problem("p", "u", "?", "goes", kind="english")
        return AttemptSummary.from_attempt(problem, grade(problem, "goes"))

    def test_concurrent_threads_separate_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.json"

            def worker(n):
                store = LearningStore(path)
                for i in range(10):
                    store.record(self._summary(n * 10 + i))

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(worker, range(8)))
            store = LearningStore(path)
            self.assertEqual(len(store.summaries()), 80)
            progress = store.progress_for("u")
            self.assertEqual((progress.attempts, progress.correct), (80, 80))

    def test_concurrent_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.json"
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]);"
                "from tutor_agent import LearningStore, Problem, grade,"
                " AttemptSummary;"
                "p = Problem('p','u','?','goes',kind='english');"
                "s = LearningStore(sys.argv[2]);"
                "[s.record(AttemptSummary.from_attempt(p, grade(p,'goes')))"
                " for _ in range(10)]"
            )
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", code, str(REPO_ROOT), str(path)]
                )
                for _ in range(4)
            ]
            for proc in procs:
                self.assertEqual(proc.wait(timeout=60), 0)
            store = LearningStore(path)
            self.assertEqual(len(store.summaries()), 40)
            self.assertEqual(store.progress_for("u").attempts, 40)


class WebSecurityTest(unittest.TestCase):
    TOKEN = "test-token-123"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        store = LearningStore(Path(self._tmp.name) / "records.json")
        problem = Problem(
            "factor", "math-quadratic", "Factor x^2 - 5x + 6.",
            "(x-2)(x-3)", hints=("h1",), kind="math",
            required_form="factored",
        )
        self.app = TutorApp([problem], store)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, token=self.TOKEN)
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

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host or f"127.0.0.1:{self.port}")
        for name, value in (headers or {}).items():
            conn.putheader(name, value)
        payload = None
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) else json.dumps(body)
            if isinstance(payload, str):
                payload = payload.encode()
            conn.putheader("Content-Length", str(len(payload)))
        conn.endheaders(payload)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data

    def auth(self, **extra):
        headers = {"X-Tutor-Token": self.TOKEN}
        headers.update(extra)
        return headers

    def test_page_embeds_token_and_i18n(self):
        status, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = data.decode()
        self.assertIn(self.TOKEN, text)
        self.assertIn("今日のクエスト", text)
        self.assertIn('name="viewport"', text)
        # Problem-switch reset clears every per-problem field.
        for snippet in ('$("answer").value = ""',
                        '$("include-answer").checked = false',
                        '$("support-used").checked = false',
                        '$("self-eval").value = ""',
                        "hintsShown = 0"):
            self.assertIn(snippet, text)

    def test_api_requires_token(self):
        self.assertEqual(self.request("GET", "/api/problems")[0], 403)
        status, _ = self.request(
            "GET", "/api/problems", headers={"X-Tutor-Token": "wrong"}
        )
        self.assertEqual(status, 403)
        status, data = self.request(
            "GET", "/api/problems", headers=self.auth()
        )
        self.assertEqual(status, 200)
        self.assertNotIn("(x-2)(x-3)", data.decode())

    def test_bad_host_rejected(self):
        status, _ = self.request(
            "GET", "/api/problems", headers=self.auth(),
            host="evil.example.com",
        )
        self.assertEqual(status, 403)
        status, _ = self.request(
            "GET", "/api/problems", headers=self.auth(),
            host="127.0.0.1:9999",
        )
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/", host="evil.example.com")
        self.assertEqual(status, 403)

    def test_bad_origin_and_referer_rejected(self):
        for name in ("Origin", "Referer"):
            status, _ = self.request(
                "POST", "/api/grade",
                body={"problem_id": "factor", "answer": "(x-2)(x-3)"},
                headers=self.auth(**{
                    "Content-Type": "application/json",
                    name: "http://evil.example.com",
                }),
            )
            self.assertEqual(status, 403, name)

    def test_content_type_strict(self):
        for content_type in ("text/plain", "application/x-www-form-urlencoded"):
            status, _ = self.request(
                "POST", "/api/grade",
                body={"problem_id": "factor", "answer": "(x-2)(x-3)"},
                headers=self.auth(**{"Content-Type": content_type}),
            )
            self.assertEqual(status, 415, content_type)
        status, data = self.request(
            "POST", "/api/grade",
            body={"problem_id": "factor", "answer": "x^2-5x+6"},
            headers=self.auth(**{
                "Content-Type": "application/json; charset=utf-8",
                "Origin": f"http://127.0.0.1:{self.port}",
            }),
        )
        self.assertEqual(status, 200)
        result = json.loads(data)
        self.assertEqual(result["status"], "incorrect")
        self.assertFalse(result["form_ok"])

    def test_method_not_allowed_and_export_requires_token(self):
        self.assertEqual(self.request("PUT", "/api/grade")[0], 405)
        self.assertEqual(self.request("GET", "/api/export")[0], 403)


if __name__ == "__main__":
    unittest.main()


class IndexHtmlScriptTest(unittest.TestCase):
    def test_no_literal_newline_inside_js_string(self):
        # Regression: a Python "\n" inside the embedded JS string
        # produced a literal newline in the served script, which is a
        # JS syntax error and left the problem list empty in CI E2E.
        self.assertIn(r'+ "\n\n" + data.draft', _INDEX_HTML)


class FormMismatchDisplayTest(unittest.TestCase):
    def test_equivalent_message_only_for_math_form(self):
        # x^2-5x+7 is neither equivalent nor factored: form_ok is False,
        # but the UI must not claim equivalence. Only method == math_form
        # (equivalent, wrong form) may show the form_mismatch message.
        self.assertIn('data.method === "math_form"', _INDEX_HTML)
        self.assertNotIn('data.form_ok === false', _INDEX_HTML)
        problem = math("(x-2)(x-3)", required_form="factored")
        self.assertEqual(grade(problem, "x^2-5x+6").method, "math_form")
        wrong = grade(problem, "x^2-5x+7")
        self.assertEqual((wrong.status, wrong.method, wrong.form_ok),
                         ("incorrect", "math_exact", False))
