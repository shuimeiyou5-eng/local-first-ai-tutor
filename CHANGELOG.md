# Changelog

All notable changes to this project are documented here. This project
follows a simple version scheme; 0.x means early stage.

## Unreleased

### Added

- Added links in both READMEs to the Zenn write-up and its
  AI-translated English version, with the Japanese original identified
  as authoritative.
- README demo GIF/screenshots and project story line; privacy wording
  corrected so the copy-paste opt-in exception and the not-yet-built
  summary sync are stated accurately.

### Fixed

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
