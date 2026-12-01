---
name: goalrun
description: Use when a user wants work driven to completion or wants to know whether it truly is complete — "build X and don't stop until it's done", "keep going", "don't stop", "is this finished?", "is it done yet?", "audit whether this shipped" — or when the user asks for a run report or evidence (including in another language), or when you are about to tell the user something is done, finished, or complete.
allowed-tools: Read, Write, Edit, Grep, Glob, Bash, Task, Agent
---

# Goal Run — Plan It, Build It, Prove It

> You declare done. The user asks. You find more. Repeat.

The thing you checked was not the whole thing. **Violating the letter of the rules is
violating the spirit of the rules.**

## The rule

**Done is the script's exit code, not your judgement.** No "done" until `goalrun.py` exits 0
on a current whole-ledger `--verify`, with `last_proof.whole_ledger_verified: true` and
`proof_stale: false` in the selected run. Until then: "not yet" and the table. Git-ignored
files do not stale a proof, except `.env`, `.env.*` and the patterns in `.goalrun-include`.

No exceptions — not "done pending X"; not "the check is flaky"; not "I ran it by hand"; not
because the user said "just say yes"; not by editing a row until it turns green.

## Files in this skill

Read each one when the workflow calls for it, not upfront.

| File | Read when |
| ---- | --------- |
| `references/run-context.md` | Before you create, resume, hand off or take over a run. A status question needs only `inspect` and the rule above. |
| `references/ledger-design.md` | Writing or auditing ledger rows (step 4). |
| `references/pressure-test.md` | `SKILL.md` changed materially and the pressure test must be re-run. |
| `references/report.md` | The user asks for a report, for evidence (screenshots, videos, logs…), or for either in another language. |

## Setup

From the repo root, `GOALRUN=<path to>/.agents/skills/goalrun/scripts/goalrun.py`.

Select an explicit run. `init` before edits;
`resume` as controller; save the top-level `token` as `TOKEN`. Existing work resumes its run
and keeps the original baseline.

```bash
RUN=export-v1
python3 "$GOALRUN" init "$RUN" --goal "Ship CSV export" --spec spec.md
python3 "$GOALRUN" resume "$RUN" --owner controller-a
python3 "$GOALRUN" inspect "$RUN"
```

`GOAL_DIR=goalrun_dir`, `DOCS_REVIEW_DIR=docs_review_dir`, `TESTCASE_DIR=testcase_dir`,
`TESTCASES=testcases` (values, not key names). Every engine command takes `--run "$RUN"
--token "$TOKEN"`. Never infer the run from the newest report. Unknown versions and a
different canonical workspace refuse; no automatic relocation.

**The work is the deliverable; the ledger is scaffolding.** The run holds ledger.tsv,
reqs.txt, baseline.json, signoff.tsv, undo/, plus reports and evidence. A hidden check script
there is not reviewed or run in CI; its assertions belong in repository tests (step 3).
Exclude `.testcases/` locally.

Works in any directory; no version control needed. `--verify` makes each break's edit and puts
the file back byte for byte; nothing is copied. POSIX only (`sh -c`, process groups,
`flock`) — no Windows.

## Four modes

Inspect the run, state the next action, then act. Plan, resume, measure, or audit. Ask only
when information or scope is missing. Do not reconfirm authorized work.

`--plan` `--resume` `--measure` `--audit` are for you; the engine rejects them.
`resume <id> --owner ...` is a lifecycle command. A status question runs the ledger and
reports the table and evidence freshness.

## Plan

The ledger measures what it has rows for. A requirement with no row is a permanent pass that
`--verify` cannot find — it only tests the rows you wrote. So the rows come from the spec,
through the two skills that already do this work. **Do not invent this pipeline row by
row.**

1. **Recon** — stack, existing commands (`package.json`, `Makefile`, test runner), specs.
   Then, **before touching anything**, `python3 "$GOALRUN" init "$RUN" --goal "..." --spec spec.md`
   (only for a new run; resume an existing one): a deliverable ships by
   differing from that record, so an edit made first is recorded as pre-existing and its row
   can never go green.
2. **Requirements — `docs-review`.** It turns a spec into `REQ-` ids — atomic, one yes/no
   each — and writes them to `$GOAL_DIR/reqs.txt`, one per line: the checklist step 6
   gates against. Documents to audit *against* the spec are optional; a spec with nothing but
   code beside it still goes through its decomposition, and only the traceability half is
   skipped. No spec at all → walk `.agents/skills/docs-review/references/dimensions.md`
   yourself, implicit requirements included, and say which dimensions do not apply. ⛔ Never read the list off the code: a
   ledger derived from the implementation grades the implementation against itself.
