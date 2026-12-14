# Roadmap

Honest status: this is an early-stage, pre-release project. Items are
only marked done when they are implemented and tested.

## Order of work

1. **Publish properly** — public repository with clean history, no
   personal data, secret scan in CI. *(In progress.)*
2. **Fix bugs** — grading equivalence, undecided state, privacy of
   copy-paste requests, short-budget quests. *(Done for the known
   list; see CHANGELOG.)*
3. **Usable simple version** — local UI, sample problems, local
   records, review scheduling, optional local Ollama. *(Done; see
   "Implemented" below.)*
4. **v0.1.0 release** — tag a release once the simple version has been
   used end-to-end and the docs match reality. *(Not yet.)*
5. **Third-party trial and feedback** — ask real learners to try it,
   collect issues, fix what breaks. *(Not yet; no users to report.)*
6. **Continued improvement** — iterate on feedback, grow the original
   problem set, keep maintenance visible. *(Ongoing after release.)*
7. **Apply to support programs** (for example Codex for Open Source)
   only once there is a real, maintained project to show. *(Not yet.)*

## Implemented

- Math grading with exact equivalence, separate answer-form judgment,
  provisional sampling outside the exact grammar, and `undecided`
  state (see docs/grading.md); English/exact grading; answer preview.
- Bilingual (English/Japanese) responsive local UI with CSRF /
  DNS-rebinding defences; sample problems bundled in the package;
  concurrent-safe local record storage.
- Study/practice/mock modes; hints only in study mode, hidden until
  requested and counted separately from correctness; viewing a problem
  creates no record.
- Local records (summaries only), weak-unit list, quest with rationale,
  spaced review at 1/3/7/14/30 days (hidden until due), JSON export
  with privacy warning.
- Copy-paste AI requests (answer excluded by default) and loopback-only
  Ollama drafts on explicit request.

## Written but not yet verified

- Playwright E2E workflow with screenshots — the unit-test workflow
  (OS/Python matrix, fresh-install smoke test) passed in CI on
  2026-12-14; the E2E job's first run failed on a selector-visibility
  timeout and its fix is pending CI verification. No screenshot is
  in the README until one is actually captured from the running UI
  by the E2E job.
- Real Ollama connection — the adapter is tested with mocks and by
  its honest failure when Ollama is absent; no live Ollama server was
  available to verify against.
- Windows/macOS behaviour — covered by the CI matrix once it runs;
  not verified on real machines yet.

## Planned (not implemented)

- **Staged practice**: matching (diagram ↔ expression), ordering steps,
  fill-in-the-blank, and free-text plan writing that is self-checked
  and never auto-graded or counted in scores.
- **Richer modes**: timed mock sessions with explanations after submit;
  diagrams that stay hidden until requested (and are counted when
  viewed, never revealing the answer by default).
- **Import with preview**: importing an exported backup must show a
  merge preview and validate the file before changing anything.
- **Timetable**: plan around a life schedule and study-time caps
  without force-filling time for unregistered material.
- **Exam-date registry**: dates entered manually only, with a source
  URL required; never guess or auto-fill future dates.
- **Material ingestion**: drop in your own files and generate problems
  and lessons from them locally.
- **Summary sync** (opt-in, off by default, preview before sending).
- **More original sample problems** across subjects and units.
- **Model-selection test** before any local model is trusted for
  marking drafts: falsely "correcting" a correct answer is a hard
  failure.

## Explicitly not planned

- Cloud accounts or sending answers to a remote AI by default.
- AI grading of free-text answers as a final verdict.
- Publishing personal learning data or third-party copyrighted
  material in this repository.
