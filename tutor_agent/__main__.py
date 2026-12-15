"""Command-line entry point.

Usage:
    python -m tutor_agent serve [--port 8765] [--data PATH] [--problems PATH]
    python -m tutor_agent demo
    python -m tutor_agent export [--data PATH] [--out PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from .core import CopyPasteAdapter, Problem, UnitProgress, grade, plan_quest
from .problems import load_problems
from .storage import DEFAULT_DATA_PATH, LearningStore
from .web import TutorApp, serve


def _demo() -> int:
    """Non-interactive demo. No network, no AI, nothing is saved."""
    factor = Problem(
        id="demo-factor",
        unit_id="math-quadratic",
        prompt="Factor x^2 - 5x + 6.",
        expected_answer="(x-2)(x-3)",
        kind="math",
        required_form="factored",
    )
    english = Problem(
        id="demo-english",
        unit_id="english-grammar",
        prompt="Choose the correct word: She ___ to school by bus. (go / goes)",
        expected_answer="goes",
        kind="english",
    )
    cases = [
        (factor, "(x-3)(x-2)"),   # factor order does not matter
        (factor, "x^2-5x+6"),     # equivalent, but wrong form here
        (factor, "(x-1)(x-6)"),   # genuinely wrong
        (factor, "I don't know"),  # unparseable -> undecided, not incorrect
        (factor, ""),              # empty -> undecided
        (english, "  goes "),      # outer whitespace is trimmed
        (english, "Goes"),         # case matters by default
        # Domain differs: x/x is undefined at x = 0, unlike 1.
        (Problem("demo-domain", "math", "Simplify x/x.", "1", kind="math"),
         "x/x"),
        # Exact arithmetic: a tiny difference is a real difference.
        (Problem("demo-tiny", "math", "What is 0?", "0", kind="math"),
         "0.0000000001"),
        # Outside the exact grammar: provisional, never verified.
        (Problem("demo-sqrt", "math", "Simplify sqrt(x)^2.", "x",
                 kind="math"),
         "sqrt(x)^2"),
    ]
    for problem, answer in cases:
        result = grade(problem, answer)
        print(
            f"{problem.id}: answer={answer!r} -> {result.status} "
            f"(verified={result.verified}, {result.method}: {result.reason})"
        )

    quest = plan_quest(
        [
            UnitProgress("math-quadratic", attempts=10, correct=9),
            UnitProgress("english-grammar", attempts=10, correct=3),
        ],
        minutes_budget=10,
    )
    print(f"10-minute quest: {quest}")

    request = CopyPasteAdapter().build_request(factor, submitted="(x-1)(x-6)")
    print(
        "copy-paste request includes the learner's answer by default: "
        f"{'(x-1)(x-6)' in request} (expected False)"
    )
    return 0


def _serve(args: argparse.Namespace) -> int:
    problems = load_problems(args.problems)
    store = LearningStore(args.data)
    if store.recovered_backup is not None:
        print(
            f"note: previous records file was unreadable and was backed up "
            f"to {store.recovered_backup}; starting with empty records.",
            file=sys.stderr,
        )
    serve(TutorApp(problems, store), host="127.0.0.1", port=args.port)
    return 0


def _export(args: argparse.Namespace) -> int:
    store = LearningStore(args.data)
    export = store.export_records()
    print(f"warning: {export['warning']}", file=sys.stderr)
    text = json.dumps(export, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"exported {len(export['summaries'])} summaries to {args.out}")
    else:
        print(text, end="")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tutor_agent",
        description="Local-first AI tutor (answers stay on this machine by default).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser(
        "serve", help="start the local web UI on 127.0.0.1"
    )
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument(
        "--data",
        default=str(DEFAULT_DATA_PATH),
        help="learning-record JSON file (default: %(default)s)",
    )
    serve_parser.add_argument(
        "--problems",
        default=None,
        help="problem-set JSON file (default: bundled samples)",
    )

    subparsers.add_parser("demo", help="run a non-interactive grading demo")

    export_parser = subparsers.add_parser(
        "export", help="export learning records as JSON (personal data!)"
    )
    export_parser.add_argument("--data", default=str(DEFAULT_DATA_PATH))
    export_parser.add_argument("--out", default=None, help="output file")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return _demo()
    if args.command == "export":
        return _export(args)
    return _serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
