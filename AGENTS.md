# AGENTS.md

Rules for AI agents (and humans) working on this repository.

## Never

- Never fabricate users, stars, downloads, issues, reviews, or
  development history.
- Never describe unimplemented or unverified features as working.
  Distinguish "verified by running it" from "written but untested".
- Never commit personal data: learning records, scores, names, email
  addresses, credentials, tokens, or anything from a private study
  system. Sample problems must be original; no textbook or exam
  content.
- Never publish, push, release, or submit applications on the
  maintainer's behalf without explicit approval of the exact file list
  and content.
- Never weaken the privacy boundaries: loopback-only server and
  Ollama adapter, proxies disabled, redirects refused, expected answers
  never sent to the browser, submitted answers never stored or synced,
  copy-paste requests exclude the answer by default.
- Never make grading mark an undecidable answer incorrect. The
  `undecided` state is a feature, not a bug.

## Always

- Run the full test suite before claiming anything works:
  `python3 -m unittest discover -s tests -v`
- Run the secret/personal-data scan:
  `python3 scripts/check_public.py`
- Add tests for behavior changes, especially grading, privacy, and
  storage.
- Keep the standard-library-only rule (Python 3.10+).
- Update CHANGELOG.md (Unreleased) and, when behavior changes,
  PRIVACY.md / docs/architecture.md / ROADMAP.md in the same change.
- Use a GitHub noreply email for commits
  (`ID+username@users.noreply.github.com`).
- Say plainly what was verified by running and what was not (for
  example: real Ollama servers and GitHub Actions cannot be verified
  from a local checkout alone).
