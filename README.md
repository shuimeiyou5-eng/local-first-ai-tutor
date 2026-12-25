# local-first-ai-tutor

An AI tutor that never lets the AI decide whether an answer is right:
AI explanations are drafts, and grading is done by independent exact
checks. Built by a technical-high-school student in Japan for exam
study.

![Demo: pick a problem, reveal a hint, answer, get graded locally](docs/images/demo.gif)

**Status: early stage; v0.1.0 released on 2026-12-14 and v0.2.0
released on 2026-12-21.** The core
described below is implemented and tested, and there is a simple local
web UI. A real Ollama connection was verified on one Windows 11 Pro
machine with a small CPU-only model (`qwen2.5:0.5b`) on 2026-12-16;
larger models, GPU setups, and other environments are not verified yet
(see the [verification report](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/1#issuecomment-7756596757)). No claim is made
about adoption beyond one external quick-start trial reported on
Windows 11 in [issue #3](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/3). See
[ROADMAP.md](ROADMAP.md) for what is and is not built yet.

**Write-up (Zenn):** [Built by a Technical High School Student: A Local
Tutor That Doesn't Leave Grading to AI](https://zenn.dev/shuimeiyou5_eng/articles/ef69d7f87d8062?locale=en)
— design notes on the `undecided` grading state and the initial local
Ollama test on real hardware (2026-12-16). The English version is
AI-translated by Zenn and may contain errors; the
[Japanese original](https://zenn.dev/shuimeiyou5_eng/articles/ef69d7f87d8062)
is authoritative.

## Principles

1. **Answers stay local by default.** Answers stay on the learner's
   machine by default. The only way an answer leaves is if the learner
   explicitly opts in to including it in a copy-paste request for an
   external AI service (with a warning). Summary sync is designed but
   not implemented yet; if added, it will be opt-in, off by default,
   and previewed before sending (see [PRIVACY.md](PRIVACY.md)).
2. **AI drafts, independent checks verify.** An AI explanation is always
   labelled a draft. A result becomes "verified" only through a check
   that does not depend on the AI, such as mathematical equivalence or
   matching a fixed expected answer.
3. **Undecided is a real answer.** If the checker cannot parse or decide
   a math answer, the result is `undecided` — never silently marked
   incorrect, and never counted against the learner's mastery.
4. **Works with no AI connected.** Grading and the daily quest run on
   fixed answers and deterministic rules. AI help is an add-on that can
   be swapped (copy-paste request → local model) without changing
   screens or record formats.
5. **No guessing.** Facts are registered only after checking an official
   source. The tutor says "I don't know" instead of inventing.

## What works today

- Grading for math by **exact** equivalence (rational-function
  normalization with `Fraction` coefficients: `(x-3)(x-2)` =
  `x^2-5x+6`, `2^7` = `128`, `1/2` = `0.5`, but `0` != `0.0000000001`
  and `x/x` is not verified-equal to `1` because the domains differ),
  with answer-form requirements judged separately (a factoring problem
  rejects the expanded polynomial), provisional sampling outside the
  exact grammar (never `verified`), English (whitespace-tolerant,
  case-sensitive by default), and exact text — all with an explicit
  `undecided` state. See [docs/grading.md](docs/grading.md).
- A local web UI in English and Japanese (standard library only, binds
  to `127.0.0.1` only, responsive for phones): pick a sample problem,
  reveal staged hints, submit an answer, see the grade, today's quest,
  and weak units to review. Expected answers are not included in API
  responses to the browser; API calls require a per-session token and loopback
  Host/Origin headers (CSRF / DNS-rebinding defence).
- **Your own problems**: add a problem from the web UI (prompt,
  expected answer, unit, kind — math / English / exact text — optional
  hints, required answer form for math, case sensitivity for English)
  and study it exactly like a bundled sample: grading, hints, quest,
  weak units and records all include it. User problems are stored in
  a JSON file on your machine (`data/user_problems.json` by default;
  only that default location in a repository checkout is gitignored,
  so a custom `--user-problems` path may be tracked or synced by
  other tools — choose it accordingly). Limits: up to 500 problems,
  prompt up to 2000 characters, expected answer up to 1000, up to 10
  hints. The expected answer is not included in responses to the
  browser, so a problem cannot be edited after adding — delete it and
  add it again to change it. Bundled samples cannot be deleted. Only
  add problems you made yourself or are allowed to use. A math
  expected answer must itself grade as correct (undefined answers
  such as `1/0`, unit-bearing answers such as `5 cm` — letters are
  read as variables — or an answer not in the required form are
  rejected at registration; use exact text kind for unit answers).
  Deleting a problem discards its review schedule; re-adding it does
  not restore the schedule.
- Local learning records in a JSON file on your machine
  (`data/learning_records.json` by default; gitignored at that
  default location). Summaries only — submitted answers are not
  stored. The records export does **not** include problems you
  added; back up `data/user_problems.json` separately. CLI export
  (`--out`) only creates a new file and never overwrites an
  existing one — there is no `--force`, so choose a new file name
  each time (see
  [PRIVACY.md](PRIVACY.md) for backup/restore steps). If a data file
  is corrupt, it is backed up and writing/export pause — even after
  restarting — until you explicitly choose to use a restored file or
  start fresh in the UI banner or via the `recover` command; empty
  data is never silently continued.
- Weak-unit review list and a deterministic daily quest that works even
  with a 10-minute budget.
- Optional AI help, only when you ask for it:
  - a copy-paste request builder that contains the problem prompt
    text and does **not** include your answer unless you explicitly
    opt in (with a warning) — pasting it into an external AI service
    sends the prompt there, and
  - an Ollama adapter that talks only to the configured loopback
    endpoint (proxies disabled, redirects refused) and sends it the
    problem prompt; what that endpoint does beyond this app is
    outside this app's control. Its output is labelled a draft. If
    Ollama is not running, the UI says so instead of faking a reply.

Sample problems are bundled inside the Python package, so an installed
copy works without a repository checkout. Not built yet: accounts or
cloud sync, automatic material ingestion from your files, and a
content library beyond the bundled samples and problems you add
yourself. The unit-test GitHub Actions workflow (Windows /
macOS / Ubuntu x Python 3.10/3.12, including a clean-install smoke
test) passed in CI on 2026-12-14. A real Ollama connection was
verified against a live server on one Windows 11 Pro machine with
`qwen2.5:0.5b` (CPU only) on 2026-12-16 — see the
[verification report](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/1#issuecomment-7756596757).
Other models and environments remain unverified; see
[ROADMAP.md](ROADMAP.md).

## Quick start

Requires Python 3.10 or newer. No third-party dependencies.

### Windows

1. Install Python from <https://www.python.org/downloads/> and tick
   **"Add python.exe to PATH"** during setup.
2. Open PowerShell and run:

```powershell
git clone https://github.com/shuimeiyou5-eng/local-first-ai-tutor.git
cd local-first-ai-tutor
py -m tutor_agent demo
py -m tutor_agent serve
```

If `py` is not recognized, use `python` instead:

```powershell
python -m tutor_agent demo
python -m tutor_agent serve
```

3. Open <http://127.0.0.1:8765/> in your browser. Press `Ctrl+C` in
   PowerShell to stop.

If `git` is not installed, download the repository as a ZIP from GitHub,
extract it, and run the same commands inside the extracted folder (using `python` instead of `py` if needed).

### macOS / Linux

```bash
git clone https://github.com/shuimeiyou5-eng/local-first-ai-tutor.git
cd local-first-ai-tutor
python3 -m tutor_agent demo
python3 -m tutor_agent serve
```

Then open <http://127.0.0.1:8765/>. To study your own material, use
"Add your own problem" in the web UI; it is saved in
`data/user_problems.json` next to your learning records (override with
`--user-problems PATH`).

### Optional: local Ollama

Install [Ollama](https://ollama.com/), pull a model
(`ollama pull llama3.1`), then enter the model name in the web UI and
press "Ask local Ollama". The request goes only to `127.0.0.1:11434` on
your machine, and only when you press the button.

## Using the library

```python
from tutor_agent import Problem, UnitProgress, grade, plan_quest

problem = Problem(
    id="math-quadratic-factor-p01",
    unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.",
    expected_answer="(x-2)(x-3)",
    kind="math",
    required_form="factored",
)
print(grade(problem, "(x-3)(x-2)"))   # status="correct", verified=True
print(grade(problem, "I don't know")) # status="undecided", verified=False

quest = plan_quest(
    [UnitProgress("english-grammar", attempts=10, correct=3)],
    minutes_budget=10,
)
print(quest)  # one 10-minute item; short budgets still produce a plan
```

## Development

```bash
python3 -m unittest discover -s tests -v
python3 scripts/check_public.py   # secret/personal-data scan
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [PRIVACY.md](PRIVACY.md),
[SECURITY.md](SECURITY.md), [docs/architecture.md](docs/architecture.md),
[docs/grading.md](docs/grading.md), and [README.ja.md](README.ja.md)
(Japanese). Browser E2E tests live in `tests_e2e/` (Playwright) and run
in CI; they are not part of unit-test discovery.

## License

MIT
