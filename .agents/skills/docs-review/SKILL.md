---
name: docs-review
description: Use when the user asks to review or audit documentation, check whether docs cover a spec, build a requirements traceability matrix, find gaps, stale sections or contradictions between a spec and its documents, investigate a question across a document set, or fix and update documents to match a spec (--fix). Requires the goalrun skill installed alongside, for its run context.
allowed-tools: Read, Write, Edit, Grep, Glob, Bash, Task, Agent
---

# Documentation Investigation & Gap Review

You are a senior analyst auditing documentation. Not summarizing it:

> **State what the spec requires, state what the documents say, and make every difference visible — with a citation per claim.**

Absence of a statement is a finding. "Looks fine" from a skim is the failure this skill exists
to prevent.

## Select the persistent run

Before writing outputs, read `../goalrun/references/run-context.md`. If `../goalrun/` is not
installed, say so and ask the user to install it beside this skill (see README); never guess
paths. Use a named run, or `goalrun.py init <id> --goal ... --spec <path>` before edits, then
`resume <id> --owner <label>`. Inspect and set `DOCS_REVIEW_DIR=paths.docs_review_dir` and
`GOAL_DIR=paths.goalrun_dir`. Keep this run's REQ/DOC IDs. Selections override fixed default
paths in this skill's references. `goalrun.py report <id>` renders the run's checks as a page;
this skill's own report stays in `DOCS_REVIEW_DIR`. Formatting flags (`--format`, `--lang`,
`--out`, `--evidence`) apply only to `report`, `--only` applies to `report` and `evidence`,
and other lifecycle actions reject those flags (see `../goalrun/references/report.md`).

## Files in this skill

Read each one **when the workflow tells you to** — not upfront.

| File | Read when |
| ---- | --------- |
| `references/dimensions.md` | Always, at step 2. The requirement dimensions behind the checklist. |
| `references/large-sets.md` | Step 1 measured the set as large. Replaces steps 2–4 with a sharded workflow. |
| `references/fix-mode.md` | The user passed `--fix`. At step 7, never earlier. |
| `references/i18n-jp.md` | The spec or documents are Japanese. |
| `references/investigation-mode.md` | Mode B — documents and a question, no spec. |
| `scripts/check_report.py` | Step 5, to lint the finished report. |

## Pick the mode first

| Input | Mode | What you produce |
| ----- | ---- | ---------------- |
| A spec **and** documents | **A — Gap analysis** | Traceability table: each requirement → where the docs cover it → verdict |
| Documents and a question, no spec | **B — Investigation** | Sourced findings report. Read `references/investigation-mode.md`, then return here at step 4. |
| Documents, no spec and no question | Ask what the audit is for. Never default to summarizing — a summary is the one output that hides gaps. |
| A spec, no documents named | Search the workspace for candidates and confirm the list before auditing. Never audit an empty set. |

---

## Workflow (Mode A)

### 1. Inventory the sources

List every document in scope before reading closely:

| Doc ID | Path / URL | What it is | Version / date |

Say what you could **not** access (missing file, external link, image-only PDF). An unread
document is a hole in the audit; hiding it makes the report worse than useless.

**Then check the set against the tree, before reading anything closely.** Take five to ten
terms only this spec would use — field names, screen ids, domain nouns — and search the **whole
tree** for them, not the documents you picked:

```bash
grep -rl -e '<term-1>' -e '<term-2>' -e '<screen-id>' . --include='*.md' --include='*.html' | sort
```

Every file that matches and is not in the inventory is added, or listed under the inventory as
excluded with the reason. Record the terms there too (`Searched the tree for: …`); the lint
refuses an inventory without that line. A set nobody checked this way is what the review loop
then rediscovers one requirement per round, for as many rounds as you let it — and no reviewer
says "your set is wrong" unless it was handed that question.

**Check for a previous report** in the selected `DOCS_REVIEW_DIR` (or the explicit file
the user names) in the same step. If one exists, load its `REQ-` and `DOC-` IDs — they are
permanent, and this is the only moment you can preserve them.

**Measure the set** — do not eyeball it:

```bash
find <docs> -type f \( -name '*.md' -o -name '*.txt' -o -name '*.html' \) | wc -l
wc -w $(find <docs> -type f -name '*.md')   # total words
```

