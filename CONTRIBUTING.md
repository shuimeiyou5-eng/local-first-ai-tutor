# Contributing

Thanks for your interest. This is an early-stage project; small,
well-tested changes are the most helpful kind.

## Ground rules

- **Privacy first.** Never commit personal learning data, records,
  credentials, or third-party copyrighted material (textbook or exam
  content). Sample problems must be original.
- **Honesty.** Do not claim features, users, or results that do not
  exist. If something is unimplemented or unverified, say so.
- **Undecided, not incorrect.** Grading changes must preserve the rule
  that an answer the checker cannot decide is `undecided`, never
  silently incorrect.
- **No runtime dependencies.** The package uses only the Python standard
  library (3.10+). Please keep it that way unless there is a strong
  reason discussed in an issue first.

## Development setup

```bash
git clone https://github.com/shuimeiyou5-eng/local-first-ai-tutor.git
cd local-first-ai-tutor
python3 -m unittest discover -s tests -v
python3 scripts/check_public.py
python3 -m tutor_agent demo
```

On Windows, use `py` instead of `python3`.

## Before you publish anything

- Run the full test suite and `scripts/check_public.py` (secret and
  personal-data scan). Both must pass.
- Use a GitHub noreply email address for commits so your real address
  is not published in the history. The format is
  `ID+username@users.noreply.github.com`; you can find yours under
  GitHub Settings → Emails → "Keep my email addresses private", then:

```bash
git config user.email "ID+username@users.noreply.github.com"
```

- Check `git status` and the diff for anything personal (records under
  `data/` are gitignored, but double-check anyway).

## Pull requests

- One topic per pull request, with tests for behavior changes.
- Update `CHANGELOG.md` under "Unreleased".
- If you change grading, privacy, or storage behavior, update
  `PRIVACY.md` / `docs/architecture.md` in the same pull request.
