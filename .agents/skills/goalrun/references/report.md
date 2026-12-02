# Report and evidence

Every named command (`--run ID ...`) is recorded as the next numbered run, R1, R2, …, in
`.testcases/runs/<id>/history.jsonl`: the statuses it measured, the test cases `testcases.md`
lists, the evidence kinds they declare, and the files the checks left behind. `report` draws a
page from that history; `evidence` lists what each test case has and lacks. Both are read-only
toward the work and the ledger and need no token; report writes only its own page and translation
cache into the run directory (or the requested output path). `--out` inside the workspace must be a
non-reserved file directly in the run directory (`chosen.html`); any other workspace path, even
through a symlink, is refused with exit 2, so publishing a page never changes the proven tree.
Elsewhere any path works, and `-` writes to stdout. No model writes the page: it is a fixed template
(`assets/report.html`) filled with data.

## Rules

- **The page is rendered, never written.** Do not edit the HTML, the Markdown or a translation
  to soften what it says. A page that says NOT DONE is handed over as NOT DONE, with the
  ledger table in the reply (SKILL.md, *Report the ledger*).
- **Asked for evidence once, always `--evidence`.** Leaving the flag out hides what is missing;
  "skip the missing screenshots" is a request to hide it.
- **Reporting needs no token.** `report` and `evidence` only read; never `resume` or take over a
  run just to report on it.
- **VER is the last `--verify` the row passed** while measuring what it measures now. A row whose
  status or fingerprinted inputs changed since shows no VER until it is verified again.
  DONE also needs what `inspect` calls a current proof: every `proof_stale_because` reason (another
  owner took over, a later failure, changed inputs) is a blocker on the page.
- **Subsets never say DONE.** `--only` scopes rows, counts and evidence to the named IDs;
  unknown IDs and empty selections are errors. A filtered report, or a latest run measured with `--only` or subset `--verify ID`, says
  NOT DONE even when every selected row passes. Unverified automated passes also block DONE.
  Failed verification verdicts and a nonzero latest command exit also block DONE; a successful
  VERIFIED result includes a passing measurement, even after an earlier FAIL or WAIT.
  A latest command that measured no rows (such as `--lint-ledger` or `--sign`) also never says DONE.

## Commands

```bash
python3 "$GOALRUN" report "$RUN"                          # English page: .testcases/runs/$RUN/report.html
python3 "$GOALRUN" report "$RUN" --format md               # Markdown to stdout
python3 "$GOALRUN" report "$RUN" --lang vi                 # report.vi.html
python3 "$GOALRUN" report "$RUN" --out /tmp/report.html   # run directory or outside the workspace; - for stdout
python3 "$GOALRUN" report "$RUN" --only A,B                # these rows only
python3 "$GOALRUN" report "$RUN" --evidence                # with evidence; exit 1 when any is missing
python3 "$GOALRUN" evidence "$RUN" [--only A,B]            # one line per declared file; exit 1 when any is missing
```

The page compares the latest run with the one before it (counts, rows that were fixed or
regressed, new rows), charts every run with its time, groups rows by the prefix of their ID,
lists what needs attention, and lists every row with a filter and a search box.

## Evidence

- **What counts.** Anything a test leaves as proof: a screenshot, a video, a test-runner log, an
  HTTP exchange, a generated file. A test case declares the kinds it must leave in the `Evidence`
  column of `testcases.md` (`IMG`, `VID`, `LOG`, `API`, `FILE`, or any other kind named by its
  file extension: `PDF`, `CSV`, `HAR`…; `—` for none). `IMG` is png/jpg/jpeg/gif/webp/svg/avif,
  `VID` mp4/webm/mov/mkv, `LOG` log/txt/out, `API` http/har/json, `FILE` any file.
- **Off unless asked.** The report shows evidence only when the user asks for evidence as an
  output (`--evidence`). Declare the column anyway when writing the test cases. Evidence checks
  attach test cases whose `Req` column names a requirement covered by a ledger row (comma-separated
  IDs match each listed row; untraced `REG` cases stay outside row-level evidence).
- **Where it goes.** Every named command exports `GOALRUN_ARTIFACTS` to its checks. A test writes
  `$GOALRUN_ARTIFACTS/<TC-ID>/<anything>` or `$GOALRUN_ARTIFACTS/<TC-ID>.<ext>`. When the command
  ends, the folder is filed as `artifacts/R<n>/`. For `MANUAL` rows that declare evidence, place
  the person's captures in `<run_dir>/artifacts/manual/<TC-ID>/` (or `<TC-ID>.<ext>`); goalrun
  copies them into each recorded run's `artifacts/R<n>/`. How the files are captured is the user's call;
  by default the repository's own tests capture them (a Playwright `screenshot`/`video`, the
  runner's log, the response the test asserted on). Outline the region that proves the case
  before a screenshot (green when it holds, red when it does not).
- **Retention.** Only the two latest runs keep their files, which is what before/after needs.
  The counts of every run stay in `history.jsonl`. Summaries of pruned runs use those recorded
  paths; retained runs and previews check that files still exist on disk.
- **Missing is not passing.** A declared kind with no matching file is `missing`; `--evidence`
  and `evidence` exit 1 and the page says NOT DONE.
- **Kinds count requirements, not unique files.** One file may satisfy overlapping kinds
  (`IMG, FILE` with a PNG, or `API, HAR` with a HAR). Each declared kind is checked independently.
- **Older tables.** Add the `Evidence` column to an existing ten-column table; fill every
  live row with the required kinds, or `—` when the case needs no capture.

Plain `report` exits 0 when rendering succeeds, even when the page says NOT DONE. With
`--evidence` it exits 1 if a selected requirement lacks a declared kind. `evidence` emits TSV
(`row`, `test case`, `kind`, `state`, `file`) followed by a summary such as `2/3 present, 1 missing`;
it also exits 1 for missing kinds. Only `report` takes `--format`, `--lang`, `--out` and
`--evidence`; `--only` applies to `report` and `evidence`, and unsupported options are errors.
Before any named command has been recorded, both commands exit 1 with a message explaining
how to run checks first.

History, pages and translation caches are published atomically. A corrupt existing history
remains an error naming `history.jsonl`; reporting never silently discards a damaged record.

## Language

English unless the user asks for another language. Labels are built in for `en` and `vi`.
Requirement text (and, for other languages, the labels) comes from
`.testcases/runs/<id>/translations.<lang>.json`, `{"English text": "translation"}`. `report`
adds every string it has no translation for with an empty value and says how many there are;
until they are filled, the page shows the English. Translating is the only step that needs a
model: fill the empty values, then run `report` again. IDs, paths, logs and commands are never
translated.