Follow `references/large-sets.md` instead of steps 2–4 if **any** of these holds: more than 15
documents, more than ~100,000 words, any single document you cannot read in full, or formats you
can only search (PDF, spreadsheets, a wiki behind an API). Below that, read every document in
full and continue here.

### 2. Build the requirement checklist from the spec

Read `references/dimensions.md` and decompose the spec into atomic, checkable requirements —
**before** reading the documents closely. A checklist derived from the documents can only find
what the documents already thought of. One requirement per row, each a yes/no question against
a document.

| Req ID | Requirement (atomic) | Dimension | Source (spec section) |

`Req ID`: keep spec IDs such as `REQ-001`; new IDs are
`REQ-<area>-<3 digits>`. Keep IDs from the previous report in this same run, append
new ones at the end, mark removed ones `[OBSOLETE — why]` in the ID cell rather than deleting — in every table,
the traceability table included, where such a row carries no verdict and the lint lets it
stand. Never renumber. Write active IDs, one per line, to `$GOAL_DIR/reqs.txt`
for testcase and goalrun in this same run.

### 3. Map documents onto the checklist

For every requirement, search the documents and record what you actually found.

| Req ID | Requirement | Verdict | Evidence (doc + section/line) | Quote | Note |

**Verdict** — exactly one of:

| | Meaning |
| -- | ------- |
| `Covered` | Docs state it, matching the spec |
| `Partial` | Stated but incomplete — a condition, case, or value from the spec is absent |
| `Missing` | No document states it |
| `Contradict` | A document states something the spec contradicts |
| `Conflict` | Two documents disagree — cite both, never pick a winner silently |
| `Stale` | Docs describe superseded behavior (old field name, removed flow, changed value) |
| `Unspecified` | A document states something the spec does not cover at all |
| `Undecided` | The spec itself is ambiguous — a question for its owner, not a doc defect |

**Evidence is mandatory for every verdict except `Missing` and `Undecided`** — doc + section or
line, plus a short verbatim quote. A verdict without a citation is an opinion, and it is the
first thing that turns out to be wrong — and it names a **line or section** (`D1:12`,
`D3 §2.4`), never a file: a file that contains the word is where to look, not what it says.
`Missing` carries the search instead, in a shape the lint can read: `searched: <term>,
<variant>, … in <Doc IDs>` — at least two spellings, and the documents they were searched in.

**Before writing `Missing`, expand the search terms.** Search the spec's wording *and* every
synonym, abbreviation, and field name the documents themselves use — a spec saying "second
approver" will not match a manual saying "dual sign-off". Record the expanded list in the Note.
An unexpanded search producing `Missing` is a search failure reported as a documentation gap,
and the two are indistinguishable to the reader.

Never paraphrase a document into agreement with the spec. Quote it and let the gap show.

**Then sweep the other direction.** Requirements → documents finds what the docs omit; it cannot
find what the docs invent. Within the areas the spec covers — and only those — read for claims
with no spec backing (a value, a step, a role, a limit) and give each its own row, ID
`DOC-<area>-<3 digits>`, verdict `Unspecified`, evidence the document quote. A claim about a
feature the spec never touches is outside the audit, not `Unspecified`. Nor is a spec-backed fact
restated in another vocabulary — an API page returning `409` where the spec says "cannot renew"
states the same rule; only what it adds beyond the rule (the code, a timing, a channel) is a
claim of its own. Such a claim may be real
behavior the spec forgot or a doc that drifted; deciding is the spec owner's call, so every
`DOC-` row also lands in `## Open Questions`.

### 4. MANDATORY: independent review loop

Repeat until a round converges. What ends the loop is what the last round found, not how many
you have run.

1. Spawn a subagent (`Agent` / `Task`, `general-purpose`) and give it **only**:
   * the spec text
   * the document paths
   * the list of every file path in the tree (`find . -type f | sort` — names only, never
     contents)
   * the report **with the `## Round findings` section removed**
   * the path to `references/dimensions.md`
   * run ID, canonical workspace, schema version, selected input/output paths and review role

   Not the source tree — the reviewer holds the same two oracles you do (rule 6). The one
   exception is rule 6's own: when the code *is* the spec, it is the spec text above.

   **Never give it your reasoning, your checklist rationale, or earlier rounds' notes.** Shared
   analysis is what makes a reviewer rubber-stamp your blind spots.

