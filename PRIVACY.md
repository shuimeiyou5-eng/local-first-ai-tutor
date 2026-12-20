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
- Problems you add yourself live in a separate JSON file on your
  machine (`data/user_problems.json` by default, next to the learning
  records; a custom `--user-problems` path may be given). They
  contain the prompt, expected answer, unit and hints you typed in,
  so treat the file as personal data. Expected answers from it are
  used for local grading and are not included in API responses to
  the browser (including error messages). Deleting a problem removes
  it from this file and discards its pending review-schedule
  entries; learning-record summaries and unit progress are kept as
  history. Re-adding the same problem later creates a new problem
  and does not restore the discarded review schedule.
- Only the default `data/` directory in a repository checkout is
  gitignored. A custom `--data` / `--user-problems` path elsewhere
  may be tracked by git or synced by other tools; never commit these
  files.

## What leaves your machine

Nothing, by default. There is no account, no telemetry, and no cloud
sync in the current version.

Two explicit, learner-triggered exceptions:

1. **Copy-paste AI requests.** The generated request contains the
   problem prompt text, and does not include your answer unless you
   explicitly opt in. If you paste a request into an external AI
   service, whatever it contains — prompt included — is sent to that
   service.
2. **Local Ollama.** Only when you press the button, and only to the
   configured loopback endpoint (`127.0.0.1` by default). The problem
   prompt is sent to that endpoint. Proxies are disabled and
   redirects are refused, so this app does not forward the request
   elsewhere; what the endpoint itself does beyond this app is
   outside this app's control.

## Sync design (not implemented yet)

If summary sync is added later, it will be off by default, opt-in, and
show a preview of exactly what would be sent before sending. The sync
payload is the summary format above and never includes answers.

## Export

`python -m tutor_agent export` (or the UI export button) produces a
JSON backup of your summaries, unit progress, and review schedule. It
does not contain submitted answers, but it is still personal data:
store it somewhere private and do not publish it. The export itself
carries this warning. It also does not contain your added problems.
The CLI export only ever creates a new `--out` file: it refuses
to overwrite any existing file, and there is no `--force` in this
version, so choose a new file name for every export (an old export
is refused too, with a message in English and Japanese). It also
always refuses the records file, the configured user-problems file
(`--user-problems`, aliases and symlinks included), either file's
default location, their recovery markers or lock files, any file
named `user_problems.json`, `learning_records.json` or
`*.recovery-pending.json` wherever it lives (so forgetting
`--user-problems` cannot destroy a custom problems file), and a
file whose contents look like a store file. Export fails instead
of producing an empty export when the records file cannot be
loaded or recovery is pending.

## Backing up and restoring (both files, together)

The records export does not include added problems, and the two
files belong together: records and review schedules reference added
problems by id. Back up and restore them as a pair. The files are:

- records: `data/learning_records.json` (or your `--data` file)
- added problems: `data/user_problems.json` (or your
  `--user-problems` file)

### Back up

1. Stop the server (Ctrl+C) before copying either file, so neither
   file changes mid-copy.
2. Copy **both** files, from the same moment, into one dated folder
   in a private location, keeping their file names. The problems
   file contains expected answers, so treat the copies as personal
   data. This dated pair is your restore source.

### Restore (with a rollback target)

1. Stop the server.
2. **Pre-restore backup (the rollback target):** copy the
   *current* pair — both files as they are now — into a new dated
   folder in the same private location, e.g.
   `pre-restore-2026-12-20/learning_records.json` and
   `pre-restore-2026-12-20/user_problems.json`. Do not skip this:
   it is the only way back if the restore is wrong. If a current
   file is missing because it was moved aside as a corrupt backup,
   copy that `*.corrupt-*.bak` and its `*.recovery-pending.json`
   marker into the pre-restore folder instead, and note that. **If a data path was empty
   (absent) before the restore, write that down too** — "absent"
   is itself the pre-restore state you may need to return to,
   and there is no file to copy back for it (see step 5).
3. Copy the restore-source pair over the two data paths (records
   source to the records path, problems source to the problems
   path). Replace both, or neither: restoring only one file can
   leave records pointing at problems that no longer exist (those
   entries are hidden, not deleted) or roll back one store's newer
   data.
