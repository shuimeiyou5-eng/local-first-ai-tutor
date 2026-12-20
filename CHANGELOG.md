# Changelog

All notable changes to this project are documented here. This project
follows a simple version scheme; 0.x means early stage.

## 0.2.0 (unreleased)

Version prepared in `pyproject.toml`; tagging and releasing wait for
the maintainer's approval. The release date is added at release time.

### Added

- Add your own problems from the local web UI (English/Japanese):
  prompt, expected answer, unit, kind (math / English / exact text),
  optional hints (up to 10), required answer form for math, and case
  sensitivity for English. User problems are stored in a JSON file
  on the learner's machine (`data/user_problems.json` by default;
  only that default location in a repository checkout is gitignored),
  with atomic and lock-protected writes, unique corrupt-file
  backups, load-error write blocking, at most 500 problems, and
  merge with the bundled samples for grading, hints, quest, weak
  units and records. Expected answers are not included in API
  responses to the browser, so user problems can be deleted but not
  edited
  (delete and re-add). Bundled samples cannot be deleted. Invalid
  input is rejected with clear English/Japanese errors and writes
  nothing. `serve` accepts `--user-problems PATH` (default:
  `user_problems.json` next to the `--data` file).

- Added links in both READMEs to the Zenn write-up and its
  AI-translated English version, with the Japanese original identified
  as authoritative.
- README demo GIF/screenshots and project story line; privacy wording
  corrected so the copy-paste opt-in exception and the not-yet-built
  summary sync are stated accurately.

### Fixed

- Recovery-pending persistence: after a corrupt records or
  user-problems file is backed up, a sidecar marker keeps
  writes/export blocked across restarts until the learner explicitly
  chooses to use a validated restored file or start fresh (UI banner
  buttons or the new `recover` CLI command; backup kept). Records
  load/recovery state now has a UI banner like user problems, grade
  and review-schedule failures are shown visibly, review-list fetch
  failures are not swallowed, and export refusal distinguishes
  recovery-pending from permission errors (EN/JA error codes).
  Binary writes use `O_BINARY` where available; CLI export
  refuses to overwrite the configured `--user-problems` file
  (aliases/symlinks) and recovery markers; timezone-naive timestamps in a
  restored records file are treated as corrupt schema instead of
  crashing the review list. Final hardening round: the recovery
  marker is written before the corrupt file is moved (a marker
  failure leaves the original in place for re-detection, never a
  fresh empty store); export also refuses default store
  locations, lock files, store-named files anywhere and
  store-looking contents, so forgetting `--user-problems` cannot
  destroy a custom problems file; path-collision checks include
  both stores' marker/lock sidecars (serve, export, recover);
  start-fresh backs up any candidate file at the data path first
  and reports where; quest/review load failures clear stale lists
  with an EN/JA error; recovery completion messages survive the
  reload and name the candidate backup. Final round: CLI export
  has no `--force` at all in v0.2.0 — `--out` must be a new file
  name and any existing target (including a previous export) is
  refused in English and Japanese; when existence of a data or
  recovery-marker file cannot be determined (stat permission/IO
  error) the store blocks with a load error instead of looking
  fresh/empty or recovery-free; a recovery marker that cannot be
  removed keeps recovery pending and is reported as not completed;
  the review list distinguishes "nothing due" from "cannot load"
  (recovery-pending/load-error state in API and UI, EN/JA); restore
  docs name the pre-restore pair as the rollback target with
  numbered backup/restore/rollback steps. Small final round:
  the review list also reports cannot-show-in-full when only the
  added-problems file is unreadable/recovery-pending (API
  `user_problems_state` + EN/JA UI, never "no reviews due");
  rollback steps cover a data path that was absent before the
  restore (move the trial file aside, restore marker/backup,
  absence itself is the pre-restore state; store status reports
  `data_file_state`); a start-fresh interrupted after the
  candidate backup (write failure or marker-clear failure)
  names the `*.pre-start-fresh-*.bak` backup in the UI/CLI
  error; restored-file checks distinguish absent / non-file /
  existence-unknown; export protected-name checks are
  case-insensitive and a mid-write export failure removes the
  incomplete file instead of leaving it looking complete.

- Math expected answers are validated with the grading criteria at
  registration and on file load: undefined answers (e.g. `1/0`),
  answers the checker cannot decide, and answers not in the required
  form are rejected instead of registering an unanswerable problem.
  Grading error messages no longer include detail derived from the
  expected answer.