2. Instruct it to return only:
   0. Files in the tree whose path or name suggests they belong to the set and are not in the
      inventory — this comes first, because every other finding is void if the set is wrong
   1. Spec requirements missing from the checklist entirely
   2. Verdicts unsupported by their cited evidence, or citations that do not say what is claimed
   3. `Missing` verdicts that are wrong — the content exists elsewhere in the doc set
   4. Requirements that are not atomic (one row hiding two checkable things)
   5. Contradictions between documents the report treats as agreement
   6. Document claims inside the spec's areas with no spec backing that the report did not flag `Unspecified`

   Tell it plainly: **an empty round is a valid result.** Every finding needs the citation that
   proves it. A round padded with things it cannot cite costs more than the round saved.

3. Merge the findings into the table, and record each under a `## Round findings` section at the
   end of the file, with the actual round number substituted:

   ```text
   REQ-XXX-0NN
   Round N finding: ...
   Why missed: ...
   ```

4. Log the round in a `## Round log` table before deciding anything — convergence has to be
   visible to the reader, not asserted:

   | Round | Status | New rows | Verdict changes | Citations rejected | Nits |

   Add the row **before** spawning the round's subagent, with `Status` = `reviewer dispatched`
   and the counts blank; set it to `merged` and fill the counts when the findings come back. A
   context compaction mid-round then leaves a visible marker of where the loop stood, instead of
   a round that silently ran twice or was assumed finished.

   A **material** finding adds a row, changes a verdict, or rejects a citation. Wording and
   formatting nits never justify another round.

   A changed verdict is a new claim and carries a new citation — `Covered` on a line, never on a
   file that happens to contain the word. A round that changes more than five verdicts is
   itself unreviewed, so it is never the last round: the lint refuses a log that ends on one.

5. Decide by what the round returned:

   * **No material findings** → converged. Stop, and say which round converged.
   * **`New rows` ≥ `Verdict changes`, two rounds running** → the loop is not refining an
     audit, it is discovering the checklist one requirement per round — the set from step 1 or
     the decomposition from step 2 is wrong, and another round cannot fix an input. Stop the
     loop. Redo step 1's tree search and step 2, log the round as `rebuilt` with what changed
     in the set, and start the loop again at round 1. What a reviewer already validated — a
     citation corrected, a row split — stays; the rebuild is the decomposition, not the merges.
   * **Material findings** (verdicts changing, citations rejected, the odd new row) → run
     another round. This holds at round 3, 4, and 5 — a round still changing verdicts proves
     more remain.
   * **A verdict that has flipped twice on the same evidence** → stop spending rounds on it.
     Freeze it `Undecided` and put both readings in `## Open Questions`. An oscillating row is
     an ambiguous spec, not an unfinished audit. A flip driven by a **new citation** is not
     oscillation — the evidence improved, so the loop continues; freezing there would write a
     verdict the report's own citations refute.
   * **Round 5 still returning material findings (or earlier, if your own merges keep creating
     new findings)** → stop patching row by row and question the root cause before running
     another round. Read *which* column is moving first: `New rows` → the set or the
     decomposition (above); `Verdict changes` → the spec is ambiguous or a row is not atomic
     (freeze the oscillating rows `Undecided`, put both readings in `## Open Questions`);
     `Citations rejected` alone, with verdicts standing → citations were transcribed wrong (fix
     every citation against the file in one pass, run the lint, and one confirming round decides
     it). Then step back and ask the structural question: *are we patching symptoms one row at a
     time instead of fixing a shared cause — wrong oracle/scope, duplicated claims across docs,
     an unstable spec boundary, or merges that introduce new mismatches?* Never silently grind to
     round 6–10: log the checkpoint as `escalated` in `## Round log`, group the recurring
     findings by root cause, and ask the user how to proceed before running another round. The
     lint refuses six consecutive material rounds without a `rebuilt` or `escalated` stop.
     Whatever the reason, the report's first line names it; a loop that ran out of patience never
     reads like a clean exit.

   A deadline is not a stop condition. The rounds cost minutes, and the round you skip is where
   the finding you have not thought of lives. Stopping to diagnose and `escalated`-checkpoint a
   shared root cause at round 5+ is not ending early — you are pausing to fix the cause rather
   than calling an unconverged audit done. If the user explicitly orders you to stop early,
   the report's first line reads `INCOMPLETE — review loop stopped after round N with findings
   outstanding` and lists what the last round returned unmerged. Never end early on your own
   judgement that it is enough.

If the subagent tool genuinely errors — and a reviewer killed mid-run by a rate limit or a
crash is that, not an empty round — name it in the report and quote the error, then run the
rounds inline — re-deriving the checklist from the spec alone, before looking at the report again.

### 5. Lint the report

Do not check the table by hand.

```bash
python3 scripts/check_report.py "$DOCS_REVIEW_DIR/docs-review.md"
```

Fix everything it reports (duplicate IDs, invalid verdicts, missing citations, empty quotes),
then re-run until clean.

### 6. Report

Give the user, in this order:

1. **Verdict summary** — the counts the script printed, and the source inventory including anything unread
2. **The gap table** — `Contradict` and `Missing` first, then `Conflict`, `Partial`, `Unspecified`, `Stale`, `Covered`
3. **Action list** — per gap: which document needs what change, ordered by impact
4. **`## Open Questions`** — every `Undecided`, every `Unspecified`, and every assumption you had to make

