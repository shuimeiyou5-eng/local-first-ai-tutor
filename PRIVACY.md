# Privacy

This project is local-first: your answers stay on your machine by default.

## What is stored, and where

- The web UI keeps only your language preference (English/Japanese)
  in the browser's localStorage. No learning data is stored there.
- Learning records live in a single JSON file on your machine
  (`data/learning_records.json` by default). They contain attempt
  **summaries** only: problem/unit ids, timestamp, duration, mode
  (study/practice/mock), first-attempt flag, correctness
  (correct/incorrect/undecided), hint count, diagram-viewed flag,
  self-declared support, and optional self-evaluation.
- **Submitted answers are not stored.** Neither is free-text work.
- The `data/` directory is gitignored and must never be committed.

## What leaves your machine

Nothing, by default. There is no account, no telemetry, and no cloud
sync in the current version.

Two explicit, learner-triggered exceptions:

1. **Copy-paste AI requests.** The generated request does not include
   your answer unless you explicitly opt in. If you paste a request
   into an external AI service, whatever it contains is sent to that
   service — the UI warns you when the answer is included.
2. **Local Ollama.** Only when you press the button, and only to
   `127.0.0.1` on your own machine. Proxies are disabled and redirects
   are refused, so the request cannot be forwarded elsewhere by this
   app.

## Sync design (not implemented yet)

If summary sync is added later, it will be off by default, opt-in, and
show a preview of exactly what would be sent before sending. The sync
payload is the summary format above and never includes answers.

## Export

`python -m tutor_agent export` (or the UI export button) produces a
JSON backup of your summaries, unit progress, and review schedule. It
does not contain submitted answers, but it is still personal data:
store it somewhere private and do not publish it. The export itself
carries this warning.

## Repository hygiene

Contributors must never commit personal records, credentials, or
third-party copyrighted material. `scripts/check_public.py` scans for
likely secrets and email addresses and is run in CI.