- `serve` rejects `--data` / `--user-problems` / `--problems` paths
  that point to the same file. Deleting a user problem discards its
  review-schedule entries, and quest/weak-unit/review views only
  show units and problems that still exist.
- Data-loss hardening after third-party re-check: transient
  IO/permission read errors no longer move a store file aside or
  start empty (original untouched, writes blocked); corrupt-schema
  records recover via backup instead of raising; CLI export refuses
  silent overwrite (never the data files) and
  fails instead of exporting empty when records cannot be loaded;
  path-collision checks resolve symlink/hardlink/case aliases;
  partial successes (record saved but review scheduling failed,
  problem deleted but schedule cleanup failed) are reported as such
  instead of plain failure; unit-bearing math answers (`5 cm`) are
  rejected at registration; due reviews show a prompt excerpt with
  an open button.
- Docs matched to reality after the v0.1.0 release: README (English
  and Japanese) and ROADMAP no longer say "pre-release" / "not yet",
  and the Windows/macOS CI result is recorded accurately.

## 0.1.0 - 2026-12-14

### Fixed

- E2E: wait for problem `<option>` elements to be attached rather
  than visible (options in a closed `<select>` are never visible).
- Web UI script: a literal newline inside a JavaScript string made
  the whole embedded script a syntax error, so the problem list
  never loaded in a real browser (found by the CI E2E job). Fixed
  and covered by a regression test. Both CI workflows (unit tests
  and Playwright E2E) passed on 2026-12-14. The unit-test workflow
  (Windows/macOS/Ubuntu x Python 3.10/3.12, including the clean
  install smoke test) passed in CI on 2026-12-14.

### Added

- Exact math grading: rational-function normalization with `Fraction`
  coefficients, domain-restriction comparison (`x/x` is not
  verified-equal to `1`), separate answer-form judgment
  (`required_form`: factored/expanded/value), and provisional
  (never-verified) sampling outside the exact grammar. Resource caps
  make pathological expressions fail fast. Design and the SymPy
  comparison are in docs/grading.md.
- Web security: per-session API token, loopback Host/Origin/Referer
  validation, strict `application/json` Content-Type on POST.
- Bilingual (English/Japanese) responsive web UI with a language
  toggle; switching problems resets answer, AI-sharing consent,
  self-evaluation, support checkbox, and hints.
- Sample problems bundled inside the Python package
  (`importlib.resources`), so installed copies work without a checkout.
- Concurrent-safe learning-record storage (thread + OS file lock,
  reload-under-lock, atomic writes).
- CI: Windows/macOS/Ubuntu x Python 3.10/3.12 matrix with a
  fresh-environment install smoke test, plus a Playwright E2E
  workflow (tests_e2e/) capturing screenshots; both workflows passed
  in CI on 2026-12-14.

- Math grading by equivalence (factor order, expanded form, powers,
  fractions/decimals, `sqrt(...)`) with a safe parser — no `eval`.
- `undecided` grading state: empty, unparseable, or undecidable answers
  are never marked incorrect and do not affect mastery.
- English grading that trims/collapses whitespace only, case-sensitive
  by default.
- Local web UI (loopback only): sample problems, staged hints in study
  mode, answer preview for math notation, today's quest with rationale,
  weak-unit review, spaced review scheduling (1/3/7/14/30 days, hidden
  until due), and records export with a privacy warning.
- Local JSON learning-record store (summaries only, atomic writes,
  corrupt-file backup) and problem-set loading with schema validation.
- Copy-paste AI request builder that excludes the learner's answer by
  default, and a hardened loopback-only Ollama adapter (proxies
  disabled, redirects refused, response size cap).
- Short-budget quest planning (a 10-minute budget produces a plan).
- CLI: `serve`, `demo`, and `export` subcommands.
- `scripts/check_public.py` secret/personal-data scanner, CI workflow,
  issue templates, and project docs (CONTRIBUTING, SECURITY, PRIVACY,
  ROADMAP, AGENTS, Japanese README).

### Fixed

- Numeric sampling treated `0` and `0.0000000001` as equivalent, and
  sampling agreement counted as verified; both are now exact or
  provisional respectively.
- A factoring problem accepted the expanded polynomial; form is now
  judged separately from equivalence.
- Mathematically equivalent answers were marked incorrect by exact-text
  matching.
- English grading ignored case and all internal whitespace.
- Copy-paste requests always included the learner's answer, which would
  have sent it to an external service when pasted.
- Quests shorter than one item produced an empty plan.
