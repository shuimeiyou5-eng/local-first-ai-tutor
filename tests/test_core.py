import io
import json
import unittest
import urllib.error
import urllib.request

from tutor_agent import (
    AttemptSummary,
    CopyPasteAdapter,
    OllamaAdapter,
    OllamaUnavailableError,
    Problem,
    UnitProgress,
    grade,
    plan_quest,
    preview_math,
    route_tier,
)

FACTOR = Problem(
    id="math-quadratic-factor-p01",
    unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.",
    expected_answer="(x-2)(x-3)",
    hints=("Find two numbers that multiply to 6 and add to -5.",),
    kind="math",
)
ENGLISH = Problem(
    id="english-grammar-p01",
    unit_id="english-grammar",
    prompt="Choose the correct word: She ___ to school by bus. (go / goes)",
    expected_answer="goes",
    kind="english",
)


class MathGradingTest(unittest.TestCase):
    def test_factor_order_does_not_matter(self):
        result = grade(FACTOR, "(x-3)(x-2)")
        self.assertEqual(result.status, "correct")
        self.assertTrue(result.verified)

    def test_expanded_form_is_equivalent(self):
        self.assertEqual(grade(FACTOR, "x^2-5x+6").status, "correct")

    def test_implicit_multiplication_and_spacing(self):
        self.assertEqual(grade(FACTOR, "( x - 2 ) ( x - 3 )").status, "correct")

    def test_power_equals_value(self):
        problem = Problem("p", "u", "Simplify 2^3*2^4.", "2^7", kind="math")
        self.assertEqual(grade(problem, "128").status, "correct")
        self.assertEqual(grade(problem, "2**7").status, "correct")

    def test_fraction_equals_decimal(self):
        problem = Problem("p", "u", "Simplify 2/4.", "1/2", kind="math")
        self.assertEqual(grade(problem, "0.5").status, "correct")
        self.assertEqual(grade(problem, "2/4").status, "correct")

    def test_wrong_answer_is_incorrect_and_verified(self):
        result = grade(FACTOR, "(x-1)(x-6)")
        self.assertEqual(result.status, "incorrect")
        self.assertTrue(result.verified)
        self.assertFalse(result.correct)

    def test_garbage_is_undecided_not_incorrect(self):
        result = grade(FACTOR, "I don't know")
        self.assertEqual(result.status, "undecided")
        self.assertFalse(result.verified)

    def test_unsupported_notation_is_undecided(self):
        self.assertEqual(grade(FACTOR, "sin(x)").status, "undecided")
        self.assertEqual(grade(FACTOR, "x=2").status, "undecided")

    def test_division_by_zero_everywhere_is_undecided(self):
        problem = Problem("p", "u", "Simplify.", "1/(x-x)", kind="math")
        self.assertEqual(grade(problem, "1").status, "undecided")

    def test_unparseable_expected_answer_is_undecided(self):
        problem = Problem("p", "u", "?", "the answer is 42", kind="math")
        result = grade(problem, "42")
        self.assertEqual(result.status, "undecided")
        self.assertIn("configuration", result.reason)

    def test_accepted_answers(self):
        problem = Problem(
            "p", "u", "Simplify 2^7.", "2^7",
            kind="math", accepted_answers=("128",),
        )
        self.assertEqual(grade(problem, "128").status, "correct")


class EnglishGradingTest(unittest.TestCase):
    def test_outer_whitespace_trimmed(self):
        self.assertEqual(grade(ENGLISH, "  goes \n").status, "correct")

    def test_case_is_significant_by_default(self):
        self.assertEqual(grade(ENGLISH, "Goes").status, "incorrect")

    def test_case_insensitive_when_configured(self):
        problem = Problem(
            "p", "u", "?", "goes", kind="english", case_sensitive=False
        )
        self.assertEqual(grade(problem, "GOES").status, "correct")

    def test_internal_spaces_are_significant(self):
        problem = Problem(
            "p", "u", "?", "She goes to school.", kind="english"
        )
        self.assertEqual(grade(problem, "Shegoestoschool.").status, "incorrect")
        # Runs of whitespace collapse to one space.
        self.assertEqual(
            grade(problem, "She  goes   to school.").status, "correct"
        )

    def test_punctuation_is_significant(self):
        problem = Problem(
            "p", "u", "?", "She goes to school.", kind="english"
        )
        self.assertEqual(grade(problem, "She goes to school").status, "incorrect")


class UndecidedTest(unittest.TestCase):
    def test_empty_answer_is_undecided(self):
        for answer in ("", "   ", "\n"):
            result = grade(FACTOR, answer)
            self.assertEqual(result.status, "undecided")
            self.assertFalse(result.verified)

    def test_summary_carries_status_and_never_the_answer(self):
        result = grade(FACTOR, "garbage!!")
        summary = AttemptSummary.from_attempt(FACTOR, result, hints_used=1)
        payload = summary.to_sync_payload()
        self.assertEqual(payload["status"], "undecided")
        self.assertFalse(payload["correct"])
        self.assertNotIn("answer", payload)
        self.assertNotIn("garbage", json.dumps(payload))

    def test_undecided_does_not_change_mastery(self):
        unit = UnitProgress("math-quadratic", attempts=2, correct=1)
        unit.record("undecided")
        self.assertEqual((unit.attempts, unit.correct), (2, 1))


