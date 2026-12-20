# Architecture

## Shape: one entry, one record stream

- **Entry — "today's quest".** One screen shows the quest (with the
  reason each unit was chosen), weak units, due reviews, practice, and
  records export. There are no duplicate entry points for the same job.
- **One record stream.** Solving a problem records one attempt summary;
  quest, weak-unit list, review schedule, and export all read from that
  single stream. Viewing a problem or revealing a hint creates no
  record — only submitting does.

## Modes

- **Study**: hints allowed. Hint content is hidden until requested and
  the count is recorded separately from correctness.
- **Practice**: unaided, no hints.
- **Mock**: unaided; the learner times themselves in this version.

First submissions and resubmissions are distinguished
(`first_attempt`), as are mode, duration, diagram-viewed,
self-declared support, and optional self-evaluation — all recorded
separately from correctness.

## Grading

Grading never involves an AI model.

- **Math** (`kind="math"`): a safe recursive-descent parser (no
  `eval`) reads numbers, single-letter variables, `+ - * / ^`,
  parentheses, implicit multiplication (`2x`, `(x-2)(x-3)`), and
  `sqrt(...)`. Equivalence, answer form (`required_form`), and
  provisional/undecided are three separate judgments; equivalence is
  decided exactly by rational-function normalization with `Fraction`
  coefficients, including domain restrictions (`x/x` is not
  verified-equal to `1`). Numeric sampling is only a fallback outside
  the exact grammar and is always provisional (`verified=False`).
  Unparseable notation, words, and unsupported functions produce
  **`undecided`**, never `incorrect`. Resource caps make pathological
  input fail fast. See [grading.md](grading.md) for the full design
  and the SymPy comparison. A preview endpoint shows how notation will
  be read before submitting.
- **English** (`kind="english"`): trim and collapse whitespace only;
  case-sensitive by default; internal spaces and punctuation matter.
- **Exact** (`kind="exact"`): exact text after trimming.
- Empty answers are `undecided`. Undecided and provisional attempts
  are stored as summaries but do not change mastery.

## Privacy boundary

| Data | Where it lives |
| --- | --- |
| Submitted answers, free-text work | Learner's machine only; answers are not stored at all |
| Attempt summaries (ids, time, duration, mode, correctness, hint count, support flags) | Local JSON file; may sync in future only with opt-in + preview |
| User-added problems (prompt, expected answer, unit, hints) | Local JSON file (`data/user_problems.json` by default; only that default location is gitignored); expected answers not included in API responses to the browser |
| Export | Local file with an explicit personal-data warning |

The web UI binds to loopback only and refuses non-loopback binds.
Expected answers are not included in API responses to the browser;
hints are revealed one
at a time on request. API requests require a per-session token,
loopback `Host`/`Origin`/`Referer` headers, and (for POST) an
`application/json` Content-Type — CSRF and DNS-rebinding defences.
Request bodies are size-limited and validated. Switching problems
resets the answer, AI-sharing consent, self-evaluation, support
checkbox, and hint state. The UI is bilingual (English/Japanese) and
responsive; only the language preference is kept in localStorage.
Learning-record writes are serialized with a thread lock plus an OS
file lock and reload-under-lock, so concurrent writers do not lose
records; writes are atomic (temp file + replace). User-added problems
use the same locked/atomic pattern in their own file, with strict
validation and size/count limits (500 problems, prompt 2000 chars,
expected answer 1000 chars, 10 hints of 500 chars) and generated
`user-<uuid>` ids that can never shadow a bundled sample. They merge
with the samples for grading, hints, quest, weak units and records.
Because expected answers are not included in API responses to the
browser, user problems can be added and deleted but not edited.
A corrupt store file (unparseable or wrong schema, including
timezone-naive timestamps) is quarantined marker-first: the
recovery-pending sidecar marker (naming the planned backup) is
written before the file is moved to that uniquely named backup, so
a marker-write failure leaves the original in place for the next
start to detect again instead of a fresh empty store. The marker
blocks writes/export across restarts until the learner explicitly
resolves it (use a validated restored file, or start fresh;
backups kept, and start-fresh first backs up any candidate file at
the data path to a unique `*.pre-start-fresh-*.bak`; if the marker
cannot be removed, recovery stays pending and is reported as not
completed). A transient IO/permission read error instead leaves
the original untouched and blocks writes, as does a corrupt file
that cannot be moved aside, and as does an existence check that
cannot be determined (stat permission/IO error on the data or
marker path) — none is treated as empty or recovery-free, and
error codes/messages distinguish recovery-pending from permission
errors. The review API/UI likewise distinguishes "nothing due"
from recovery-pending/load-error. Export only creates a new
`--out` file (no `--force` in v0.2.0; any existing target,
including a previous export, is refused EN/JA, and never the
records/user-problems files incl. aliases and default locations,
their recovery markers or lock files, store-named files anywhere,
or store-looking contents), and fails rather than exporting empty
when records cannot be loaded or recovery is pending. Binary writes use
O_BINARY where available. Math expected answers must grade as
correct against themselves (including required form) at
registration and on load, through one shared validation path for
UI input and the saved file; unit-bearing math answers are rejected
because letters are read as variables.

## AI as a replaceable part

The AI sits behind adapters, and the UI and record formats do not
change between them:

1. **Not connected** — grading, quest, and review run on fixed answers
   and deterministic rules.
2. **Copy-paste request** — built locally; contains the problem
   prompt and excludes the learner's answer by default. Including
   the answer is an explicit opt-in with a warning, because pasting
   sends the contents, prompt included, to an external service.
3. **Local model (Ollama)** — explicit button press only, loopback
   literal hosts only, environment proxies disabled, redirects refused,
   response size capped, output labelled a draft. If Ollama is absent,
   the UI reports unavailability instead of faking a reply.

Model tiers for future local-model routing: light (everyday questions
and marking drafts), medium (explanations and material creation),
giant (async-only deep verification; output still a draft, never a
verdict). Escalation is triggered by disagreement or an explicit
learner request, never by a model's self-reported confidence alone.
Before a model is trusted for marking drafts it must pass a frozen
selection test where falsely "correcting" a correct answer is a hard
failure.

## Review scheduling

Spaced review at 1/3/7/14/30-day intervals. A wrong or undecided
attempt schedules tomorrow; a correct attempt steps up the ladder.
Future reviews stay hidden until due (only their count is shown), so
the schedule does not leak what is coming.

## Content rules

- Problems carry their source and licence expectations per item in the
  problem file; bundled samples are original. Official exam questions
  and textbook material are not reprinted. Problems a learner adds
  stay in their local data file (default path gitignored; custom
  paths are the learner's responsibility); the UI reminds them to
  add only material they made or are allowed to use.
- No personal learning data in this repository, ever.
- Facts such as exam dates are registered manually only, with a source
  URL required; never guessed or auto-filled.
