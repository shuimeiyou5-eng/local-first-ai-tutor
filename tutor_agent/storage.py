"""Local learning-record storage.

Records live in a single JSON file on the learner's own machine (by
default under ``data/``, which is gitignored and must never be
committed). Only attempt summaries and per-unit progress are stored —
never the submitted answers themselves.

User-added problems live in a separate JSON file
(``data/user_problems.json`` by default; a custom path may be given).
Only the default ``data/`` location in a repository checkout is
gitignored -- a custom path elsewhere may be tracked by git or synced
by other tools, so choose it accordingly. They contain the prompt and
expected answer the learner typed in, so they are personal data and
must never be committed. Expected answers from that file are not
included in API responses to the browser.

Concurrency: every read-modify-write cycle runs under a per-process
thread lock plus an OS file lock on ``<name>.lock`` (fcntl on POSIX,
msvcrt on Windows), and state is reloaded from disk inside the lock, so
concurrent writers (threads or processes) do not lose each other's
records. Writes themselves are atomic (temp file + replace).

Corrupt-file policy: only genuinely corrupt content (unparseable
JSON or schema-validation failure) is moved to a uniquely named
``<name>.corrupt-<timestamp>-<random>.bak`` (never overwriting an
existing backup). The sidecar recovery marker
``<name>.recovery-pending.json`` is written *before* the corrupt
file is moved, naming the planned backup: if the marker cannot be
written the original stays exactly where it was, so the next start
detects the corruption again instead of finding a fresh empty
store. Recovery is then *pending*, and writes and
export stay blocked across restarts until the learner explicitly
chooses to use a restored/fixed data file or to start fresh (the
backup is kept either way). A transient IO/permission error while
reading is NOT corruption: the original is left untouched,
``load_error`` is set and writes are blocked
(StorageUnavailableError) so it can never be silently overwritten as
if it were empty. The same blocking applies when a corrupt file
cannot be moved aside. A missing file with no marker is the only
state treated as a fresh, empty store.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Union

from .core import AttemptSummary, Problem, UnitProgress
from .problems import (
    MAX_USER_PROBLEMS,
    ProblemValidationError,
    problem_to_data,
    problems_from_data,
    validate_user_problem_limits,
)

DEFAULT_DATA_PATH = Path("data") / "learning_records.json"
DEFAULT_USER_PROBLEMS_PATH = Path("data") / "user_problems.json"

#: Spaced-review intervals in days. A review stays hidden until due.
REVIEW_INTERVALS_DAYS = (1, 3, 7, 14, 30)

EXPORT_WARNING = (
    "This export contains your learning records (problem/unit ids, "
    "timestamps, correctness, hint use). It does not contain your "
    "submitted answers and does not contain problems you added "
    "(back up data/user_problems.json separately), but it is still "
    "personal data: store it somewhere private and do not publish it."
)



# ---------------------------------------------------------------------------
# Shared locked/atomic JSON-file helpers
# ---------------------------------------------------------------------------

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


def store_lock_path(path: Path) -> Path:
    """Sidecar OS-lock file for a store path (``<name>.lock``)."""
    return path.with_name(path.name + ".lock")


@contextlib.contextmanager
def _locked_file(path: Path, thread_lock: threading.RLock):
    """Thread lock + cross-process file lock around a whole cycle."""
    with thread_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = store_lock_path(path)
        handle = open(lock_path, "a+b")
        try:
            _acquire_file_lock(handle)
            try:
                yield
            finally:
                _release_file_lock(handle)
        finally:
            handle.close()


def _atomic_write_text(path: Path, text: str) -> None:
    """Write atomically (temp file in same dir, then replace).

    ``os.replace`` is retried briefly because Windows can refuse to
    replace a file another process momentarily has open.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        # Binary mode: no newline translation on Windows, so the
        # bytes on disk are exactly the UTF-8 text built above.
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(50):
            try:
                os.replace(tmp_name, path)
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


class StorageUnavailableError(RuntimeError):
    """A store file could not be loaded safely; writes are blocked.

    Raised instead of treating an unreadable file as empty, which
    would let the next save silently overwrite the original data.
    ``code`` distinguishes recovery-pending from plain load errors so
    the UI/CLI never misreports one as the other (e.g. as a
    permission problem).
    """

    def __init__(self, message: str, code: str = "storage_unavailable",
                 candidate_backup_file: Optional[str] = None):
        super().__init__(message)
        self.code = code
        #: Name of a start-fresh candidate backup already made before
        #: a later step failed, so callers can always report where
        #: the learner's trial/restored file went.
        self.candidate_backup_file = candidate_backup_file