class QuestTest(unittest.TestCase):
    def test_weakest_unit_first(self):
        units = [
            UnitProgress("math-quadratic", attempts=10, correct=9),
            UnitProgress("english-grammar", attempts=10, correct=3),
            UnitProgress("math-exponent", attempts=0, correct=0),
        ]
        quest = plan_quest(units, minutes_budget=50, item_minutes=25)
        self.assertEqual(
            [item.unit_id for item in quest],
            ["math-exponent", "english-grammar"],
        )
        self.assertEqual([item.minutes for item in quest], [25, 25])

    def test_short_budget_still_plans(self):
        units = [UnitProgress("a", attempts=4, correct=1), UnitProgress("b")]
        quest = plan_quest(units, minutes_budget=10)
        self.assertEqual(len(quest), 1)
        self.assertEqual(quest[0].minutes, 10)

    def test_budget_split_evenly(self):
        units = [UnitProgress(name) for name in ("a", "b", "c")]
        quest = plan_quest(units, minutes_budget=60, item_minutes=25)
        self.assertEqual([item.minutes for item in quest], [20, 20, 20])

    def test_zero_budget_no_quest(self):
        self.assertEqual(plan_quest([UnitProgress("a")], minutes_budget=0), [])

    def test_invalid_arguments_raise(self):
        with self.assertRaises(ValueError):
            plan_quest([UnitProgress("a")], minutes_budget=-5)
        with self.assertRaises(ValueError):
            plan_quest([UnitProgress("a")], minutes_budget=10.5)
        with self.assertRaises(ValueError):
            plan_quest([UnitProgress("a")], minutes_budget=10, item_minutes=0)
        with self.assertRaises(ValueError):
            plan_quest(
                [UnitProgress("a"), UnitProgress("a")], minutes_budget=10
            )


class InvalidInputTest(unittest.TestCase):
    def test_problem_validation(self):
        with self.assertRaises(ValueError):
            Problem("", "u", "prompt", "answer")
        with self.assertRaises(ValueError):
            Problem("p", "u", "prompt", "answer", kind="chemistry")
        with self.assertRaises(ValueError):
            Problem("p", "u", "prompt", " ")
        with self.assertRaises(ValueError):
            Problem("p", "u", "prompt", "answer", hints=("",))

    def test_unit_progress_validation(self):
        with self.assertRaises(ValueError):
            UnitProgress("u", attempts=1, correct=2)
        with self.assertRaises(ValueError):
            UnitProgress("u", attempts=-1)
        with self.assertRaises(ValueError):
            UnitProgress("u", attempts=1.5)

    def test_hints_used_validation(self):
        result = grade(FACTOR, "(x-2)(x-3)")
        with self.assertRaises(ValueError):
            AttemptSummary.from_attempt(FACTOR, result, hints_used=-1)

    def test_grade_type_validation(self):
        with self.assertRaises(TypeError):
            grade(FACTOR, 42)
        with self.assertRaises(TypeError):
            grade("not a problem", "x")

    def test_route_tier(self):
        self.assertEqual(route_tier("question"), "light")
        self.assertEqual(route_tier("explanation"), "medium")
        self.assertEqual(route_tier("material_creation"), "medium")
        self.assertEqual(route_tier("question", disagreement=True), "giant")
        # Unknown kinds fall back to light (documented behavior).
        self.assertEqual(route_tier("something-new"), "light")


class CopyPastePrivacyTest(unittest.TestCase):
    def test_answer_not_included_by_default(self):
        text = CopyPasteAdapter().build_request(FACTOR, submitted="(x-1)(x-6)")
        self.assertNotIn("(x-1)(x-6)", text)
        self.assertIn("draft", text)
        self.assertIn("not a final grade", text)

    def test_answer_included_only_on_opt_in_with_warning(self):
        text = CopyPasteAdapter().build_request(
            FACTOR, submitted="(x-1)(x-6)", include_answer=True
        )
        self.assertIn("(x-1)(x-6)", text)
        self.assertIn("WARNING", text)
        self.assertIn("external AI service", text)

    def test_opt_in_requires_an_answer(self):
        with self.assertRaises(ValueError):
            CopyPasteAdapter().build_request(FACTOR, include_answer=True)


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _FakeOpener:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request.full_url, timeout))
        if self.error is not None:
            raise self.error
        return _FakeResponse(json.dumps(self.payload).encode("utf-8"))


