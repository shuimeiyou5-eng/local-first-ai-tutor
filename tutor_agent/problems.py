"""Loading and validating problem sets.

Problem files are JSON: a list of objects with ``id``, ``unit_id``,
``prompt``, ``expected_answer`` and optional ``hints``, ``kind``
(``"math"`` / ``"english"`` / ``"exact"``), ``accepted_answers`` and
``case_sensitive`` and ``required_form``. Validation is strict so a malformed file fails loudly
at load time instead of mis-grading a learner later.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any, Optional, Union

from .core import Problem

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
