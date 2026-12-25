# Roadmap

Honest status: this is an early-stage project; v0.1.0 was released on
2026-12-14. Items are only marked done when they are implemented and
tested.

## Order of work

1. **Publish properly** — public repository, no personal data, secret
   scan in CI. *(Done 2026-12-14; both CI workflows pass.)*
2. **Fix bugs** — grading equivalence, undecided state, privacy of
   copy-paste requests, short-budget quests. *(Done for the known
   list; see CHANGELOG.)*
3. **Usable simple version** — local UI, sample problems, local
   records, review scheduling, optional local Ollama. *(Done; see
   "Implemented" below.)*
4. **v0.1.0 release** — tag a release once the simple version has been
   used end-to-end and the docs match reality. *(Done 2026-12-14.)*
5. **Third-party trial and feedback** — ask real learners to try it,
   collect issues, fix what breaks. *(Started: one external
   quick-start trial on Windows 11 was reported in issue #3 on
   2026-12-24, and the README `python` fallback came from it.
   Broader learner feedback is still wanted.)*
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
- Copy-paste AI requests (prompt included, answer excluded by
  default) and loopback-only Ollama drafts on explicit request;
  both send the problem prompt text, stated in the UI.
- User-added problems from the web UI (v0.2.0): prompt,
  expected answer, unit, kind, hints, math answer form and English
  case sensitivity, stored in a local JSON file
  (`data/user_problems.json` by default; size/count limits, unique
  corrupt-file backups, load-error write blocking) and merged with
  the bundled samples everywhere. Delete is supported; editing is
  not, because expected answers are not included in API responses
  to the browser. This is a hand-entry tool, not yet a complete
  daily-driver content library.

## Written but not yet verified

- README screenshot/demo GIF — done: captured from the local UI with
  sample problems only and committed under docs/images/.
- Real Ollama connection — verified on 2026-12-16 on one Windows 11
  Pro machine with `qwen2.5:0.5b` (CPU only): grading and a labelled
  draft explanation were confirmed end to end (see the
  [verification report](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/1#issuecomment-7756596757)).
  Larger models (3B+), GPU setups, wrong-answer hints, repeated
  requests, and Ollama-absent/timeout behaviour on a live server are
  not verified yet. Note the generated explanation was in English
  under the Japanese UI; a code fix to pass the UI language to
  Ollama requests was pushed on 2026-12-16, but whether the 0.5B
  model actually follows the Japanese instruction on a real machine
  has not been re-verified yet.
- Windows/macOS behaviour on real machines — the CI matrix
  (Windows/macOS/Ubuntu x Python 3.10/3.12, including the clean-install
  smoke test) passed on 2026-12-14. One real Windows 11 Pro machine
  has been tried (see above); no real macOS machine has been tried
  yet.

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
  and lessons from them locally. (Typing in your own problems by hand
  in the web UI is implemented; automatic generation from files is
  not.)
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