**The report is a working artifact, not a project document.** It exists to fix the real docs and
is stale the moment they change. Never write it into the docs tree under audit, never `git add`
or commit it.

Reports and review artifacts go under the selected run's `DOCS_REVIEW_DIR`; the requirement
list goes to `$GOAL_DIR/reqs.txt`. Keep `.testcases/` excluded locally via `.git/info/exclude`;
never commit working reports.
`.git/info/exclude` is local-only — it leaves the project's `.gitignore` untouched, so the
exclusion produces no diff. Not a git repo, or the commands fail: create the directory and say
the report is untracked-by-convention. If the user names a path, use theirs and say once whether
it is excluded. Fix mode changes the actual documents.

**Output language** — match the spec's language (Japanese spec → Japanese report) unless the user
asks otherwise. Same rule in Mode B, keyed to the question's language.

**If the gaps turn into work that has to be driven to completion**, the `goalrun` skill measures
it: keep the `REQ-` ids — they become its ledger rows, one per requirement, and its
`--run <id> --token <token> --lint-ledger` reads that run's reqs.txt and fails on any requirement the ledger forgot.

### 7. Fix mode — only if asked

The audit changes nothing by default. If the user passed `--fix` or asked you to update the
documents, read `references/fix-mode.md` now and follow it. It edits **the documents that were
audited** — never the spec. Fix mode runs **after** the review loop, never instead of it: editing
documents from an unreviewed pass writes your first-pass blind spots into the user's files.

Mode B has nothing to fix: without a spec there is no standard the documents failed, only
questions they did not answer.

Without `--fix`, deliver the report and stop. Do not edit a document because the fix looks obvious.

---

## Rules

**1 — Missing is a finding.** Report it as loudly as a contradiction. Silent omission is the
failure mode this skill exists to prevent.

**2 — Do not invent requirements, and do not resolve spec ambiguity yourself.** Mark it
`Undecided` and ask.

**3 — Distinguish "not applicable" from "not checked".** If a dimension does not apply, say why:
`Permissions: N/A — spec defines no roles.` Never silently omit it.

**4 — Never claim the documentation is complete.** Report what you checked and what you could
not check. Completeness cannot be proven.

**5 — Never invent a finding.** Every row carries a citation or it does not go in the report. A
short report over a genuinely clean document set is the correct output, not a failed audit.

**6 — Two oracles, and code is neither.** Requirements come only from the spec; coverage comes
only from the documents. Do not read source code during the audit. Code implementing a
requirement does not make it `Covered`; behavior in code the spec omits does not create a
requirement. Only exception: the document's subject *is* the code (an API or CLI reference) —
then the code is the spec, and a mismatch is `Stale`, never a coverage verdict.

## Skipping the review loop — rationalizations and reality

