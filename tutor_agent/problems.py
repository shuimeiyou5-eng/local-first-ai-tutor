"""Loading and validating problem sets.

Problem files are JSON: a list of objects with ``id``, ``unit_id``,
``prompt``, ``expected_answer`` and optional ``hints``, ``kind``
(``"math"`` / ``"english"`` / ``"exact"``), ``accepted_answers`` and
``case_sensitive`` and ``required_form``. Validation is strict so a malformed file fails loudly
at load time instead of mis-grading a learner later.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any, Optional, Union

import uuid

from dataclasses import replace

from .core import Problem, grade, preview_math

_ALLOWED_KEYS = {
    "id",
    "unit_id",
    "prompt",
    "expected_answer",
    "hints",
    "kind",
    "accepted_answers",
    "case_sensitive",
    "required_form",
}
_REQUIRED_KEYS = {"id", "unit_id", "prompt", "expected_answer"}


def problems_from_data(data: Any) -> list[Problem]:
    """Validate already-parsed JSON data and build Problem objects."""
    if not isinstance(data, list) or not data:
        raise ValueError("problem set must be a non-empty JSON list")
    problems: list[Problem] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(data):
        where = f"problem #{index}"
        if not isinstance(entry, dict):
            raise ValueError(f"{where}: each problem must be an object")
        unknown = set(entry) - _ALLOWED_KEYS
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
        missing = _REQUIRED_KEYS - set(entry)
        if missing:
            raise ValueError(f"{where}: missing keys {sorted(missing)}")
        for key in ("hints", "accepted_answers"):
            if key in entry and not isinstance(entry[key], list):
                raise ValueError(f"{where}: {key} must be a list of strings")
        try:
            problem = Problem(
                id=entry["id"],
                unit_id=entry["unit_id"],
                prompt=entry["prompt"],
                expected_answer=entry["expected_answer"],
                hints=tuple(entry.get("hints", ())),
                kind=entry.get("kind", "exact"),
                accepted_answers=tuple(entry.get("accepted_answers", ())),
                case_sensitive=entry.get("case_sensitive", True),
                required_form=entry.get("required_form", "any"),
            )
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{where}: {exc}") from exc
        if problem.id in seen_ids:
            raise ValueError(f"{where}: duplicate problem id {problem.id!r}")
        seen_ids.add(problem.id)
        problems.append(problem)
    return problems


def bundled_problems_text() -> Optional[str]:
    """Text of the sample problems shipped inside the package.

    Uses importlib.resources so an installed package finds its samples
    without a repository checkout. Returns None if unavailable.
    """
    try:
        resource = resources.files("tutor_agent").joinpath(
            "data", "sample_problems.json"
        )
        return resource.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, OSError, TypeError):
        return None


def default_problems_path() -> Optional[Path]:
    """Find sample problems on disk (working dir, then repo layout)."""
    candidates = [
        Path.cwd() / "examples" / "sample_problems.json",
        Path(__file__).resolve().parent.parent
        / "examples"
        / "sample_problems.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_problems(path: Union[str, Path, None] = None) -> list[Problem]:
    """Load and validate a problem set from a JSON file."""
    if path is None:
        # Prefer the samples packaged with the installed distribution;
        # fall back to a repository checkout's examples/ directory.
        text = bundled_problems_text()
        if text is not None:
            return _parse_problem_text(text, "bundled sample problems")
        resolved = default_problems_path()
        if resolved is None:
            raise FileNotFoundError(
                "sample problems not found; pass a problem file path explicitly"
            )
    else:
        resolved = Path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(f"cannot read problem file {resolved}: {exc}") from exc
    return _parse_problem_text(text, str(resolved))


def _parse_problem_text(text: str, source: str) -> list[Problem]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"problem file {source} is not valid JSON: {exc}") from exc
    return problems_from_data(data)


# ---------------------------------------------------------------------------
# User-added problems (created from the local web UI)
# ---------------------------------------------------------------------------

#: Hard limits for user-added problems. They keep the local JSON file and
#: request bodies bounded; the web UI shows the same limits.
MAX_USER_PROBLEMS = 500
MAX_PROMPT_CHARS = 2_000
MAX_EXPECTED_ANSWER_CHARS = 1_000
MAX_UNIT_CHARS = 100
MAX_HINTS = 10
MAX_HINT_CHARS = 500

_USER_PROBLEM_KEYS = {
    "prompt",
    "expected_answer",
    "unit_id",
    "kind",
    "hints",
    "required_form",
    "case_sensitive",
}
_USER_KINDS = ("math", "english", "exact")
_USER_REQUIRED_FORMS = ("any", "factored", "expanded", "value")


class ProblemValidationError(ValueError):
    """Invalid user-problem input, with a stable machine-readable code.

    The web layer maps ``code`` to a clear English/Japanese message; the
    exception text itself is English.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _clean_text(
    value: object,
    *,
    code_prefix: str,
    label: str,
    max_chars: int,
    allow_newlines: bool = False,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProblemValidationError(
            f"{code_prefix}_required", f"{label} is required"
        )
    text = value.strip()
    if len(text) > max_chars:
        raise ProblemValidationError(
            f"{code_prefix}_too_long",
            f"{label} must be at most {max_chars} characters",
        )
    for ch in text:
        if ord(ch) < 32 and not (allow_newlines and ch in "\n\t"):
            raise ProblemValidationError(
                f"{code_prefix}_invalid",
                f"{label} contains control characters",
            )
    return text


_UNIT_SUFFIXES = (
    "cm", "mm", "km", "kg", "mg", "ml", "min", "sec", "yen",
)

def _looks_like_unit_answer(expected: str) -> bool:
    """True for unit-bearing math answers the grader cannot honour.

    The math grammar reads letters as variables, so "5 cm" would be
    read as 5*c*m and "5cm" likewise -- never as five centimetres.
    A number followed by a spaced letter group, or by a common unit
    suffix, is therefore rejected at registration instead of
    registering a problem whose intended answer cannot be graded.
    Plain algebra such as "5x" or "5xy" is unaffected.
    """
    text = expected.strip()
    if re.search(r"\d\s+[A-Za-z]+$", text):
        return True
    match = re.search(r"\d([A-Za-z]+)$", text)
    return bool(match) and match.group(1).lower() in _UNIT_SUFFIXES


def validate_user_problem_limits(problem: Problem) -> None:
    """The single shared validation path for user problems.

    Both fresh UI input (build_user_problem) and the saved
    user-problem file (UserProblemStore load) end here, so limits,
    hints, accepted answers and kind/form/case consistency are judged
    identically from either source. Intentional differences are only
    outside this function: the UI generates the ``user-<uuid>`` id and
    has no accepted-answers field, while the file must already carry
    a ``user-`` id and may carry accepted answers (validated here the
    same way as the expected answer).
    """
    if problem.kind not in _USER_KINDS:
        raise ProblemValidationError(
            "kind_invalid", "kind must be 'math', 'english' or 'exact'")
    if problem.required_form not in _USER_REQUIRED_FORMS:
        raise ProblemValidationError(
            "required_form_invalid",
            "required form must be 'any', 'factored', 'expanded' or 'value'")
    if problem.required_form != "any" and problem.kind != "math":
        raise ProblemValidationError(
            "required_form_math_only",
            "a required answer form applies to math problems only")
    if not isinstance(problem.case_sensitive, bool):
        raise ProblemValidationError(
            "case_sensitive_invalid", "case_sensitive must be true or false")
    if not problem.case_sensitive and problem.kind != "english":
        raise ProblemValidationError(
            "case_sensitive_english_only",
            "case-insensitive grading applies to English problems only")
    # Stored values must already be in cleaned form (no surrounding
    # whitespace/control characters), exactly as UI input is cleaned.
    for value, prefix, label, limit, newlines in (
        (problem.prompt, "prompt", "prompt", MAX_PROMPT_CHARS, True),
        (problem.expected_answer, "expected_answer", "expected answer",
         MAX_EXPECTED_ANSWER_CHARS, False),
        (problem.unit_id, "unit", "unit", MAX_UNIT_CHARS, False),
    ):
        if _clean_text(value, code_prefix=prefix, label=label,
                       max_chars=limit, allow_newlines=newlines) != value:
            raise ProblemValidationError(
                f"{prefix}_invalid",
                f"{label} has surrounding whitespace or control characters")
    if len(problem.hints) > MAX_HINTS:
        raise ProblemValidationError(
            "too_many_hints", f"at most {MAX_HINTS} hints are allowed"
        )
    for hint in problem.hints:
        if _clean_text(
            hint, code_prefix="hint", label="hint",
            max_chars=MAX_HINT_CHARS, allow_newlines=True,
        ) != hint:
            raise ProblemValidationError(
                "hint_invalid", "a hint has surrounding whitespace")
    if len(problem.accepted_answers) > MAX_HINTS:
        raise ProblemValidationError(
            "too_many_accepted_answers",
            f"at most {MAX_HINTS} accepted answers are allowed",
        )
    for accepted in problem.accepted_answers:
        if _clean_text(
            accepted, code_prefix="expected_answer",
            label="accepted answer", max_chars=MAX_EXPECTED_ANSWER_CHARS,
        ) != accepted:
            raise ProblemValidationError(
                "expected_answer_invalid",
                "an accepted answer has surrounding whitespace")
    if problem.kind == "math":
        # Registration uses exactly the grading criteria: every stored
        # expected/accepted answer must grade as correct against itself
        # (including the required form). This rejects undefined answers
        # (1/0, sqrt(-1)), answers the checker cannot decide (resource
        # caps), and a required form the expected answer itself does
        # not satisfy -- all of which would otherwise register a
        # problem nobody can ever answer correctly. The same check
        # runs when the saved file is loaded, so hand-edited files
        # cannot smuggle in ungradable problems either.
        for expected in problem.all_expected:
            if _looks_like_unit_answer(expected):
                raise ProblemValidationError(
                    "expected_answer_units_unsupported",
                    "math answers with units (such as '5 cm') are not "
                    "supported: the checker reads letters as variables. "
                    "Register the plain value as math, or use exact "
                    "text kind for an answer that includes a unit")
            if not preview_math(expected)["ok"]:
                raise ProblemValidationError(
                    "expected_answer_unparseable",
                    "the expected answer cannot be read as a math "
                    "expression; check the notation (for example "
                    "x^2-5x+6 or (x-2)(x-3))",
                )
            single = replace(
                problem, expected_answer=expected, accepted_answers=()
            )
            result = grade(single, expected)
            if result.status != "correct":
                if result.method == "math_form" or result.form_ok is False:
                    raise ProblemValidationError(
                        "expected_answer_form_mismatch",
                        "the expected answer itself is not in the "
                        "required form; change the expected answer or "
                        "the required form",
                    )
                raise ProblemValidationError(
                    "expected_answer_ungradable",
                    "the expected answer cannot be graded as correct "
                    "(it may be undefined or too complex to check); "
                    "change it to an answer the checker can verify",
                )


def build_user_problem(payload: object) -> Problem:
    """Validate one user-problem payload from the UI and build a Problem.

    The id is generated here (``user-<uuid>``); callers never choose it,
    so a user problem can never collide with or shadow a bundled sample.
    Raises ProblemValidationError and writes nothing on invalid input.
    """
    if not isinstance(payload, dict):
        raise ProblemValidationError(
            "payload_invalid", "problem data must be an object"
        )
    unknown = set(payload) - _USER_PROBLEM_KEYS
    if unknown:
        raise ProblemValidationError(
            "unknown_field",
            f"unknown fields: {', '.join(sorted(unknown))}",
        )
    prompt = _clean_text(
        payload.get("prompt"), code_prefix="prompt", label="prompt",
        max_chars=MAX_PROMPT_CHARS, allow_newlines=True,
    )
    expected = _clean_text(
        payload.get("expected_answer"), code_prefix="expected_answer",
        label="expected answer", max_chars=MAX_EXPECTED_ANSWER_CHARS,
    )
    unit_id = _clean_text(
        payload.get("unit_id"), code_prefix="unit", label="unit",
        max_chars=MAX_UNIT_CHARS,
    )
    kind = payload.get("kind", "exact")
    if kind not in _USER_KINDS:
        raise ProblemValidationError(
            "kind_invalid", "kind must be 'math', 'english' or 'exact'"
        )
    required_form = payload.get("required_form", "any")
    if required_form not in _USER_REQUIRED_FORMS:
        raise ProblemValidationError(
            "required_form_invalid",
            "required form must be 'any', 'factored', 'expanded' or 'value'",
        )
    if required_form != "any" and kind != "math":
        raise ProblemValidationError(
            "required_form_math_only",
            "a required answer form applies to math problems only",
        )
    case_sensitive = payload.get("case_sensitive", True)
    if not isinstance(case_sensitive, bool):
        raise ProblemValidationError(
            "case_sensitive_invalid", "case_sensitive must be true or false"
        )
    if not case_sensitive and kind != "english":
        raise ProblemValidationError(
            "case_sensitive_english_only",
            "case-insensitive grading applies to English problems only",
        )
    raw_hints = payload.get("hints", [])
    if not isinstance(raw_hints, list):
        raise ProblemValidationError(
            "hints_invalid", "hints must be a list of strings"
        )
    if len(raw_hints) > MAX_HINTS:
        raise ProblemValidationError(
            "too_many_hints", f"at most {MAX_HINTS} hints are allowed"
        )
    hints = tuple(
        _clean_text(
            hint, code_prefix="hint", label="hint",
            max_chars=MAX_HINT_CHARS, allow_newlines=True,
        )
        for hint in raw_hints
    )
    problem = Problem(
        id=f"user-{uuid.uuid4()}",
        unit_id=unit_id,
        prompt=prompt,
        expected_answer=expected,
        hints=hints,
        kind=kind,
        case_sensitive=case_sensitive,
        required_form=required_form,
    )
    validate_user_problem_limits(problem)
    return problem


def problem_to_data(problem: Problem) -> dict:
    """Serialise a problem for the local user-problem file."""
    return {
        "id": problem.id,
        "unit_id": problem.unit_id,
        "prompt": problem.prompt,
        "expected_answer": problem.expected_answer,
        "hints": list(problem.hints),
        "kind": problem.kind,
        "accepted_answers": list(problem.accepted_answers),
        "case_sensitive": problem.case_sensitive,
        "required_form": problem.required_form,
    }