4. Restart the server and verify before studying: your added
   problems are listed, weak units/due reviews look right (an
   unreadable store shows a recovery/load-error state, not "no
   reviews due"), and an export to a **new** file name succeeds
   with the expected number of summaries.
5. **Rollback, if anything looks wrong:**
   1. Stop the server.
   2. For each store whose pre-restore file exists in the step-2
      folder, copy it back over its data path (including the
      marker/backup files if you saved those instead).
   3. **For each store whose data path was absent before the
      restore** (for example a corrupt file had been moved aside
      and nothing had been placed yet): the trial/restored file
      now sitting at that data path must come off it, or the app
      will keep reading it. Move it aside — rename it, for
      example to `user_problems.json.trial-rejected-2026-12-20`,
      in the same private folder; do not delete it until the
      rollback is verified, in case it turns out to hold the
      only copy of something. Then put back the pre-restore
      marker (`*.recovery-pending.json`) and corrupt backup
      (`*.corrupt-*.bak`) from the step-2 folder if you saved
      them, so the data path is absent again with recovery still
      pending — exactly the pre-restore state.
   4. Restart and check the banners match the pre-restore state
      (recovery pending where it was pending, with the same
      backup name), then resolve any recovery banner explicitly.
      Do not study on top of bad data and do not delete the
      pre-restore folder or the moved-aside trial file until the
      rolled-back state has been used successfully.

### Corrupt-file recovery (one store at a time)

Files are validated on load. For a corrupt file (unparseable or
wrong shape, including timezone-naive timestamps), a
`*.recovery-pending.json` marker is written first and only then is
the file moved aside to the uniquely named `*.corrupt-*.bak`
backup the marker names. If the marker cannot be written, the
original corrupt file stays exactly where it was, so the next
start detects it again — it never turns into a fresh empty store.
Writing/export for that store stay paused — even after restarting
— until you explicitly choose in the UI banner (or
`python -m tutor_agent recover --store records|user-problems
--action start-fresh|use-restored-file`): use a restored/fixed
file you placed at the data path (validated before unblocking),
or start fresh. The corrupt backup is kept either way; it is
never silently treated as empty data. If the recovery marker
cannot be removed when you choose, recovery stays pending and is
reported as not completed — fix the folder permissions and choose
again. If you choose start-fresh while a file (for example a
restored candidate you placed there) sits at the data path, that
file is first backed up to a unique `*.pre-start-fresh-*.bak` and
its name is shown — it is never silently destroyed, and
start-fresh is refused if that backup cannot be made. If
start-fresh is interrupted after that candidate backup was made
(the empty-data write fails, or the marker cannot be removed),
the error message in the UI and CLI names the
`*.pre-start-fresh-*.bak` candidate backup so you can find the
file that was at the data path; recovery stays pending and
choosing start-fresh again is safe (the empty file then at the
path is itself backed up the same way).

After a corrupt file is moved aside, the original data path is
empty: that is expected, and the marker keeps the store paused.
To restore that one store, stop the server, copy your fixed/backup
file to the (empty) original path, restart, then choose "Use
restored/fixed file" — the file is validated before anything
unblocks, and an invalid file changes nothing. If only one of the
two stores is recovery-pending, resolve that store first and leave
the other file alone: do not copy an old pair over both files to
fix one side, because that would roll back the healthy store's
newer data. Restore the pair together only when both are being
restored from the same-moment backup (steps above), and resolve
each pending store explicitly afterwards if a banner still shows.

A permission/IO error is treated differently from corruption,
including when it cannot even be determined whether the data file
or its recovery marker exists: the original is left untouched,
nothing is treated as fresh/empty or as "no recovery pending",
and writing/adding/deleting/export pause until permissions are
fixed — do not delete the file. Export refusal messages
distinguish recovery-pending from permission/IO errors.

## Repository hygiene

Contributors must never commit personal records, credentials, or
third-party copyrighted material. `scripts/check_public.py` scans for
likely secrets and email addresses and is run in CI.