class OllamaAdapterTest(unittest.TestCase):
    def test_non_loopback_hosts_rejected(self):
        for host in ("example.com", "0.0.0.0", "192.168.1.10", ""):
            with self.assertRaises(ValueError):
                OllamaAdapter(model="m", host=host)

    def test_loopback_hosts_accepted(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            OllamaAdapter(model="m", host=host, opener=_FakeOpener({}))

    def test_default_opener_disables_proxies_and_redirects(self):
        adapter = OllamaAdapter(model="m")
        handlers = adapter.opener.handlers
        # ProxyHandler({}) registers no proxy methods, so build_opener
        # drops it and no environment proxy can forward the request.
        proxy_handlers = [
            h for h in handlers if isinstance(h, urllib.request.ProxyHandler)
        ]
        self.assertTrue(all(h.proxies == {} for h in proxy_handlers))
        redirect_handlers = [
            h for h in handlers if type(h).__name__ == "_NoRedirectHandler"
        ]
        self.assertTrue(redirect_handlers)
        with self.assertRaises(OllamaUnavailableError):
            redirect_handlers[0].redirect_request(
                None, None, 302, "Found", {}, "https://example.com/"
            )

    def test_generate_uses_loopback_url_and_returns_draft(self):
        opener = _FakeOpener({"response": "draft text"})
        adapter = OllamaAdapter(model="m", opener=opener)
        self.assertEqual(adapter.generate("explain"), "draft text")
        self.assertEqual(
            opener.requests[0][0], "http://127.0.0.1:11434/api/generate"
        )

    def test_unavailable_server_raises_clear_error(self):
        opener = _FakeOpener(error=urllib.error.URLError("refused"))
        adapter = OllamaAdapter(model="m", opener=opener)
        with self.assertRaises(OllamaUnavailableError):
            adapter.generate("explain")
        self.assertFalse(adapter.is_available())

    def test_oversized_response_rejected(self):
        class BigOpener:
            def open(self, request, timeout=None):
                return _FakeResponse(b"x" * 1_000_001)

        adapter = OllamaAdapter(model="m", opener=BigOpener())
        with self.assertRaises(OllamaUnavailableError):
            adapter.generate("explain")


class SqrtAndPreviewTest(unittest.TestCase):
    def test_sqrt_equivalence(self):
        problem = Problem("p", "u", "Simplify sqrt(9).", "3", kind="math")
        self.assertEqual(grade(problem, "sqrt(9)").status, "correct")
        problem2 = Problem("p", "u", "?", "sqrt(2)", kind="math")
        self.assertEqual(grade(problem2, "2^0.5").status, "correct")
        self.assertEqual(grade(problem2, "1.414").status, "incorrect")

    def test_sqrt_of_negative_is_undecided(self):
        problem = Problem("p", "u", "?", "1", kind="math")
        self.assertEqual(grade(problem, "sqrt(-1)").status, "undecided")

    def test_other_functions_still_undecided(self):
        self.assertEqual(grade(FACTOR, "sin(x)").status, "undecided")

    def test_preview(self):
        preview = preview_math("sqrt(9)+1/2")
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["value"], 3.5)
        preview = preview_math("(x-2)(x-3)")
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["variables"], ["x"])
        self.assertFalse(preview_math("hello world")["ok"])
        self.assertFalse(preview_math("")["ok"])


class SummaryContextFieldsTest(unittest.TestCase):
    def test_context_fields_in_payload(self):
        result = grade(FACTOR, "(x-2)(x-3)")
        summary = AttemptSummary.from_attempt(
            FACTOR, result, hints_used=2, duration_seconds=95,
            mode="study", first_attempt=False, diagram_viewed=True,
            self_declared_support=True, self_evaluation=2,
        )
        payload = summary.to_sync_payload()
        self.assertEqual(payload["mode"], "study")
        self.assertEqual(payload["duration_seconds"], 95)
        self.assertFalse(payload["first_attempt"])
        self.assertTrue(payload["diagram_viewed"])
        self.assertTrue(payload["self_declared_support"])
        self.assertEqual(payload["self_evaluation"], 2)

    def test_context_validation(self):
        result = grade(FACTOR, "(x-2)(x-3)")
        with self.assertRaises(ValueError):
            AttemptSummary.from_attempt(FACTOR, result, mode="exam")
        with self.assertRaises(ValueError):
            AttemptSummary.from_attempt(FACTOR, result, self_evaluation=5)
        with self.assertRaises(ValueError):
            AttemptSummary.from_attempt(FACTOR, result, duration_seconds=-1)



class CopyPasteLanguageTest(unittest.TestCase):
    def test_japanese_ui_requests_japanese_answer(self):
        text = CopyPasteAdapter().build_request(FACTOR, language="ja")
        self.assertIn("Answer in Japanese.", text)

    def test_unknown_language_rejected(self):
        with self.assertRaises(ValueError):
            CopyPasteAdapter().build_request(FACTOR, language="fr")

if __name__ == "__main__":
    unittest.main()