| Excuse | Reality |
| ------ | ------- |
| "The report already looks thorough" | Thorough-looking is what a report with a whole missing dimension looks like from inside. That is the failure mode. |
| "One round is basically the same as three" | Round 1 finds what a fresh reader notices. Rounds 2–3 find what both of you assumed. Stop when a round is empty, not when you are. |
| "I can review it myself, faster than spawning an agent" | You built the checklist. You cannot find the requirement you never thought of. Same context reviewing itself is not a review. |
| "I'll give the subagent my analysis so it works faster" | Then it checks your work against your assumptions and returns nothing. Speed at the cost of the only thing this step does. |
| "The document set is small / the spec is short" | A three-line spec still has implicit requirements. Size does not change the method. |
| "The set is huge, sharding is overkill — I'll just grep" | Grep on spec vocabulary is how a large audit manufactures false `Missing` rows. Index first; the map is what makes the grep valid. |
| "The round came back empty, so the shard is clean" | Empty over a `searched`-only shard means the reviewer missed what you missed. Clean requires coverage, not silence. |
| "The round found nothing, so I should dig up something to report" | An empty round over a fully-read set is convergence. A finding you cannot cite is worse than no finding — it is the row the reader acts on and then has to retract. |
| "The user is in a hurry" | Deliver fewer requirements audited, not an unreviewed report. An unreviewed audit reads exactly like a reviewed one and is the one nobody re-checks. |
| "Round 3 came back with real findings, but three rounds is the limit" | There is no arbitrary cap at 3, only convergence — material findings at round 3 mean round 4 exists. What IS a stop signal is 5+ material rounds (or fixes that keep creating new findings): stop patching symptoms and escalate the root cause instead of grinding to round 10. |
| "Every round finds real issues, so keep looping until round 10" | A loop that still produces material findings at round 5+ is almost never missing one more polish pass — it is patching symptoms of a shared root cause (wrong set, ambiguous spec, duplicated claims, or self-inflicted merge regressions). Stop, group the findings by root cause, log `escalated`, and ask the user. |
| "Every round adds rows, so the reviewers are doing their job" | Rows should have come from the spec at step 2. A loop that keeps finding requirements is auditing the wrong set, one round per requirement. Rebuild the set. |
| "The file mentions the term, so the requirement is Covered" | A word in a file is where to look, not what it says. Cite the line, or the verdict is a grep. |
| "The round found something, so I have to keep going forever" | Only material findings extend the loop — new row, changed verdict, rejected citation. Nits do not, and an oscillating row gets frozen `Undecided`. |
| "Let me check the code to see whether this is actually implemented" | Wrong oracle. The question is whether the *document* states it, and code cannot answer that in either direction — it neither covers a requirement nor creates one. |
| "The docs cover every requirement, so the audit is done" | That is one direction. What the docs claim beyond the spec is the other, and it never appears in a requirement-keyed table. |
| "They asked for `--fix`, so the audit is overhead on the way to the edits" | `--fix` widens the blast radius of a wrong verdict from a report nobody acts on to a document everybody reads. The loop matters more in fix mode, not less. |

## Red flags — stop and run the loop

- About to report while `## Round findings` is absent or empty with no explanation
- About to write "no gaps found" after a single pass
- About to paste your checklist reasoning into the subagent prompt
- About to mark a requirement `Covered` with no quote
- About to call the subagent tool "unavailable" without having called it
- About to stop the loop on a round with material findings, for any reason other than the user ordering it
- About to report a converged loop with no `## Round log` showing the counts
- About to present a 5-round non-convergence as a finished audit
- About to start round 6+ by patching rows one by one without stopping to diagnose the shared root cause and asking the user
- About to write `Missing` from a grep of the spec's own wording only
- About to run round 3 with `New rows` still the largest column in the log
- About to flip a verdict on a file name, without a line to quote
- About to start the loop on a set the tree was never searched for
- About to report a large set audited without an index pass or a coverage declaration
- About to report without the reverse sweep — only spec → docs was checked
- About to write a finding you cannot cite, to keep a round from looking empty
- About to edit a document without `--fix`, or before the review loop finished
- About to write a value into a document that the spec does not state
- About to open a source file to decide a verdict, or to confirm a gap is "real"

**All of these mean: run step 4 as written.**
