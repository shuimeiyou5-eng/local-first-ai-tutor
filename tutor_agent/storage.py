"""Local learning-record storage.

Records live in a single JSON file on the learner's own machine (by
default under ``data/``, which is gitignored and must never be
committed). Only attempt summaries and per-unit progress are stored —
never the submitted answers themselves.

Concurrency: every read-modify-write cycle runs under a per-process
thread lock plus an OS file lock on ``<name>.lock`` (fcntl on POSIX,
msvcrt on Windows), and state is reloaded from disk inside the lock, so
concurrent writers (threads or processes) do not lose each other's
records. Writes themselves are atomic (temp file + replace).

Corrupt-file policy: if the file cannot be parsed or fails schema
validation, it is renamed to ``<name>.corrupt-<timestamp>.bak`` and the
store starts fresh. The backup is kept so no data is silently destroyed;
``LearningStore.recovered_backup`` reports where it went.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Union

from .core import AttemptSummary, UnitProgress

DEFAULT_DATA_PATH = Path("data") / "learning_records.json"

#: Spaced-review intervals in days. A review stays hidden until due.
REVIEW_INTERVALS_DAYS = (1, 3, 7, 14, 30)

EXPORT_WARNING = (
    "This export contains your learning records (problem/unit ids, "
    "timestamps, correctness, hint use). It does not contain your "
    "submitted answers, but it is still personal data: store it "
    "somewhere private and do not publish it."
)


class LearningStore:
    """JSON-backed store for attempt summaries and unit progress."""

    def __init__(self, path: Union[str, Path] = DEFAULT_DATA_PATH) -> None:
        self.path = Path(path)
        self.recovered_backup: Optional[Path] = None
        self._summaries: list[AttemptSummary] = []
        self._units: dict[str, UnitProgress] = {}
        self._reviews: list[dict] = []
        self._thread_lock = threading.RLock()
        with self._locked():
            self._load_locked()

    # -- locking -----------------------------------------------------------

    @contextlib.contextmanager
    def _locked(self):
        """Thread lock + cross-process file lock around a whole cycle."""
        with self._thread_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(self.path.name + ".lock")
            handle = open(lock_path, "a+b")
            try:
                self._acquire_file_lock(handle)
                try:
                    yield
                finally:
                    self._release_file_lock(handle)
            finally:
                handle.close()

    @staticmethod
    def _acquire_file_lock(handle) -> None:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            return
        except ImportError:
            pass
        import msvcrt

        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(0.05)

    @staticmethod
    def _release_file_lock(handle) -> None:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return
        except ImportError:
            pass
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    # -- loading -----------------------------------------------------------

    def _load_locked(self) -> None:
        """(Re)load state from disk. Caller must hold the lock."""
        self._summaries = []
        self._units = {}
        self._reviews = []
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            summaries, units, reviews = self._validate(data)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}.bak")
            try:
                os.replace(self.path, backup)
                self.recovered_backup = backup
            except OSError:
                self.recovered_backup = None
            return
        self._summaries = summaries
        self._units = units
        self._reviews = reviews

    @staticmethod
    def _validate(
        data: object,
    ) -> tuple[list[AttemptSummary], dict[str, UnitProgress], list[dict]]:
        if not isinstance(data, dict):
            raise ValueError("store root must be an object")
        raw_summaries = data.get("summaries")
        raw_units = data.get("units")
        if not isinstance(raw_summaries, list) or not isinstance(raw_units, dict):
            raise ValueError("store must contain 'summaries' list and 'units' object")
        summaries: list[AttemptSummary] = []
        for entry in raw_summaries:
            if not isinstance(entry, dict):
                raise ValueError("summary entries must be objects")
            summaries.append(
                AttemptSummary(
                    attempt_id=entry["attempt_id"],
                    problem_id=entry["problem_id"],
                    unit_id=entry["unit_id"],
                    correct=entry["correct"],
                    hints_used=entry["hints_used"],
                    attempted_at=entry["attempted_at"],
                    status=entry.get("status", "correct" if entry["correct"] else "incorrect"),
                    verified=entry.get(
                        "verified",
                        entry.get("status", "correct" if entry["correct"] else "incorrect")
                        != "undecided",
                    ),
                    duration_seconds=entry.get("duration_seconds"),
                    mode=entry.get("mode", "practice"),
                    first_attempt=entry.get("first_attempt", True),
                    diagram_viewed=entry.get("diagram_viewed", False),
                    self_declared_support=entry.get("self_declared_support", False),
                    self_evaluation=entry.get("self_evaluation"),
                )
            )
        units: dict[str, UnitProgress] = {}
        for unit_id, entry in raw_units.items():
            if not isinstance(entry, dict):
                raise ValueError("unit entries must be objects")
            units[unit_id] = UnitProgress(
                unit_id=unit_id,
                attempts=entry["attempts"],
                correct=entry["correct"],
            )
        raw_reviews = data.get("reviews", [])
        if not isinstance(raw_reviews, list):
            raise ValueError("'reviews' must be a list")
        reviews: list[dict] = []
        for entry in raw_reviews:
            if not isinstance(entry, dict):
                raise ValueError("review entries must be objects")
            interval = entry["interval_days"]
            if interval not in REVIEW_INTERVALS_DAYS:
                raise ValueError("review interval_days is not a known interval")
            # Raises ValueError on malformed timestamps.
            datetime.fromisoformat(entry["due_at"])
            reviews.append(
                {
                    "problem_id": entry["problem_id"],
                    "unit_id": entry["unit_id"],
                    "interval_days": interval,
                    "created_at": entry["created_at"],
                    "due_at": entry["due_at"],
                }
            )
        return summaries, units, reviews

    # -- saving ------------------------------------------------------------

    def save(self) -> None:
        """Persist current on-disk state (reload, then atomic write).

        Reloading first means a stale in-memory copy can never overwrite
        records written by another process.
        """
        with self._locked():
            self._load_locked()
            self._save_locked()

    def _save_locked(self) -> None:
        """Write atomically (temp file in same dir, then replace).

        Caller must hold the lock. ``os.replace`` is retried briefly
        because Windows can refuse to replace a file another process
        momentarily has open.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "summaries": [s.to_sync_payload() for s in self._summaries],
            "units": {
                unit_id: {"attempts": u.attempts, "correct": u.correct}
                for unit_id, u in sorted(self._units.items())
            },
            "reviews": list(self._reviews),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(50):
                try:
                    os.replace(tmp_name, self.path)
                    break
                except PermissionError:
                    if attempt == 49:
                        raise
                    time.sleep(0.02)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # -- use ---------------------------------------------------------------

    def record(self, summary: AttemptSummary) -> None:
        """Append a summary, update unit progress, and persist.

        Undecided attempts are stored as summaries but do not change unit
        mastery (see UnitProgress.record).
        """
        with self._locked():
            self._load_locked()
            self._summaries.append(summary)
            unit = self._units.setdefault(
                summary.unit_id, UnitProgress(summary.unit_id)
            )
            unit.record(summary.status, verified=summary.verified)
            self._save_locked()

    def summaries(self) -> list[AttemptSummary]:
        with self._locked():
            self._load_locked()
            return list(self._summaries)

    def unit_progress(self) -> list[UnitProgress]:
        with self._locked():
            self._load_locked()
            return [self._units[key] for key in sorted(self._units)]

    def progress_for(self, unit_id: str) -> UnitProgress:
        """Progress for one unit, or a fresh zero record if unseen."""
        with self._locked():
            self._load_locked()
            return self._units.get(unit_id, UnitProgress(unit_id))

    def weak_units(self, limit: int = 5) -> list[UnitProgress]:
        """Units most in need of review: attempted, weakest first."""
        with self._locked():
            self._load_locked()
            attempted = [u for u in self._units.values() if u.attempts > 0]
            attempted.sort(key=lambda u: (u.mastery, u.attempts, u.unit_id))
            return attempted[:limit]

    def has_attempted(self, problem_id: str) -> bool:
        with self._locked():
            self._load_locked()
            return any(s.problem_id == problem_id for s in self._summaries)

    # -- spaced review -----------------------------------------------------

    def schedule_review(
        self,
        problem_id: str,
        unit_id: str,
        interval_days: int,
        now: Optional[datetime] = None,
    ) -> dict:
        """Schedule a review 1/3/7/14/30 days out. Hidden until due."""
        if interval_days not in REVIEW_INTERVALS_DAYS:
            raise ValueError(
                f"interval_days must be one of {REVIEW_INTERVALS_DAYS}"
            )
        moment = now or datetime.now(timezone.utc)
        with self._locked():
            return self._schedule_review_locked(
                problem_id, unit_id, interval_days, moment
            )

    def _schedule_review_locked(self, problem_id, unit_id, interval_days, moment):
        self._load_locked()
        entry = {
            "problem_id": problem_id,
            "unit_id": unit_id,
            "interval_days": interval_days,
            "created_at": moment.isoformat(),
            "due_at": (moment + timedelta(days=interval_days)).isoformat(),
        }
        # One pending review per problem: replace any existing entry.
        self._reviews = [
            r for r in self._reviews if r["problem_id"] != problem_id
        ]
        self._reviews.append(entry)
        self._save_locked()
        return dict(entry)

    def last_review_interval(self, problem_id: str) -> Optional[int]:
        with self._locked():
            self._load_locked()
            return self._last_review_interval_locked(problem_id)

    def _last_review_interval_locked(self, problem_id: str) -> Optional[int]:
        for entry in reversed(self._reviews):
            if entry["problem_id"] == problem_id:
                return int(entry["interval_days"])
        return None

    def due_reviews(self, now: Optional[datetime] = None) -> list[dict]:
        """Reviews whose scheduled time has arrived (others stay hidden)."""
        moment = now or datetime.now(timezone.utc)
        with self._locked():
            self._load_locked()
            return [
                dict(entry)
                for entry in self._reviews
                if datetime.fromisoformat(entry["due_at"]) <= moment
            ]

    def upcoming_review_count(self, now: Optional[datetime] = None) -> int:
        moment = now or datetime.now(timezone.utc)
        with self._locked():
            self._load_locked()
            return sum(
                1
                for entry in self._reviews
                if datetime.fromisoformat(entry["due_at"]) > moment
            )

    def export_records(self) -> dict:
        """Full local backup/export, with an explicit privacy warning."""
        with self._locked():
            self._load_locked()
            return self._export_locked()

    def _export_locked(self) -> dict:
        return {
            "warning": EXPORT_WARNING,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "summaries": [s.to_sync_payload() for s in self._summaries],
            "units": {
                unit_id: {"attempts": u.attempts, "correct": u.correct}
                for unit_id, u in sorted(self._units.items())
            },
            "reviews": list(self._reviews),
        }