#: Binary flag for os.open writes (Windows text mode would translate
#: newlines and corrupt byte-exact backups/exports).
_O_BINARY = getattr(os, "O_BINARY", 0)


def recovery_marker_path(path: Path) -> Path:
    return path.with_name(path.name + ".recovery-pending.json")


def _path_existence(path: Path) -> str:
    """'present', 'absent', or 'unknown' for ``path``.

    ``Path.exists()`` returns False both for a genuinely missing
    file and when stat fails (permission/IO error), which would
    misread an inaccessible data/marker file as a fresh empty
    store with no recovery pending. Only a confirmed
    FileNotFoundError is 'absent'; any other OSError is 'unknown'
    and callers must block writes/export (load_error).
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unknown"
    return "present"


def _restored_file_gate(path: Path, label: str) -> None:
    """Raise unless a regular restored file is confirmed in place.

    ``Path.is_file()`` alone conflates absent, non-file and
    stat-unknown; each needs its own honest message so the learner
    is never told "no file yet" about a permission problem or a
    directory sitting at the data path.
    """
    existence = _path_existence(path)
    if existence == "absent":
        raise StorageUnavailableError(
            f"no restored {label} file is in place yet; copy your "
            f"fixed/backup file to {path.name} first, or start fresh",
            code="recovery_no_restored_file",
        )
    if existence == "unknown":
        raise StorageUnavailableError(
            f"whether a restored {label} file sits at {path.name} "
            "could not be determined (permission or IO error); "
            "recovery stays pending and nothing was changed -- "
            "check folder permissions, then choose again",
            code="recovery_restored_file_unknown",
        )
    if not path.is_file():
        raise StorageUnavailableError(
            f"a non-file sits at the {label} data path ({path.name}); "
            "move it aside yourself (do not delete it) and copy "
            "your fixed/backup file there, or start fresh -- "
            "nothing was changed",
            code="recovery_restored_file_not_a_file",
        )


def _read_recovery_marker(
    path: Path,
) -> tuple[bool, Optional[str], bool, bool]:
    """(pending, backup_file_name, marker_unreadable, marker_unknown).

    A confirmed-missing marker means no pending recovery. An
    unreadable or malformed marker still means pending (blocked) --
    never silently treated as resolved -- but start-fresh remains
    available so the learner is not trapped. When existence itself
    cannot be determined (stat permission/IO error),
    ``marker_unknown`` is set and the caller must block with
    load_error: it is neither "no recovery" nor resolvable pending.
    """
    marker = recovery_marker_path(path)
    existence = _path_existence(marker)
    if existence == "absent":
        return False, None, False, False
    if existence == "unknown":
        return False, None, False, True
    try:
        data = json.loads(marker.read_bytes().decode("utf-8"))
        backup = data.get("backup_file") if isinstance(data, dict) else None
        if backup is not None and (
            not isinstance(backup, str)
            or Path(backup).name != backup
            or not backup
        ):
            backup = None
        return True, backup, False, False
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return True, None, True, False


def _write_recovery_marker(path: Path, store: str, backup: Path) -> None:
    payload = {
        "version": 1,
        "store": store,
        "backup_file": backup.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_text(
        recovery_marker_path(path),
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def _clear_recovery_marker(path: Path) -> bool:
    """Remove the marker; False when it could not be removed."""
    try:
        os.unlink(recovery_marker_path(path))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _unique_sidecar_path(path: Path, infix: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%f")
    return path.with_name(
        f"{path.name}.{infix}-{stamp}-{uuid.uuid4().hex[:8]}.bak"
    )


def _move_file_aside(path: Path, backup: Path) -> Optional[Path]:
    """Move ``path`` to exactly ``backup``; never destroy/overwrite.

    Uses a hard link (which fails if the destination exists) where
    possible, else an O_EXCL copy, so an existing backup can never
    be overwritten. Returns the backup path, or None on failure
    (original left in place where possible).
    """
    if _path_existence(backup) != "absent":
        return None
    try:
        os.link(path, backup)
    except FileExistsError:
        return None
    except OSError:
        # Filesystems without hard links: create the backup with
        # O_EXCL so a racing creator can never be overwritten,
        # copy the bytes, then remove the original.
        try:
            fd = os.open(
                backup,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_BINARY,
            )
        except OSError:
            return None
        try:
            with os.fdopen(fd, "wb") as dst, open(path, "rb") as src:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
        except OSError:
            try:
                os.unlink(backup)
            except OSError:
                pass
            return None
        try:
            os.unlink(path)
        except OSError:
            return None
        return backup
    try:
        os.unlink(path)
    except OSError:
        return None
    return backup


def _backup_corrupt_file(
    path: Path, backup: Optional[Path] = None
) -> Optional[Path]:
    """Move a corrupt store file aside to a unique backup name."""
    if backup is not None:
        return _move_file_aside(path, backup)
    for _ in range(10):
        moved = _move_file_aside(
            path, _unique_sidecar_path(path, "corrupt"))
        if moved is not None:
            return moved
    return None


def _quarantine_corrupt_file(
    path: Path, store: str, label: str, paused: str
) -> tuple[bool, Optional[Path], Optional[str]]:
    """Marker-first quarantine of a corrupt store file.

    Returns (recovery_pending, backup, load_error). The marker is
    written before the original is moved: if the marker write
    fails, the original corrupt file remains in place and the next
    start detects it again (never a fresh empty store). If the move
    then fails, the marker is removed again where possible for the
    same reason; if it cannot be removed, recovery stays pending.
    """
    backup = _unique_sidecar_path(path, "corrupt")
    try:
        _write_recovery_marker(path, store, backup)
    except OSError:
        return False, None, (
            f"{label} file is corrupt, but the recovery marker "
            f"could not be written, so the original file was left "
            f"exactly where it was; {paused} are paused -- check "
            "folder permissions, then reload (see PRIVACY.md)"
        )
    moved = _move_file_aside(path, backup)
    if moved is None:
        cleared = _clear_recovery_marker(path)
        return (not cleared), (backup if not cleared else None), (
            f"{label} file is corrupt and could not be moved "
            f"aside; {paused} are paused to protect the original file"
        )
    return True, moved, None


def _backup_start_fresh_candidate(path: Path) -> Optional[str]:
    """Back up any file sitting at the store path before start-fresh.

    A learner may have placed a restored candidate there; start-fresh
    must never silently destroy it. Returns the backup file name,
    or None when no file was present. Raises
    StorageUnavailableError (recovery stays pending, original
    untouched) when the candidate cannot be backed up.
    """
    existence = _path_existence(path)
    if existence == "absent":
        return None
    if existence == "unknown":
        raise StorageUnavailableError(
            "whether a file sits at the data path could not be "
            "determined (permission or IO error), so start-fresh "
            "was refused and nothing was changed; check folder "
            "permissions, then retry",
            code="recovery_start_fresh_backup_failed",
        )
    if not path.is_file():
        raise StorageUnavailableError(
            "a non-file sits at the data path; move it aside "
            "yourself before starting fresh -- nothing was changed",
            code="recovery_start_fresh_backup_failed",
        )
    backup = _move_file_aside(
        path, _unique_sidecar_path(path, "pre-start-fresh"))
    if backup is None:
        raise StorageUnavailableError(
            "the file currently at the data path could not be "
            "backed up, so start-fresh was refused and nothing "
            "was changed; check folder permissions, then retry",
            code="recovery_start_fresh_backup_failed",
        )
    return backup.name


def _require_aware(value: str, field: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        # Naive timestamps would crash aware comparisons later;
        # treat them as corrupt schema, never guess a timezone.
        raise ValueError(f"{field} must include a timezone offset")
    return parsed


def _aware(moment: Optional[datetime]) -> datetime:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


class LearningStore:
    """JSON-backed store for attempt summaries and unit progress."""

    def __init__(self, path: Union[str, Path] = DEFAULT_DATA_PATH) -> None:
        self.path = Path(path)
        self.recovered_backup: Optional[Path] = None
        self.load_error: Optional[str] = None
        self.recovery_pending = False
        self.recovery_backup_name: Optional[str] = None
        self.recovery_marker_unreadable = False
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
        with _locked_file(self.path, self._thread_lock):
            yield

    def _ensure_writable_locked(self) -> None:
        if self.recovery_pending:
            raise StorageUnavailableError(
                "recovery is pending for the records file: choose "
                "to use a restored file or start fresh before "
                "writing or exporting",
                code="records_recovery_pending",
            )
        if self.load_error is not None:
            raise StorageUnavailableError(
                self.load_error, code="records_load_error")

    # -- loading -----------------------------------------------------------

    def _load_locked(self) -> None:
        """(Re)load state from disk. Caller must hold the lock."""
        self._summaries = []
        self._units = {}
        self._reviews = []
        self.load_error = None
        pending, backup_name, marker_bad, marker_unknown = (
            _read_recovery_marker(self.path))
        self.recovery_pending = pending
        self.recovery_backup_name = backup_name
        self.recovery_marker_unreadable = marker_bad
        if marker_unknown:
            self.load_error = (
                "whether a recovery marker exists could not be "
                "determined (permission or IO error); writes and "
                "export are paused and nothing is treated as fresh "
                "or empty -- check folder permissions, then reload"
            )
            return
        if pending:
            # Blocked until explicit resolution; do not touch or
            # trust whatever data file is present meanwhile.
            if backup_name:
                self.recovered_backup = self.path.with_name(backup_name)
            return
        existence = _path_existence(self.path)
        if existence == "absent":
            return  # fresh store: the only "empty" state
        if existence == "unknown":
            self.load_error = (
                "whether the records file exists could not be "
                "determined (permission or IO error); writes and "
                "export are paused and it is not treated as a "
                "fresh empty store -- check folder permissions, "
                "then reload"
            )
            return
        if not self.path.is_file():
            self.load_error = "records path exists but is not a file"
            return
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self.load_error = (
                "records file vanished while loading; writes and "
                "export are paused instead of starting empty -- "
                "check the folder, then reload"
            )
            return
        except OSError:
            # Transient IO/permission error is not corruption: leave
            # the original untouched and block writes.
            self.load_error = (
                "records file could not be read (permission or IO "
                "error); writes are paused and the original file is "
                "left untouched -- check permissions, then retry"
            )
            return
        try:
            data = json.loads(raw.decode("utf-8"))
            summaries, units, reviews = self._validate(data)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError,
                KeyError, TypeError):
            pending, backup, error = _quarantine_corrupt_file(
                self.path, "learning_records", "records",
                "writing and export")
            self.recovery_pending = pending
            self.load_error = error
            if backup is not None:
                self.recovered_backup = backup
                self.recovery_backup_name = backup.name
            return
        self._summaries = summaries
        self._units = units
        self._reviews = reviews

    @staticmethod
    def _validate(
        data: object,
    ) -> tuple[list[AttemptSummary], dict[str, UnitProgress], list[dict]]:
        """Strict schema check: any malformed shape raises ValueError.

        Valid JSON with the wrong shape is corruption, never a reason
        to raise KeyError/TypeError at the caller or to guess values.
        """
        def req_str(entry: dict, key: str) -> str:
            value = entry.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"record field {key!r} must be a string")
            return value

        def req_int(entry: dict, key: str, minimum: int = 0) -> int:
            value = entry.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"record field {key!r} must be an integer")
            if value < minimum:
                raise ValueError(f"record field {key!r} is out of range")
            return value

        def opt_bool(entry: dict, key: str, default: bool) -> bool:
            value = entry.get(key, default)
            if not isinstance(value, bool):
                raise ValueError(f"record field {key!r} must be a boolean")
            return value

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
            correct = entry.get("correct")
            if not isinstance(correct, bool):
                raise ValueError("summary 'correct' must be a boolean")
            status = entry.get(
                "status", "correct" if correct else "incorrect")
            if status not in ("correct", "incorrect", "undecided"):
                raise ValueError("summary 'status' is not a known status")
            verified = opt_bool(entry, "verified", status != "undecided")
            duration = entry.get("duration_seconds")
            if duration is not None and (
                isinstance(duration, bool)
                or not isinstance(duration, int)
                or duration < 0
            ):
                raise ValueError("summary 'duration_seconds' is invalid")
            mode = entry.get("mode", "practice")
            if mode not in ("study", "practice", "mock"):
                raise ValueError("summary 'mode' is not a known mode")
            self_evaluation = entry.get("self_evaluation")
            if self_evaluation is not None and self_evaluation not in (1, 2, 3):
                raise ValueError("summary 'self_evaluation' is invalid")
            attempted_at = req_str(entry, "attempted_at")
            _require_aware(attempted_at, "attempted_at")
            summaries.append(
                AttemptSummary(
                    attempt_id=req_str(entry, "attempt_id"),
                    problem_id=req_str(entry, "problem_id"),
                    unit_id=req_str(entry, "unit_id"),
                    correct=correct,
                    hints_used=req_int(entry, "hints_used"),
                    attempted_at=attempted_at,
                    status=status,
                    verified=verified,
                    duration_seconds=duration,
                    mode=mode,
                    first_attempt=opt_bool(entry, "first_attempt", True),
                    diagram_viewed=opt_bool(entry, "diagram_viewed", False),
                    self_declared_support=opt_bool(
                        entry, "self_declared_support", False),
                    self_evaluation=self_evaluation,
                )
            )
        units: dict[str, UnitProgress] = {}
        for unit_id, entry in raw_units.items():
            if not isinstance(unit_id, str) or not unit_id:
                raise ValueError("unit ids must be non-empty strings")
            if not isinstance(entry, dict):
                raise ValueError("unit entries must be objects")
            attempts = req_int(entry, "attempts")
            correct_count = req_int(entry, "correct")
            if correct_count > attempts:
                raise ValueError("unit 'correct' exceeds 'attempts'")
            units[unit_id] = UnitProgress(
                unit_id=unit_id, attempts=attempts, correct=correct_count,
            )
        raw_reviews = data.get("reviews", [])
        if not isinstance(raw_reviews, list):
            raise ValueError("'reviews' must be a list")
        reviews: list[dict] = []
        for entry in raw_reviews:
            if not isinstance(entry, dict):
                raise ValueError("review entries must be objects")
            interval = entry.get("interval_days")
            if isinstance(interval, bool) or interval not in REVIEW_INTERVALS_DAYS:
                raise ValueError("review interval_days is not a known interval")
            created_at = req_str(entry, "created_at")
            due_at = req_str(entry, "due_at")
            _require_aware(created_at, "created_at")
            _require_aware(due_at, "due_at")
            reviews.append(
                {
                    "problem_id": req_str(entry, "problem_id"),
                    "unit_id": req_str(entry, "unit_id"),
                    "interval_days": interval,
                    "created_at": created_at,
                    "due_at": due_at,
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
        self._ensure_writable_locked()
        payload = {
            "summaries": [s.to_sync_payload() for s in self._summaries],
            "units": {
                unit_id: {"attempts": u.attempts, "correct": u.correct}
                for unit_id, u in sorted(self._units.items())
            },
            "reviews": list(self._reviews),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(self.path, text)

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
        moment = _aware(now)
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
        moment = _aware(now)
        with self._locked():
            self._load_locked()
            return [
                dict(entry)
                for entry in self._reviews
                if datetime.fromisoformat(entry["due_at"]) <= moment
            ]

    def upcoming_review_count(self, now: Optional[datetime] = None) -> int:
        moment = _aware(now)
        with self._locked():
            self._load_locked()
            return sum(
                1
                for entry in self._reviews
                if datetime.fromisoformat(entry["due_at"]) > moment
            )

    def reviews(self) -> list[dict]:
        with self._locked():
            self._load_locked()
            return [dict(entry) for entry in self._reviews]

    def discard_reviews(self, problem_id: str) -> int:
        """Drop pending review-schedule entries for one problem.

        Used when a user problem is deleted: summaries and unit
        progress are kept as history, but a deleted problem must not
        leave phantom due/upcoming review items behind.
        """
        with self._locked():
            self._load_locked()
            self._ensure_writable_locked()
            remaining = [
                r for r in self._reviews if r["problem_id"] != problem_id
            ]
            removed = len(self._reviews) - len(remaining)
            if removed:
                self._reviews = remaining
                self._save_locked()
            return removed

    def export_records(self) -> dict:
        """Full local backup/export, with an explicit privacy warning.

        Raises StorageUnavailableError when the records file could
        not be loaded (IO error, or corrupt and moved aside): an
        export must never silently succeed as an empty backup that
        could overwrite a good one.
        """
        with self._locked():
            self._load_locked()
            if self.recovery_pending:
                raise StorageUnavailableError(
                    "export refused: recovery is pending for the "
                    "records file (corrupt original backed up as "
                    f"{self.recovery_backup_name or 'unknown'}); "
                    "choose to use a restored file or start fresh "
                    "first, so an empty export cannot replace a "
                    "good backup",
                    code="records_recovery_pending",
                )
            if self.load_error is not None:
                raise StorageUnavailableError(
                    "export refused: " + self.load_error,
                    code="records_load_error",
                )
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


    def status(self) -> dict:
        """Load state for UI/CLI: ok, recovery_pending, load_error."""
        with self._locked():
            self._load_locked()
            # data_file_state lets UI/CLI/docs distinguish "original
            # path empty (corrupt file moved aside)" from "a trial
            # restored file is sitting there" -- rollback to the
            # pre-restore state differs between the two.
            data_file_state = _path_existence(self.path)
            if self.recovery_pending:
                return {
                    "state": "recovery_pending",
                    "backup_file": self.recovery_backup_name,
                    "marker_unreadable": self.recovery_marker_unreadable,
                    "data_file_state": data_file_state,
                }
            if self.load_error is not None:
                return {"state": "load_error", "backup_file": None,
                        "marker_unreadable": False,
                        "data_file_state": data_file_state}
            return {"state": "ok", "backup_file": None,
                    "marker_unreadable": False,
                    "data_file_state": data_file_state}

    def resolve_recovery(self, action: str) -> dict:
        """Explicitly resolve pending recovery.

        ``start_fresh`` writes an empty records file (corrupt backup
        kept; any file currently at the data path -- e.g. a restored
        candidate -- is first backed up to a unique
        ``*.pre-start-fresh-*.bak`` and reported, never silently
        destroyed). ``use_restored_file`` validates the data file
        currently in
        place (restored/fixed by the learner) and only then unblocks.
        """
        if action not in ("start_fresh", "use_restored_file"):
            raise ValueError(
                "action must be 'start_fresh' or 'use_restored_file'")
        with self._locked():
            self._load_locked()
            if not self.recovery_pending:
                raise StorageUnavailableError(
                    "no recovery is pending for the records file",
                    code="no_recovery_pending",
                )
            if action == "use_restored_file":
                _restored_file_gate(self.path, "records")
                try:
                    data = json.loads(self.path.read_bytes().decode("utf-8"))
                    summaries, units, reviews = self._validate(data)
                except (OSError, UnicodeDecodeError,
                        json.JSONDecodeError, ValueError, KeyError,
                        TypeError) as exc:
                    raise StorageUnavailableError(
                        "the restored records file is still not "
                        f"readable as valid records ({exc}); recovery "
                        "stays pending and nothing was changed",
                        code="recovery_restored_file_invalid",
                    ) from None
                if not _clear_recovery_marker(self.path):
                    raise StorageUnavailableError(
                        "the restored records file is valid, but "
                        "the recovery marker could not be removed, "
                        "so recovery stays pending; check folder "
                        "permissions, then choose again",
                        code="recovery_marker_clear_failed",
                    )
                self.recovery_pending = False
                self._summaries, self._units, self._reviews = (
                    summaries, units, reviews)
                return {"state": "ok", "action": action,
                        "backup_file": self.recovery_backup_name}
            # start_fresh: back up any candidate file in place first.
            candidate_backup = _backup_start_fresh_candidate(self.path)
            self._summaries, self._units, self._reviews = [], {}, []
            self.recovery_pending = False
            self.load_error = None
            try:
                self._save_locked()
            except BaseException as exc:
                self.recovery_pending = True
                if candidate_backup is not None:
                    raise StorageUnavailableError(
                        "start-fresh was interrupted while writing "
                        "empty data, so recovery stays pending. "
                        "The file that was at the data path was "
                        f"already backed up as {candidate_backup} "
                        "(not destroyed); check folder permissions, "
                        "then choose start-fresh again",
                        code="recovery_start_fresh_interrupted",
                        candidate_backup_file=candidate_backup,
                    ) from exc
                raise
            if not _clear_recovery_marker(self.path):
                self.recovery_pending = True
                raise StorageUnavailableError(
                    "empty records were written, but the recovery "
                    "marker could not be removed, so recovery "
                    "stays pending; check folder permissions, "
                    "then choose start-fresh again"
                    + (f". The file that was at the data path was "
                       f"backed up as {candidate_backup} "
                       "(not destroyed)"
                       if candidate_backup is not None else ""),
                    code="recovery_marker_clear_failed",
                    candidate_backup_file=candidate_backup,
                )
            return {"state": "ok", "action": action,
                    "backup_file": self.recovery_backup_name,
                    "candidate_backup_file": candidate_backup}


class UserProblemStore:
    """JSON-backed store for problems the learner added themselves.

    Same safety shape as LearningStore: thread + OS file lock,
    reload-under-lock, atomic writes. A missing file with no
    recovery marker means no user problems yet. A corrupt file is
    quarantined marker-first to a unique backup
    (``recovered_backup``) and recovery stays pending -- add/delete
    blocked across restarts -- until the learner explicitly uses a
    restored file or starts fresh; it never silently starts empty.
    A transient IO/permission read error, a marker that cannot be
    written, or a corrupt file that cannot be moved aside sets
    ``load_error`` and add/delete raise StorageUnavailableError so
    the original is never overwritten.
    Only ``user-`` prefixed ids are accepted, so this file can never
    shadow a bundled sample problem.
    """

    def __init__(
        self, path: Union[str, Path] = DEFAULT_USER_PROBLEMS_PATH
    ) -> None:
        self.path = Path(path)
        self.recovered_backup: Optional[Path] = None
        self.load_error: Optional[str] = None
        self.recovery_pending = False
        self.recovery_backup_name: Optional[str] = None
        self.recovery_marker_unreadable = False
        self._problems: list[Problem] = []
        self._thread_lock = threading.RLock()
        with self._locked():
            self._load_locked()

    @contextlib.contextmanager
    def _locked(self):
        with _locked_file(self.path, self._thread_lock):
            yield

    def _load_locked(self) -> None:
        """(Re)load from disk. Caller must hold the lock."""
        self._problems = []
        self.load_error = None
        pending, backup_name, marker_bad, marker_unknown = (
            _read_recovery_marker(self.path))
        self.recovery_pending = pending
        self.recovery_backup_name = backup_name
        self.recovery_marker_unreadable = marker_bad
        if marker_unknown:
            self.load_error = (
                "whether a recovery marker exists could not be "
                "determined (permission or IO error); adding/deleting is "
                "paused and nothing is treated as fresh "
                "or empty -- check folder permissions, then reload"
            )
            return
        if pending:
            if backup_name:
                self.recovered_backup = self.path.with_name(backup_name)
            return
        existence = _path_existence(self.path)
        if existence == "absent":
            return  # fresh store: the only "empty" state
        if existence == "unknown":
            self.load_error = (
                "whether the user-problems file exists could not "
                "be determined (permission or IO error); "
                "adding/deleting is paused and it is not treated "
                "as a fresh empty store -- check folder "
                "permissions, then reload"
            )
            return
        if not self.path.is_file():
            self.load_error = (
                "user-problems path exists but is not a file; "
                "adding/deleting is paused to protect it"
            )
            return
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self.load_error = (
                "user-problems file vanished while loading; "
                "adding/deleting is paused instead of starting "
                "empty -- check the folder, then reload"
            )
            return
        except OSError:
            # Transient IO/permission error is not corruption: leave
            # the original untouched and block add/delete.
            self.load_error = (
                "user-problems file could not be read (permission or "
                "IO error); adding/deleting is paused and the "
                "original file is left untouched -- check "
                "permissions, then reload"
            )
            return
        try:
            data = json.loads(raw.decode("utf-8"))
            self._problems = self._validate(data)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError,
                KeyError, TypeError):
            self._problems = []
            pending, backup, error = _quarantine_corrupt_file(
                self.path, "user_problems", "user-problems",
                "adding/deleting")
            self.recovery_pending = pending
            self.load_error = error
            if backup is not None:
                self.recovered_backup = backup
                self.recovery_backup_name = backup.name

    @staticmethod
    def _validate(data: object) -> list[Problem]:
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("user problem file must be a version 1 object")
        raw = data.get("problems")
        if not isinstance(raw, list):
            raise ValueError("user problem file must contain a 'problems' list")
        if len(raw) > MAX_USER_PROBLEMS:
            raise ValueError("too many user problems in file")
        if not raw:
            return []
        problems = problems_from_data(raw)
        for problem in problems:
            if not problem.id.startswith("user-"):
                raise ValueError("user problem ids must start with 'user-'")
            validate_user_problem_limits(problem)
        return problems

    def _save_locked(self) -> None:
        payload = {
            "version": 1,
            "problems": [problem_to_data(p) for p in self._problems],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(self.path, text)

    def list_problems(self) -> list[Problem]:
        with self._locked():
            self._load_locked()
            return list(self._problems)

    def status(self) -> dict:
        """Load state: ok, recovery_pending, or load_error."""
        with self._locked():
            self._load_locked()
            # data_file_state lets UI/CLI/docs distinguish "original
            # path empty (corrupt file moved aside)" from "a trial
            # restored file is sitting there" -- rollback to the
            # pre-restore state differs between the two.
            data_file_state = _path_existence(self.path)
            if self.recovery_pending:
                return {
                    "state": "recovery_pending",
                    "backup_file": self.recovery_backup_name,
                    "marker_unreadable": self.recovery_marker_unreadable,
                    "data_file_state": data_file_state,
                }
            if self.load_error is not None:
                return {"state": "load_error", "backup_file": None,
                        "marker_unreadable": False,
                        "data_file_state": data_file_state}
            return {"state": "ok", "backup_file": None,
                    "marker_unreadable": False,
                    "data_file_state": data_file_state}

    def _ensure_writable_locked(self) -> None:
        if self.recovery_pending:
            raise StorageUnavailableError(
                "recovery is pending for the user-problems file: "
                "choose to use a restored file or start fresh "
                "before adding or deleting",
                code="user_problems_recovery_pending",
            )
        if self.load_error is not None:
            raise StorageUnavailableError(
                self.load_error, code="user_problems_load_error")

    def resolve_recovery(self, action: str) -> dict:
        """Explicitly resolve pending recovery (see LearningStore)."""
        if action not in ("start_fresh", "use_restored_file"):
            raise ValueError(
                "action must be 'start_fresh' or 'use_restored_file'")
        with self._locked():
            self._load_locked()
            if not self.recovery_pending:
                raise StorageUnavailableError(
                    "no recovery is pending for the user-problems file",
                    code="no_recovery_pending",
                )
            if action == "use_restored_file":
                _restored_file_gate(self.path, "user-problems")
                try:
                    data = json.loads(self.path.read_bytes().decode("utf-8"))
                    problems = self._validate(data)
                except (OSError, UnicodeDecodeError,
                        json.JSONDecodeError, ValueError, KeyError,
                        TypeError) as exc:
                    raise StorageUnavailableError(
                        "the restored user-problems file is still "
                        f"not readable as valid problems ({exc}); "
                        "recovery stays pending and nothing was "
                        "changed",
                        code="recovery_restored_file_invalid",
                    ) from None
                if not _clear_recovery_marker(self.path):
                    raise StorageUnavailableError(
                        "the restored user-problems file is valid, "
                        "but the recovery marker could not be "
                        "removed, so recovery stays pending; check "
                        "folder permissions, then choose again",
                        code="recovery_marker_clear_failed",
                    )
                self.recovery_pending = False
                self._problems = problems
                return {"state": "ok", "action": action,
                        "backup_file": self.recovery_backup_name}
            # start_fresh: back up any candidate file in place first.
            candidate_backup = _backup_start_fresh_candidate(self.path)
            self._problems = []
            self.recovery_pending = False
            self.load_error = None
            try:
                self._save_locked()
            except BaseException as exc:
                self.recovery_pending = True
                if candidate_backup is not None:
                    raise StorageUnavailableError(
                        "start-fresh was interrupted while writing "
                        "empty data, so recovery stays pending. "
                        "The file that was at the data path was "
                        f"already backed up as {candidate_backup} "
                        "(not destroyed); check folder permissions, "
                        "then choose start-fresh again",
                        code="recovery_start_fresh_interrupted",
                        candidate_backup_file=candidate_backup,
                    ) from exc
                raise
            if not _clear_recovery_marker(self.path):
                self.recovery_pending = True
                raise StorageUnavailableError(
                    "empty user-problems data was written, but "
                    "the recovery marker could not be removed, "
                    "so recovery stays pending; check folder "
                    "permissions, then choose start-fresh again"
                    + (f". The file that was at the data path was "
                       f"backed up as {candidate_backup} "
                       "(not destroyed)"
                       if candidate_backup is not None else ""),
                    code="recovery_marker_clear_failed",
                    candidate_backup_file=candidate_backup,
                )
            return {"state": "ok", "action": action,
                    "backup_file": self.recovery_backup_name,
                    "candidate_backup_file": candidate_backup}

    def add(self, problem: Problem) -> Problem:
        """Append one validated user problem and persist it."""
        if not problem.id.startswith("user-"):
            raise ValueError("user problem ids must start with 'user-'")
        validate_user_problem_limits(problem)
        with self._locked():
            self._load_locked()
            self._ensure_writable_locked()
            if any(p.id == problem.id for p in self._problems):
                raise ValueError(f"duplicate problem id {problem.id!r}")
            if len(self._problems) >= MAX_USER_PROBLEMS:
                raise ProblemValidationError(
                    "too_many_problems",
                    f"you can add at most {MAX_USER_PROBLEMS} problems; "
                    "delete one first",
                )
            self._problems.append(problem)
            self._save_locked()
            return problem

    def delete(self, problem_id: str) -> bool:
        """Delete one user problem. False when no such id exists."""
        with self._locked():
            self._load_locked()
            self._ensure_writable_locked()
            remaining = [p for p in self._problems if p.id != problem_id]
            if len(remaining) == len(self._problems):
                return False
            self._problems = remaining
            self._save_locked()
            return True
