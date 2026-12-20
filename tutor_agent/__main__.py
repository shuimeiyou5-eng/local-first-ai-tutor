"""Command-line entry point.

Usage:
    python -m tutor_agent serve [--port 8765] [--data PATH] [--problems PATH]
                                [--user-problems PATH]
    python -m tutor_agent demo
    python -m tutor_agent export [--data PATH] [--user-problems PATH]
                                [--out PATH]
    python -m tutor_agent recover [--data PATH] [--user-problems PATH]
                                 --store records|user-problems
                                 --action start-fresh|use-restored-file
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from .core import CopyPasteAdapter, Problem, UnitProgress, grade, plan_quest
from .problems import load_problems
from .storage import (
    DEFAULT_DATA_PATH,
    DEFAULT_USER_PROBLEMS_PATH,
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
    recovery_marker_path,
    store_lock_path,
)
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


def _same_path(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists():
            return left.samefile(right)
    except OSError:
        pass
    # resolve() follows symlinks; normcase folds case on
    # case-insensitive filesystems so aliases cannot slip through.
    return os.path.normcase(str(left.resolve())) == os.path.normcase(
        str(right.resolve()))


def validate_serve_paths(
    data_path: Path,
    user_problems_path: Path,
    problems_path: Optional[Path] = None,
) -> None:
    """Reject path collisions that would corrupt personal data.

    The learning-records file, the user-problems file, an explicit
    problem-set file, and each store's recovery-marker and lock
    sidecars must all be different files; pointing two of them at
    the same path would let one store overwrite the other (or its
    recovery/locking state). Raises ValueError with a clear message.
    """
    named = [
        ("--data", data_path),
        ("--user-problems", user_problems_path),
        # Sidecars too: a store path equal to the other store's
        # recovery marker or lock file would let one store clobber
        # the other's recovery/locking state.
        ("records recovery marker", recovery_marker_path(data_path)),
        ("records lock file", store_lock_path(data_path)),
        ("user-problems recovery marker",
         recovery_marker_path(user_problems_path)),
        ("user-problems lock file", store_lock_path(user_problems_path)),
    ]
    if problems_path is not None:
        named.append(("--problems", problems_path))
    for label, path in named:
        if path.exists() and not path.is_file():
            raise ValueError(f"{label} path exists but is not a file: {path}")
    for i, (label_a, path_a) in enumerate(named):
        for label_b, path_b in named[i + 1:]:
            if _same_path(path_a, path_b):
                raise ValueError(
                    f"{label_a} and {label_b} point to the same file "
                    f"({path_a}); use different files so neither "
                    "overwrites the other"
                )


def _serve(args: argparse.Namespace) -> int:
    # User-added problems live next to the learning records by default,
    # so a custom --data location keeps all personal data together.
    user_problems_path = args.user_problems or str(
        Path(args.data).parent / "user_problems.json"
    )
    try:
        validate_serve_paths(
            Path(args.data),
            Path(user_problems_path),
            Path(args.problems) if args.problems else None,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    problems = load_problems(args.problems)
    try:
        store = LearningStore(args.data)
        user_problem_store = UserProblemStore(user_problems_path)
    except OSError as exc:
        print(f"error: could not open local data files: {exc}",
              file=sys.stderr)
        return 2
    if store.recovery_pending:
        print(
            f"warning: records recovery is pending (corrupt original "
            f"backed up to {store.recovered_backup or 'unknown'}); recording and "
            "export are paused until you choose in the web UI banner "
            "or run the recover command (see PRIVACY.md).",
            file=sys.stderr,
        )
    if store.load_error is not None:
        print(f"warning: {store.load_error}.", file=sys.stderr)
    if user_problem_store.recovery_pending:
        print(
            f"warning: user-problems recovery is pending (corrupt "
            f"original backed up to "
            f"{user_problem_store.recovered_backup or 'unknown'}); adding/deleting "
            "are paused until you choose in the web UI banner or run "
            "the recover command (see PRIVACY.md).",
            file=sys.stderr,
        )
    if user_problem_store.load_error is not None:
        print(f"warning: {user_problem_store.load_error}.",
              file=sys.stderr)
    app = TutorApp(problems, store, user_problem_store=user_problem_store)
    serve(app, host="127.0.0.1", port=args.port)
    return 0


#: File names that are always store/sidecar files, wherever they
#: live. Export must never write to one, even when the learner
#: forgot --user-problems and the file is at a custom path.
_PROTECTED_EXPORT_NAMES = {
    "user_problems.json",
    "learning_records.json",
    "user_problems.json.lock",
    "learning_records.json.lock",
}


def _export_out_refusal(out: Path) -> Optional[str]:
    """Why export must refuse this --out name/content, or None.

    Name-based protection applies anywhere (a forgotten
    --user-problems flag must not let export destroy the custom
    problems file), and a content check catches store files under
    other names. Export never overwrites any existing file (there
    is no --force in v0.2.0): --out must be a new file name.
    """
    # Case-insensitive: on case-insensitive filesystems (default
    # Windows/macOS) USER_PROBLEMS.JSON is the same file.
    lowered = out.name.casefold()
    if lowered in _PROTECTED_EXPORT_NAMES or lowered.endswith(
            ".recovery-pending.json"):
        return (
            f"--out file name {out.name!r} is a store/sidecar file "
            "name; refusing to overwrite it (choose a different "
            "export file name)"
        )
    try:
        if out.is_file() and out.stat().st_size <= 20 * 1024 * 1024:
            data = json.loads(out.read_bytes().decode("utf-8"))
        else:
            return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(data, dict) and "warning" not in data and (
        (data.get("version") == 1
         and isinstance(data.get("problems"), list))
        or (isinstance(data.get("summaries"), list)
            and isinstance(data.get("units"), dict))
    ):
        return (
            f"--out {out} looks like a user-problems/records store "
            "file; refusing to overwrite it (choose a different "
            "export file name)"
        )
    return None


def _export(args: argparse.Namespace) -> int:
    user_problems_path = (
        Path(args.user_problems) if getattr(args, "user_problems", None)
        else Path(args.data).parent / "user_problems.json"
    )
    try:
        validate_serve_paths(Path(args.data), user_problems_path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.out:
        # Refuse dangerous --out targets before opening any store,
        # so a refused export touches nothing at all.
        out = Path(args.out)
        refusal = _export_out_refusal(out)
        protected = [
            ("--data", Path(args.data)),
            ("user-problems file", user_problems_path),
            ("user-problems file (default location)",
             Path(args.data).parent / "user_problems.json"),
            ("records file (default location)", DEFAULT_DATA_PATH),
            ("user-problems file (default location)",
             DEFAULT_USER_PROBLEMS_PATH),
            ("records recovery marker",
             recovery_marker_path(Path(args.data))),
            ("user-problems recovery marker",
             recovery_marker_path(user_problems_path)),
            ("records lock file", store_lock_path(Path(args.data))),
            ("user-problems lock file",
             store_lock_path(user_problems_path)),
            ("records recovery marker (default location)",
             recovery_marker_path(DEFAULT_DATA_PATH)),
            ("user-problems recovery marker (default location)",
             recovery_marker_path(DEFAULT_USER_PROBLEMS_PATH)),
            ("records lock file (default location)",
             store_lock_path(DEFAULT_DATA_PATH)),
            ("user-problems lock file (default location)",
             store_lock_path(DEFAULT_USER_PROBLEMS_PATH)),
        ]
        for label, path in protected:
            if _same_path(out, path):
                refusal = refusal or (
                    f"--out points to the {label} ({path}); "
                    "refusing to overwrite it"
                )
                break
        if refusal is not None:
            print(
                f"error: {refusal} Choose a new file name for "
                "--out. / エラー: --out には新しいファイル名を"
                "選んでください（既存ファイルは上書きしません）。",
                file=sys.stderr)
            return 2
        if out.exists() and not out.is_file():
            print(f"error: --out exists but is not a file: {out}",
                  file=sys.stderr)
            return 2
    store = LearningStore(args.data)
    try:
        export = store.export_records()
    except StorageUnavailableError as exc:
        # Unreadable/corrupt records: never emit an empty export.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"warning: {export['warning']}", file=sys.stderr)
    text = json.dumps(export, ensure_ascii=False, indent=2) + "\n"
    if not args.out:
        print(text, end="")
        return 0
    out = Path(args.out)
    try:
        # O_EXCL always: export only ever creates a new file.
        # There is deliberately no --force in v0.2.0, so an old
        # export can never be silently replaced either.
        fd = os.open(
            out,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | getattr(os, "O_BINARY", 0),
        )
    except FileExistsError:
        print(
            f"error: {out} already exists; export never "
            "overwrites an existing file -- choose a new file "
            f"name for --out. / エラー: {out} は既に存在します。"
            "エクスポートは既存ファイルを上書きしません。"
            "--out には新しいファイル名を選んでください。",
            file=sys.stderr,
        )
        return 2
    except OSError as exc:
        print(f"error: could not write export: {exc}", file=sys.stderr)
        return 2
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        # Never leave a partial export that looks complete: remove
        # the incomplete file we just created (O_EXCL, so it is
        # ours) and say so.
        try:
            os.unlink(out)
            removed = "the incomplete export file was removed"
        except OSError:
            removed = (f"an INCOMPLETE export file remains at {out}; "
                       "do not use it as a backup")
        print(f"error: could not write export: {exc}; {removed}. "
              "Choose a new file name and retry.",
              file=sys.stderr)
        return 2
    print(f"exported {len(export['summaries'])} summaries to {args.out}")
    return 0


def _recover(args: argparse.Namespace) -> int:
    """Explicitly resolve pending corrupt-file recovery."""
    user_problems_path = args.user_problems or str(
        Path(args.data).parent / "user_problems.json"
    )
    try:
        validate_serve_paths(Path(args.data), Path(user_problems_path))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    action = args.action.replace("-", "_")
    store = (
        LearningStore(args.data) if args.store == "records"
        else UserProblemStore(user_problems_path)
    )
    status = store.status()
    if status["state"] != "recovery_pending":
        print(
            f"error: no recovery is pending for {args.store} "
            f"(state: {status['state']}); nothing changed",
            file=sys.stderr,
        )
        return 2
    print(
        f"recovery pending for {args.store}: corrupt original backed "
        f"up as {status['backup_file'] or 'unknown'}; data path "
        f"currently: {status.get('data_file_state', 'unknown')} "
        "(absent = original moved aside, nothing placed yet; "
        "present = a trial/restored file is sitting there)",
        file=sys.stderr,
    )
    try:
        result = store.resolve_recovery(action)
    except (StorageUnavailableError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        candidate = getattr(exc, "candidate_backup_file", None)
        if candidate:
            print(
                "the file that was at the data path was backed up "
                f"as {candidate} (not destroyed)",
                file=sys.stderr,
            )
        return 2
    print(
        f"recovery resolved for {args.store} via {args.action}; "
        f"backup kept: {result['backup_file'] or 'unknown'}"
    )
    if result.get("candidate_backup_file"):
        print(
            "the file that was at the data path was backed up as "
            f"{result['candidate_backup_file']} (not destroyed)"
        )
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
    serve_parser.add_argument(
        "--user-problems",
        default=None,
        help="user-added problems JSON file (default: user_problems.json "
        "next to the --data file; only the default data/ location in a "
        "repository checkout is gitignored)",
    )

    subparsers.add_parser("demo", help="run a non-interactive grading demo")

    export_parser = subparsers.add_parser(
        "export", help="export learning records as JSON (personal data!)"
    )
    export_parser.add_argument("--data", default=str(DEFAULT_DATA_PATH))
    export_parser.add_argument(
        "--user-problems", default=None,
        help="user-added problems JSON file to protect from --out "
        "overwrite (default: user_problems.json next to --data)")
    export_parser.add_argument(
        "--out", default=None,
        help="output file; must not already exist (export never "
        "overwrites, and there is no --force -- choose a new file "
        "name each time; data/user-problems files, their recovery "
        "markers/lock files, files named user_problems.json / "
        "learning_records.json / *.recovery-pending.json anywhere, "
        "and files that look like a store file are always refused)")

    recover_parser = subparsers.add_parser(
        "recover",
        help="resolve pending corrupt-file recovery explicitly")
    recover_parser.add_argument("--data", default=str(DEFAULT_DATA_PATH))
    recover_parser.add_argument("--user-problems", default=None)
    recover_parser.add_argument(
        "--store", required=True, choices=("records", "user-problems"))
    recover_parser.add_argument(
        "--action", required=True,
        choices=("start-fresh", "use-restored-file"),
        help="start-fresh: empty data, backups kept (a file at "
        "the data path is backed up first, not destroyed); "
        "use-restored-file: validate the file now in place")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return _demo()
    if args.command == "export":
        return _export(args)
    if args.command == "recover":
        return _recover(args)
    return _serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