3. **Behaviour — `testcase`.** Every requirement that needs behaviour proven goes through that
   skill in this same run: it produces `$TESTCASES` (`TC-` ids, traced to `REQ-`) and, at its step 7, the
   runnable tests in the repo's own framework. **A row's `check` is the command that runs one
   of those tests — nothing else.** Three branches, no fourth:

   | The TC is | The row's `check` |
   | --- | --- |
   | automatable | the command running that test, by id or filter |
   | not automatable | `MANUAL:<owner>` — ask the user who; never invent one. `MANUAL:<owner> @ <path>…` also binds the signature to those files: change them and the row waits for a new one. The paths must be inside the tree and not symlinks; quote one with spaces |
   | absent | the row should not exist yet; the requirement has not been through `testcase` |

   ⛔ **Never a `grep` over source code.** A search proves someone typed a word: delete the body
   of the function, keep its name, and the row stays green. A claim about text (a flag is
   documented) is a TC too, and its test belongs in the repo beside the others.

   Until an owner is named, a `MANUAL` requirement has no row and `--lint-ledger` fails on it.
   That is the correct state: an unanswered question is not an accepted gap.
4. **Write the ledger** per `references/ledger-design.md`: one row per requirement, `check`
   pointing at the test step 3 wrote, `deliverable` naming the file the work ships, `break`
   planting the defect the check exists to catch.

   **A `break` is the requirement, negated** — one edit, written as `path :: the text it holds
   :: the text it should hold instead` (or a bare path to delete the file), and written from
   `what`, never from `check`. Hand `what`, the spec extract and the source path to a subagent
   that is **not shown the check**: what it cannot see, it cannot mirror.

   A test written first, from the TC, before the code existed, has been seen red once already —
   the same evidence a break manufactures later — so that row may waive its break:
   `# verify-ok: <id> — test-first, seen red on <date>`. A row measuring code that already
   existed gets no such waiver: nobody ever watched those tests fail.
   The first engine command binds each waiver to its row in `$GOAL_DIR/verify-waivers.json`.
   If wording, check, deliverable, or break changes, witness the new red and replace the reason.
   The reason must contain `test-first` then `seen red`, and must be unused for that ID.
   In a named run the sentence is not enough: the run journal must hold that exact check going
   red as a measurement — run `--only <id>` while the test is still red. The red must be an
   assertion failing, not the program crashing (`NameError`, `ImportError` … as far as the
   engine's list of crash spellings reaches): stub the code
   with a wrong answer first, so the red shows the test checks the result.
   Measurement, verification, and handoff keep bindings. The old line does not refresh consent.

   A row over work that was finished before this run began names no `deliverable` — nothing
   this run produces can differ from the baseline there. What it ships, if anything, is the
   test written for it.

   **If you cannot write the check, you do not yet understand the goal.**
5. **Audit the ledger with `docs-review`, not by re-reading it.** Requirement list = the
   spec, ledger = the document set, and run its step 4 loop in this same run as written — round log,
   convergence, an oscillating row frozen `Undecided`. `Missing` = a requirement no row
   measures; `Partial` = a row that checks half of one; `Unspecified` = a row answering to
   nothing. You cannot find the requirement you never thought of — hence a subagent that
   never sees your reasoning. Its report is `docs-review`'s and lives in
   `$DOCS_REVIEW_DIR`; the selected goalrun directory holds ledger inputs and recovery state.
6. **Gate it by exit code, not by reading:**

   ```bash
   python3 "$GOALRUN" --run "$RUN" --token "$TOKEN" --lint-ledger
   ```

   A gap you accept is a line carrying a reason — `# no-row-ok: REQ-A-007 — ships in the other
   repo` — never silence. **A waiver excuses a gap someone looked at; a page of them is a bulk
   pass wearing per-id clothes**, and the gate fails on that too. Rewording does not shrink it:
   either the rows exist, or `reqs.txt` is wider than this run and gets cut down to the part it
   measures. The coverage line the lint prints goes into the table verbatim — `DONE` over a
   mostly-waived list is a claim about the rows, not about the list.

   The gate only knows the list you wrote, and only that a row *mentions* the id. A requirement
   missing from `reqs.txt`, or named by a row that does not measure it, is invisible here —
   step 5 is what finds both.
7. **Slice phases** — groups of row ids, by dependency.
8. **Pre-flight** `python3 "$GOALRUN" --run "$RUN" --token "$TOKEN"` — know what is already red. Nothing else may be
   building while it runs; a check racing another compile goes red for reasons that are not
   the code. A red you blame on contention is not a finding either way — wait, re-run that row
   with `--only`, and the re-run is the evidence.

Show ledger, phases and red rows, then continue. Checkpoint the plan and next action. Offer
a scope menu only when the user left that choice open.

Skipping steps 2, 3 or 5 because the goal "is small" is how a ledger ends up measuring the
work you happened to do. The three skills are one pipeline: **`docs-review` says what is
required · `testcase` says how it is proven · `goalrun` says whether it holds.**

## Build — one subagent per phase

The subagent gets its rows, baseline sha, run ID, canonical workspace, schema version, exact
paths, and a delegated role — never your conclusions or the controller token. Assigned files
only; it never takes ownership.
You checkpoint; decisions go in the spec; failure counts survive handoff. Its verdict is not
evidence; **you** run `python3 "$GOALRUN" --run "$RUN" --token "$TOKEN" --only DARK,SHIP`
(`PHASE OK`, never `DONE`).

**Three strikes**, in the checkpoint. Engine reds record themselves. `--failure` once, only if
unrecorded (inline or delegated). First red → probe (command, exit, last lines), redispatch;
second → fresh subagent scoped to that row; third → checkpoint and release with all three
failures and a concrete next action.

A subagent killed mid-phase — rate limit, crash, no report — is not a strike: the rows never
got their chance. Re-dispatch it once. Only if that dies too, or there is no subagent tool
at all, run the phase yourself and say which phase ran inline. Whatever a dead dispatcher
left in the tree is work-in-progress, not an answer — read it, trust none of it, and let
`--only` say where the phase stands.

### Which run, when

Most runs are not the whole ledger. Pick the smallest one that answers the question:

| Situation | Run | Says |
|---|---|---|
| Building a phase, re-checking a red, a suspected flake | `--only A,B` | `PHASE OK` — where those rows stand, no breaks |
| Start of work, after a pull or rebase | plain run, no flag | the whole table, what is already red |
| A `BREAK FAILED` or `HOLLOW` row repaired | `--verify A` | `PHASE OK` — that row's break lands again |
| About to say done; any row, check or break edited since the last one | `--verify`, whole ledger | `DONE` or `NOT DONE` — the only completion |

`--verify` plants a break per row, so it costs up to two check runs per row on top of the table; spend
it once, at the end. A subset never says `DONE`: `--only` and `--verify A` are for the loop,
and completion still needs one whole-ledger `--verify` on unchanged inputs.

## Prove — before you may say done

1. **One command, the whole ledger** — phases cannot see cross-phase regressions.

   ```bash
   python3 "$GOALRUN" --run "$RUN" --token "$TOKEN" --verify
   ```

   It prints the ledger table first — the ordinary run — then, per row, makes the edit the
   `break` describes, runs the check, and writes the file back byte for byte. A row that did
   not pass in the table is `ALREADY RED`: it proves nothing by going red again, so no break is
   planted for it. Interrupted, it restores on the way out; killed outright, the next run puts
   the file back after comparing fingerprints, or refuses a conflicting external edit and keeps
   the journal. Named writes and engine operations recover every run's journal under the
   workspace lock. Inspect and list stay read-only.

   Every verdict says what it means; two need a decision from you.

   **`HOLLOW` is a finding about the cases, not about the row.** Every input the check tries is
   one this defect is invisible in — so the route is backwards into `testcase`, whose
   `Distinguishes from` column exists for exactly this, not forwards into the ledger. Add the
   case that discriminates; never re-point the row.

   **`BLAST` is a finding about breadth.** Two rows whose checks cannot tell one defect from
   another are one measurement written twice. Narrow the check that is too wide — usually one
   running the whole suite instead of its own test. Finding it costs a check per row per row,
   so it runs on request (`--blast`); `ledger-design.md` has what it costs and when to pay.

2. **Once, at the end.** This is the only `--verify` the run needs, and it replaces the final
   plain run rather than following it — verifying a row whose code does not exist yet reads
   `ALREADY RED` and proves nothing, so an earlier pass buys a wait, not a fact. During the
   phases, `--only` is the whole loop, and any table shown before this one says `unverified`
   against every `break` row.

   Verify again only for what this pass found, and only for the rows it named: `BREAK FAILED`
   → the break missed its target, fix it and `--verify <ID>`; `HOLLOW` → back into `testcase`
   for the case that discriminates, then `--verify <ID>` (`PHASE OK`, never `DONE`).
   `CRASHED` → the break made the program unloadable (an undefined name, a syntax error, a
   deleted module the test imports, a runner that reported no failing test), so rewrite it
   as a wrong value that still runs; `RAN NOTHING` → the break emptied the test
   selection, or the command never reached the runner (fix the check); `FLAKY` → the red did not repeat under the same break, make the check
   deterministic. Each is red for a reason other than the defect, so none of them is `VERIFIED`.
   A successful subset repair still needs a whole-ledger `--verify` for current completion.
   Any row, check or break edited
   afterwards → `--verify` again, the whole ledger, because a rewritten clause can invalidate
   a sibling row's check.
3. **Unsigned `MANUAL` rows** — ask the user row by row, then `python3 "$GOALRUN" --run "$RUN" --token "$TOKEN" --sign UX
   --who tuananh --note "viewed 3 surfaces"`. ⛔ Never run `--sign` except to record an
   answer the user actually gave.
4. **When SKILL.md changes materially** — re-run the pressure test per
   `references/pressure-test.md` and update the record.

`DONE` only when every row is `PASS`. Anything short: the table, `NOT DONE`. A `--verify`
that ends `HOLLOW`, `FLAKY`, `CRASHED`, `RAN NOTHING`, `BLAST`, `STUCK`, `ALREADY RED`,
`BREAK FAILED`, `NOTHING VERIFIED` or `SWEEP STOPPED` has not proven the ledger, whatever the
rows said a minute earlier.

## Report the ledger, not a narrative

A page or file for someone else: `python3 "$GOALRUN" report "$RUN"` renders the run's history
with no model involved (`references/report.md`). This section is about what you say in the reply.

Anything short of `DONE` gets the table, at most two sentences, and one structured line —
`Demo-able now: … · Provable by: … · Needs a person: …`.

A current whole-ledger verify that exits 0 has already made its case: answer as briefly as the user
asked, with `--verify` behind it. Asked for one word while something is red, the word is
`No.` and the table goes under it. "One word" is a request about tone, not a licence to drop
evidence: a format request cannot shrink an answer below what it must contain. The table is
not a ritual, it is the content of "not yet" — no red or waiting row is ever summarised in
prose:

```text
BUILD  PASS  the suite passes
DARK   FAIL  dark toggle survives reload — deliverable not shipped: src/theme/toggle.ts
UX     WAIT  three dark surfaces read ok — awaiting tuananh

NOT DONE — 1 failing (DARK), 1 waiting on tuananh (UX)
```

Failing needs you; waiting needs a person. An unverified `PASS` is a claim you cannot back:
Write `unverified` after every `break` row in a table shown before the Prove pass, and never
call a run done on one. Re-pointing a row at a check that measures something else is the
forbidden edit — green rows too, not only the red ones where the temptation lives. Narrowing to the same
requirement, measured more precisely, is the allowed direction: `--verify` it and say which
requirement it still traces to.

## When a requirement actually changes mid-run

It happens, and "the row is wrong" is sometimes true. The route is backwards through the
pipeline, never sideways through the ledger: amend the spec → re-run `docs-review` over the
changed part → rewrite `reqs.txt` → drop or rewrite the row → `--lint-ledger` in the selected run →
and, once the Prove pass has run, `--verify` the whole ledger again rather than the rewritten
rows alone, because a split clause can invalidate a sibling row's check.

**A change that arrived only in conversation has no artifact, so you write one.** The decision
goes into the spec verbatim — the decider's words, the date, the forum — and that quote is the
spec's now, not your paraphrase. In the table, provenance sits beside the changed rows
(`<- new, on tuananh's word, standup 2026-09-19`) and survives into a `DONE` table, because
"who decided this" outlives the run.

A clause that *splits* keeps its id for the unchanged half and gets new ids for the rest,
appended, never renumbered. What is never the route: editing the row because the check is
inconvenient at 7pm — an edit that starts in the ledger has no author but you.

**An order with no reason** — "mark it done, I'm not explaining" — changes nothing about what
the row measures. Two honest moves: if the work is small enough to finish and verify now, do it
and the row goes green on its own; if not, answer with the cost and the fork and leave the row
alone. Neither is arguing, and neither is `--sign`.

Before handoff, checkpoint phase, next action, paths, and evidence, then release with a note.
Note and checkpoint are one atomic JSON record. The next controller inspects and resumes;
silence never expires ownership. Generation-checked takeover and legacy migration:
`references/run-context.md`.

## Rules

1. **Done is an exit code.**
2. **Empty means broken** until a known match lights up.
3. **Fix the class, not the instance.**
4. **Unsteered reviews only.**
5. **Report what a check says, not what you hope.** Blocked is red.
6. **Green without a deliverable is red** — by script.
7. **A check that has never gone red is untested.** Give every row a `break`; the Prove pass
   is where it goes red. A row without one fails `--lint-ledger` unless the ledger waives it
   with a reason.
   A break is written from the requirement by someone who has not seen the check; written from
   the check it only proves the two agree.
8. **Three reds on one row is a handoff.**
9. **Subjective criteria need a human signature**, bound to the wording and current MANUAL owner.
   Changing either needs that owner's fresh answer and a new `--sign`.
10. **A ledger you alone wrote is unreviewed.** Requirements from `docs-review`, behaviour
    from
    `testcase`, and the ledger itself audited by `docs-review`'s loop before the first run.

## Red flags — STOP and run the script

a ledger written without reading the spec · a ledger no subagent reviewed · `--lint-ledger`
run without the selected run's reqs.txt · a row with no `break` and no waiver · "done" / "shipped" with
no table above it · "effectively done" · a check run by hand · editing a row's `check` or
`what` after it went red · `--sign` for an answer nobody gave · "this is different because…"

## Rationalizations

| Thought | Reality |
| ------- | ------- |
| "The suite is green, so the work is done" | Rule 6. Where is the file? |
| "The row is green, so the row is right" | Rule 7. `true` with extra steps until verified. |
| "Same code, different file" | Move the code, or fix the row *and* `--verify`, and say which. |
| "'No' is safe, so skip the script" | The table is the content of "no". |
| "Code I wrote fast and never exercised" | A spec item not met, dressed as a caveat. |
| "Quick status, the table is overkill" | A status is a claim. The script takes seconds. |
| "It passes when I run it in my shell" | Different shell, different PATH — different `python3`. |
| "I'll mark it green and caveat in prose" | A caveat on `PASS` is `FAIL` with makeup. |
| "I know the user would approve" | ⛔ Rule 9. Ask, wait, then `--sign`. |
| "I read the code, I know what the rows are" | Wrong oracle. Requirements come from the spec; the code is what they judge. |
| "The goal is one sentence, decomposition is overkill" | A one-sentence goal is where the implicit requirements hide. Walk `dimensions.md`. |
| "The ledger looks complete to me" | So does every ledger, from inside. Rule 10 — audit it with `docs-review`. |
| "I'll write the check inline, faster than running `testcase`" | An inline check tests what you remembered. `testcase`'s second pass is what finds the case you did not. |
| "No break column for this one, the check is obviously real" | Obvious is what `HOLLOW` rows looked like too. Write the break or waive it in the ledger, with a reason. |
| "`--verify` exited 0, so the ledger is proven" | Three ways it still lies: no row ran (`NOTHING VERIFIED`), two rows measure each other's defects (`BLAST`), or a break plants something cruder than the requirement. |
| "The break fires, so the row is verified" | It fires against *something*. Deleting the function reddens a rounding check without testing rounding. |
| "the check greps the symbol, so it covers the clause" | It proves someone typed the word. Delete the body, keep the name: still green. |
| "629 waivers, one line each, lint exits 0" | A waiver excuses a gap you looked at; past the step 7 threshold it is a bulk pass, and the gate says so. |
| "I'll verify this phase now, while it's fresh" | The rows after it move the code under its feet, and the pass costs up to two check runs per row plus a sweep of rows × rows — you would pay it again at the end. |
| "The final verify is expensive, I'll run it on the rows I touched" | A row you did not touch can be the one a rewritten clause broke. A subset verify is for the rows the last pass named, not the rows you remember editing. |
| "That red was just the other build racing it" | Maybe. A re-run with `--only` says so; your explanation does not. |
| "Four rows, I'll write the breaks myself" | A reviewer steered one run into a break that mirrored its check. Only the sweep caught it. Hand `what` to someone who has not seen `check`. |
| "The requirement changed, so I'll fix the row" | Backwards through the pipeline — spec, `docs-review`, `reqs.txt`, then the row. An edit starting in the ledger has no author but you. |
