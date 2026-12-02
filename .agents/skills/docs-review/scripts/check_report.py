#!/usr/bin/env python3
"""Lint a docs-review report: verdict validity, duplicate IDs, missing citations."""
import argparse
import os
import re
import sys
from collections import Counter

VERDICTS_A = {"Covered", "Partial", "Missing", "Contradict", "Conflict", "Stale",
              "Unspecified", "Undecided"}
VERDICTS_B = {"Stated", "Inferred", "Conflicting", "Absent"}
NO_EVIDENCE_NEEDED = {"Missing", "Undecided", "Absent"}
ID_RE = re.compile(r"[A-Za-z0-9][\w.-]*")


VERDICT_HEADERS = {"verdict", "answer", "confidence"}
# A verdict column alone is not enough: a findings table like `| Component | Answer | Notes |`
# carries answers too, and linting its rows would flag `parser` as a requirement with no
# valid verdict. Verdict rows live in tables whose first column names the requirement/Q ID.
ID_HEADERS = {"id", "req id", "requirement id", "q id", "question id"}
# A plain `Requirement`/`Req` heading may head prose findings too; it keys a verdict table
# only beside an explicit Verdict column.
PLAIN_ID_HEADERS = {"requirement", "req"}


def _cells(line):
    r"""Split a table row on the pipes that are separators. A quote copied from a table in the
    audited document carries `\|` for its own pipes; splitting on those fragments the quote
    across cells, and the citation check then compares a fragment to the file."""
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _keyed(header):
    return (header[0] in ID_HEADERS and bool(set(header) & VERDICT_HEADERS)
            or header[0] in PLAIN_ID_HEADERS and "verdict" in header)


def rows(path, unkeyed=None):
    """Yield (line number, cells, header) for data rows of tables that have a verdict column.

    The report also contains the requirement checklist, the round log and findings tables
    whose rows carry IDs or component names but no verdict. Linting those reports every
    checklist row as a duplicate with a missing verdict, so tables are selected by their
    header: a verdict column under a recognized requirement/Q-ID heading.
    """
    header = None
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.strip()
        if not line.startswith("|"):
            header = None
            continue
        if set(line) <= set("|- :"):
            continue
        cells = _cells(line)
        if header is None:
            header = [c.lower() for c in cells]
            if unkeyed is not None and "verdict" in header and not _keyed(header):
                unkeyed.append(n)
            continue
        if header and _keyed(header):
            yield n, cells, header


def selfcheck():
    """Every problem the linter can report, plus the clean case, checked against a report
    written in the exact format SKILL.md prescribes."""
    import shutil
    import tempfile

    report = """## Source inventory

| Doc ID | Path | What it is |
| ------ | ---- | ---------- |
| D1 | a.md | a document |

Searched the tree for: first, second, third — nothing outside the set.

## Requirement checklist

| Req ID | Requirement | Dimension | Source |
| ------ | ----------- | --------- | ------ |
| REQ-A-001 | first | Behavior | spec |
| REQ-A-002 | second | Behavior | spec |
| REQ-A-003 | third | Behavior | spec |

## Traceability

| Req ID | Requirement | Verdict | Evidence | Quote |
| ------ | ----------- | ------- | -------- | ----- |
| REQ-A-001 | first | Covered | D1:1 | "x" |
| REQ-A-002 | second | Missing | searched: x, y in D1 | |
| REQ-A-003 | third | Undecided | | |
| DOC-A-001 | doc says fourth | Unspecified | D1:6 | "y" |

## Round findings

| Component | Answer | Notes |
| --------- | ------ | ----- |
| parser | Yes | findings may answer in their own words |

| Question | Answer | Notes |
| -------- | ------ | ----- |
| What does the parser do? | It tokenizes | a prose question is not an ID |

| Requirement | Answer | Notes |
| ----------- | ------ | ----- |
| The export must be fast | Unclear | prose under a plain heading, no verdict column |

## Round log

| Round | Status | New rows | Verdict changes | Citations rejected | Nits |
| ----- | ------ | -------- | --------------- | ------------------ | ---- |
| 1 | merged | 0 | 0 | 0 | 0 |
"""

    work = tempfile.mkdtemp()
    open(os.path.join(work, "a.md"), "w").write("x\n\n\n\n\ny\n")   # "x" at line 1, "y" at line 6
    here = os.getcwd()
    os.chdir(work)

    def run(text, verdicts=VERDICTS_A):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, dir=work) as f:
            f.write(text)
        try:
            return lint(f.name, verdicts)
        finally:
            os.unlink(f.name)

    def fires(text, needle, case):
        problems, _ = run(text)
        assert any(needle in p for p in problems), f"{case}: expected {needle!r}, got {problems}"

    problems, counts = run(report)
    assert problems == [], f"clean report should lint clean, got {problems}"
    assert counts == Counter({"Covered": 1, "Missing": 1, "Undecided": 1,
                              "Unspecified": 1}), counts

    # Imported spec IDs must survive session handoff without forced renumbering.
    problems, counts = run(report.replace('REQ-A-', 'REQ-'))
    assert problems == [], problems
    assert sum(counts.values()) == 4, 'short imported REQ IDs silently disappeared'

    for imported in ('R1', 'AUTH-7', 'REQ-1', 'REQ-1234'):
        imported_report = report.replace('REQ-A-001', imported)
        problems, counts = run(imported_report)
        assert problems == [], problems
        assert sum(counts.values()) == 4, f'{imported} silently disappeared'
        fires(imported_report.replace(f'| {imported} | first | Covered | D1:1 | "x" |',
                                      f'| {imported} | first | Covered | | |'),
              'with no evidence or quote', f'{imported} without evidence')
        fires(imported_report.replace('| REQ-A-003 | third | Undecided | | |',
                                      f'| {imported} | third | Undecided | | |'),
              f'duplicate ID {imported}', f'{imported} duplicate')
    fires(report.replace('REQ-A-001', 'bad/id'), 'invalid requirement ID', 'malformed ID')

    fires(report.replace('REQ-A-003', 'Undecided').replace('| Undecided | third | Undecided |',
                                                          '| Undecided | third | TYPO |'),
          'has no valid verdict', 'ID equals a verdict')
    fires(report.replace('| REQ-A-003 | third | Undecided |',
                         '| REQ-A-003 | Undecided | TYPO |'),
          'has no valid verdict', 'requirement text equals a verdict')

    # A Verdict column under a heading the linter cannot key on is reported, not skipped.
    fires(report.replace("| Req ID | Requirement | Verdict | Evidence | Quote |",
                         "| Verdict | Req ID | Requirement | Evidence | Quote |"),
          "not an ID heading", "verdict column first")

    # A verdict table keyed by a plain `Requirement` or `Req` heading is still a verdict table;
    # the same headings over prose answers (in the clean report above) are not.
    for heading in ("Requirement", "Req"):
        fires(report.replace("| Req ID | Requirement | Verdict | Evidence | Quote |",
                             f"| {heading} | Requirement | Verdict | Evidence | Quote |")
                    .replace("| Covered |", "| Coverd |", 1),
              "has no valid verdict", f"{heading} heading")

    # The checklist and the round log carry IDs and numbers but no verdict column, and the
    # findings table answers in its own words under a Component heading. Counting those
    # rows is the bug this header selection exists to prevent.
    assert sum(counts.values()) == 4, "non-verdict tables were linted"

    # Mode B answers sit under a Q-ID heading: the ID requirement must not drop them.
    mode_b = """## Source inventory

| Doc ID | Path | What it is |
| ------ | ---- | ---------- |
| D1 | a.md | a document |

Searched the tree for: first, second, third — nothing outside the set.

## Sub-question answers

| Q ID | Sub-question | Answer | Confidence | Evidence (doc + section) | Quote |
| ---- | ------------ | ------ | ---------- | ------------------------ | ----- |
| Q-1 | first | Stated | Stated | D1:1 | "x" |
| Q-2 | second | Absent | Absent | searched: x, y in D1 | |

## Round findings

## Round log

| Round | Status | New rows | Verdict changes | Citations rejected | Nits |
| ----- | ------ | -------- | --------------- | ------------------ | ---- |
| 1 | merged | 0 | 0 | 0 | 0 |
"""
    problems, counts = run(mode_b, verdicts=VERDICTS_B)
    assert problems == [], problems
    assert counts == Counter({"Stated": 1, "Absent": 1}), counts
    fires(mode_b.replace("| Q-1 | first | Stated | Stated | D1:1 | \"x\" |",
                         "| Q-1 | first | Stated | Typo | D1:1 | \"x\" |"),
          'has no valid verdict', 'mode B row without a valid confidence')

    fires(report.replace("| REQ-A-001 | first | Covered | D1:1 | \"x\" |",
                         "| REQ-A-001 | first | Coverd | D1:1 | \"x\" |"),
          "has no valid verdict", "typo in verdict")
    fires(report.replace("| REQ-A-001 | first | Covered | D1:1 | \"x\" |",
                         "| REQ-A-001 | first | Covered | | |"),
          "with no evidence or quote", "Covered without a citation")
    fires(report.replace("| REQ-A-002 | second | Missing | searched: x, y in D1 | |",
                         "| REQ-A-002 | second | Missing | | |"),
          "without a checkable search", "Missing without search terms")
    fires(report.replace("| REQ-A-002 | second | Missing | searched: x, y in D1 | |",
                         "| REQ-A-002 | second | Missing | searched: x in D1 | |"),
          "without a checkable search", "Missing with one spelling")
    fires(report.replace("| REQ-A-002 | second | Missing | searched: x, y in D1 | |",
                         "| REQ-A-002 | second | Missing | searched: x, y | |"),
          "without a checkable search", "Missing without the documents searched")
    fires(report.replace("| REQ-A-001 | first | Covered | D1:1 | \"x\" |",
                         "| REQ-A-001 | first | Covered | D1 | \"x\" |"),
          "citing no line or section", "Covered on a file name")
    fires(report.replace("Searched the tree for: first, second, third — nothing outside the set.\n", ""),
          "never checked against the tree", "inventory not checked against the tree")
    fires(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                         "| 1 | merged | 4 | 1 | 0 | 0 |\n| 2 | merged | 3 | 2 | 0 | 0 |"),
          "discovering the checklist", "new rows two rounds running")
    # a rebuilt round resets the streak: the set was fixed, the loop starts over
    problems, _ = run(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                                     "| 1 | merged | 4 | 1 | 0 | 0 |\n| 2 | rebuilt | | | | |\n"
                                     "| 1 | merged | 3 | 2 | 0 | 0 |\n| 2 | merged | 0 | 0 | 0 | 0 |"))
    assert problems == [], problems
    # five material rounds without a rebuilt/escalated stop fails both at end of log and on round 6
    five_material = "\n".join(f"| {i} | merged | 0 | 1 | 0 | 0 |" for i in range(1, 6))
    fires(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |", five_material),
          "shared root cause", "five material rounds ending without escalation")
    fires(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |", five_material + "\n| 6 | merged | 0 | 0 | 0 | 0 |"),
          "shared root cause", "round 6 after five material rounds without escalation")
    # ending on escalated requires an ESCALATED/INCOMPLETE first line, and never masks a mass flip
    paused_escalated = report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                                      five_material + "\n| 5 | escalated | | | | |")
    fires(paused_escalated,
          "ESCALATED", "paused escalated report without first-line banner")
    problems, _ = run("ESCALATED — stopped after round 5: shared root cause.\n\n" + paused_escalated)
    assert problems == [], problems
    mass_flip_escalated = (
        "ESCALATED — stopped after round 5: shared root cause.\n\n"
        + report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                         "\n".join(f"| {i} | merged | 0 | 1 | 0 | 0 |" for i in range(1, 5))
                         + "\n| 5 | merged | 0 | 10 | 0 | 0 |\n| 5 | escalated | | | | |")
    )
    fires(mass_flip_escalated,
          "a flip is a new claim", "escalated row must not mask a >5 verdict flip")
    # resumed after escalated and converged: no banner needed, and escalated does not reset new-row streak
    escalated_log = (
        five_material
        + "\n| 5 | escalated | | | | |\n| 6 | merged | 0 | 1 | 0 | 0 |\n| 7 | merged | 0 | 0 | 0 | 0 |"
    )
    problems, _ = run(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |", escalated_log))
    assert problems == [], problems
    fires(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                         "| 1 | merged | 4 | 1 | 0 | 0 |\n| 1 | escalated | | | | |\n| 2 | merged | 3 | 2 | 0 | 0 |"),
          "discovering the checklist", "escalated must not reset new-row streak")
    # separate shard Round log sections are tracked independently, and a capped shard's round 2
    # (>5 verdict changes) is not rejected when followed by the cross-shard round log
    sharded_logs = (
        "| 1 | merged | 0 | 1 | 0 | 0 |\n| 2 | merged | 0 | 6 | 0 | 0 |\n\n"
        "## Round log\n\n| Round | Status | New rows | Verdict changes | Citations rejected | Nits |\n"
        "| ----- | ------ | -------- | --------------- | ------------------ | ---- |\n"
        "| 1 | merged | 0 | 1 | 0 | 0 |\n| 2 | merged | 0 | 1 | 0 | 0 |\n\n"
        "## Round log\n\n| Round | Status | New rows | Verdict changes | Citations rejected | Nits |\n"
        "| ----- | ------ | -------- | --------------- | ------------------ | ---- |\n"
        "| 1 | merged | 0 | 1 | 0 | 0 |\n| 2 | merged | 0 | 0 | 0 | 0 |"
    )
    problems, _ = run(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |", sharded_logs))
    assert problems == [], problems
    # a standalone unconverged shard log capped at 2 rounds is exempt; a regular report is not
    unconverged_shard = (
        report.replace("## Round log", "## Coverage\n\n| Doc ID | Read | What was read |\n"
                       "| ------ | ---- | ------------- |\n| D1 | full | all |\n\n## Round log — Shard A")
              .replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                       "| 1 | merged | 0 | 2 | 0 | 0 |\n| 2 | unconverged | 0 | 6 | 0 | 0 |")
    )
    problems, _ = run(unconverged_shard)
    assert problems == [], problems
    fires(report.replace("| 1 | merged | 0 | 0 | 0 | 0 |",
                         "| 1 | merged | 0 | 15 | 0 | 0 |"),
          "a flip is a new claim", "mass flip as the last round")
    # the quote is checked against the cited line: a rule number written as a line number
    fires(report.replace('| REQ-A-001 | first | Covered | D1:1 | "x" |',
                         '| REQ-A-001 | first | Covered | D1:6 | "x" |'),
          "the quote is not within two lines", "quote not at the cited line")
    fires(report.replace('| REQ-A-001 | first | Covered | D1:1 | "x" |',
                         '| REQ-A-001 | first | Covered | D1:40 | "x" |'),
          "has 6 lines", "cited line past the end of the file")
    # a quote copied from a table carries `\|`; it is one cell and is checked as one quote
    open(os.path.join(work, "t.md"), "w").write("| a | b |\n| - | - |\n| hold expiring | 2 days |\n")
    problems, _ = run(report.replace("| D1 | a.md | a document |", "| D1 | a.md | a document |\n| D2 | t.md | a table |")
                      .replace('| REQ-A-001 | first | Covered | D1:1 | "x" |',
                               '| REQ-A-001 | first | Covered | D2:3 | "hold expiring \\| 2 days" |'))
    assert problems == [], problems
    # a retired row keeps its id and carries no verdict; the lint lets it stand
    problems, _ = run(report.replace("| REQ-A-003 | third | Undecided | | |",
                                     "| REQ-A-003 [OBSOLETE — split into 004/005] | third | | | |"))
    assert problems == [], problems
    fires(report.replace("| REQ-A-003 | third | Undecided | | |",
                         "| REQ-A-001 | third | Undecided | | |"),
          "duplicate ID REQ-A-001", "duplicate ID")
    fires(report.replace('| DOC-A-001 | doc says fourth | Unspecified | D1:6 | "y" |',
                         "| DOC-A-001 | doc says fourth | Unspecified | | |"),
          "with no evidence or quote", "Unspecified without a citation")
    fires(report.replace("## Round findings", "## Nothing"), "no '## Round findings'", "no round findings")
    fires(report.replace("## Round log", "## Nothing"), "no '## Round log'", "no round log")
    fires(report.replace("## Source inventory", "## Nothing"), "no source inventory", "no inventory")
    fires("# empty\n", "no verdict rows found", "no table at all")
    fires(report + "\nThis audit was sharded across subagents.\n",
          "sharded audit with no coverage declaration", "shard without coverage")

    # Undecided needs neither citation nor search terms; Missing needs search terms only.
    problems, _ = run(report.replace("| REQ-A-003 | third | Undecided | | |",
                                     "| REQ-A-003 | third | Undecided | | |"))
    assert problems == [], problems

    mode_b = report.replace("| Req ID | Requirement | Verdict | Evidence | Quote |",
                            "| Q ID | Sub-question | Answer | Evidence | Quote |")
    mode_b = mode_b.replace("| REQ-A-001 | first | Covered | D1:1 | \"x\" |",
                            "| Q-1 | first | Stated | D1:1 | \"x\" |")
    mode_b = mode_b.replace("| REQ-A-002 | second | Missing | searched: x, y in D1 | |",
                            "| Q-2 | second | Absent | searched: x, y in D1 | |")
    mode_b = mode_b.replace("| REQ-A-003 | third | Undecided | | |",
                            "| Q-3 | third | Inferred | D1:6 | \"y\" |")
    mode_b = mode_b.replace('| DOC-A-001 | doc says fourth | Unspecified | D1:6 | "y" |\n', "")
    problems, counts = run(mode_b, VERDICTS_B)
    assert problems == [], f"clean mode B report should lint clean, got {problems}"
    assert sum(counts.values()) == 3, counts

    confidence_report = mode_b.replace('| Q ID | Sub-question | Answer | Evidence | Quote |',
                                       '| Q ID | Sub-question | Answer | Confidence | Evidence | Quote |')
    confidence_report = confidence_report.replace('| first | Stated |', '| first | The doc states x | Stated |')
    confidence_report = confidence_report.replace('| second | Absent |', '| second | No answer | Absent |')
    confidence_report = confidence_report.replace('| third | Inferred |', '| third | Derived answer | Inferred |')
    problems, counts = run(confidence_report, VERDICTS_B)
    assert problems == [] and sum(counts.values()) == 3, problems
    problems, _ = run(confidence_report.replace('| The doc states x | Stated |', '| Stated | TYPO |'), VERDICTS_B)
    assert any('has no valid verdict' in problem for problem in problems), problems

    os.chdir(here)
    shutil.rmtree(work, ignore_errors=True)
    print("selfcheck ok")


# `D1:12`, `D3 §2.4`, `DOC-A-001#L40` — a place inside a document, not the document
LOCATED = re.compile(r"\b[A-Za-z]+-?[A-Za-z0-9]*-?\d+\s*[:§#]\s*\S")
# `searched: <term>, <variant> in D1, D3` — the spellings tried, then where
SEARCHED = re.compile(r"searched:\s*(.+?)\s+in\s+(\S.*)$", re.I)


def lint_round_log(path, text):
    """Read each round log the way step 4 says to: the columns are the stop rule.

    `New rows` staying at or above `Verdict changes` for two rounds means the loop is finding
    the checklist, not refining an audit — only a `rebuilt` round resets that detector. Five
    consecutive material rounds without a `rebuilt` or `escalated` stop (whether the log ends
    there or continues to round 6+) means the loop is patching symptoms instead of diagnosing a
    shared root cause. Each `## Round log` section is checked independently so shard logs do not
    combine. A last round (on the report's final/cross-shard log) that changed more than five
    verdicts is itself unreviewed."""
    problems, logs, header, current, in_log = [], [], None, None, False
    for line in text.splitlines():
        if line.startswith("#"):
            in_log = "round log" in line.lower()
            header = None
            if in_log:
                current = []
                logs.append((line, current))
            else:
                current = None
            continue
        if not in_log or not line.strip().startswith("|") or set(line.strip()) <= set("|- :"):
            continue
        cells = _cells(line)
        if header is None:
            header = [c.lower() for c in cells]
            continue
        row = dict(zip(header, cells))
        if row.get("round", "").strip():
            current.append(row)

    def num(row, key):
        try:
            return int(row.get(key, "") or 0)
        except ValueError:
            return 0

    def is_shard_heading(h):
        hl = h.lower()
        return "shard" in hl and "cross-shard" not in hl and "cross shard" not in hl

    for _, rounds in logs:
        streak = 0
        material_streak = 0
        for row in rounds:
            status = row.get("status", "").lower()
            if "rebuilt" in status:
                streak = 0
                material_streak = 0
                continue
            if "escalated" in status:
                material_streak = 0
                continue
            if material_streak >= 5:
                problems.append(f"{path}: round {row['round']} ran after 5 material rounds without "
                                f"a `rebuilt` or `escalated` stop — stop patching row by row, "
                                f"diagnose the shared root cause, and ask the user")
                material_streak = 0
            new, changed, rejected = num(row, "new rows"), num(row, "verdict changes"), num(row, "citations rejected")
            streak = streak + 1 if new and new >= changed else 0
            material_streak = material_streak + 1 if (new + changed + rejected) > 0 else 0
            if streak == 2:
                problems.append(f"{path}: round {row['round']} is the second running where `New rows` "
                                f"({new}) is at least `Verdict changes` ({changed}) — the loop is "
                                f"discovering the checklist, not refining it. Stop, redo steps 1–2, "
                                f"log the round as `rebuilt`, restart at round 1")
        if material_streak >= 5:
            problems.append(f"{path}: round {rounds[-1]['round']} ended 5 material rounds without "
                            f"a `rebuilt` or `escalated` stop — stop patching row by row, "
                            f"diagnose the shared root cause, and ask the user")

    non_empty = [(h, r) for h, r in logs if r]
    if non_empty:
        if any("escalated" in r[-1].get("status", "").lower() for _, r in non_empty):
            first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            if not re.search(r"\b(escalated|incomplete)\b", first_line, re.I):
                problems.append(f"{path}: round log ends on `escalated` without an `ESCALATED` or "
                                f"`INCOMPLETE` first line — name why the loop stopped so a paused "
                                f"audit cannot read like a finished one")
        cross = [(h, r) for h, r in non_empty if not is_shard_heading(h)]
        final_heading, final_rounds = cross[-1] if cross else non_empty[-1]
        review_rows = [
            row for row in final_rounds
            if not any(k in row.get("status", "").lower() for k in ("rebuilt", "escalated"))
        ]
        if review_rows:
            last_review = review_rows[-1]
            is_unconverged_shard = (
                is_shard_heading(final_heading)
                and "unconverged" in last_review.get("status", "").lower()
            )
            if not is_unconverged_shard and num(last_review, "verdict changes") > 5:
                problems.append(f"{path}: the last review round changed {num(last_review, 'verdict changes')} "
                                f"verdicts and nothing reviewed them — a flip is a new claim; run the "
                                f"round after")
    return problems


CITE = re.compile(r"\b([A-Za-z][\w.-]*?)\s*:\s*(\d+)(?:\s*[-–]\s*(\d+))?")


def inventory(text):
    """Doc ID -> path, from the source inventory table, so a citation can be opened."""
    docs, header, in_inv = {}, None, False
    for line in text.splitlines():
        if line.startswith("#"):
            in_inv, header = "inventory" in line.lower(), None
            continue
        if not in_inv or not line.strip().startswith("|") or set(line.strip()) <= set("|- :"):
            continue
        cells = _cells(line)
        if header is None:
            header = [c.lower() for c in cells]
            continue
        row = dict(zip(header, cells))
        did, dpath = row.get("doc id", ""), row.get("path", row.get("path / url", ""))
        if did and dpath:
            docs[did.lower()] = dpath.strip("`")
    return docs


def check_citation(rid, evidence, quote, docs, base):
    """'' when the quote sits at the cited line (±2), else why not. A line number that is
    really a rule number, or a quote copied from a different line, passes every format check
    and costs a review round each — this is the check the reviewer was doing by hand."""
    m = CITE.search(evidence)
    if not m or not quote.strip():
        return ""
    doc, start, end = m.group(1).lower(), int(m.group(2)), int(m.group(3) or m.group(2))
    fpath = docs.get(doc) or (doc if os.path.exists(os.path.join(base, doc)) else None)
    if not fpath:
        return ""                                           # a section, or a doc not on disk
    fpath = os.path.join(base, fpath)
    if not os.path.isfile(fpath):
        return ""
    lines = open(fpath, encoding="utf-8", errors="replace").read().splitlines()
    if start > len(lines):
        return f"{rid} cites {m.group(0)} but {fpath} has {len(lines)} lines"
    needle = re.sub(r"\s+", " ", quote.strip().strip('"“”\'`…').strip())[:24].lower()
    window = " ".join(lines[max(0, start - 3):min(len(lines), end + 2)])
    if needle and needle not in re.sub(r"\s+", " ", window).lower():
        return (f"{rid} cites {m.group(0)} but the quote is not within two lines of it — a rule "
                f"number written as a line number, or a quote from another line?")
    return ""


def lint(path, verdicts=VERDICTS_A):
    problems, seen, counts = [], Counter(), Counter()
    text_all = open(path, encoding="utf-8").read()
    docs, base = inventory(text_all), os.getcwd()

    unkeyed = []
    for n, cells, header in rows(path, unkeyed):
        rid = re.split(r"\s*\[OBSOLETE", cells[0], maxsplit=1, flags=re.I)[0].strip()
        if not ID_RE.fullmatch(rid) or not re.search(r'[A-Za-z]', rid):
            problems.append(f"{path}:{n}: invalid requirement ID {rid!r}")
            continue
        if len(cells) < 3:
            problems.append(f"{path}:{n}: {rid} has an incomplete verdict row")
            continue
        # a retired row keeps its id and says so; it has no verdict to lint
        if "[OBSOLETE" in cells[0].upper() or "[OBSOLETE" in cells[1].upper():
            seen[rid] += 1
            continue
        column = next(header.index(name) for name in ('verdict', 'confidence', 'answer') if name in header)
        verdict = cells[column] if column < len(cells) and cells[column] in verdicts else None
        seen[rid] += 1
        if verdict is None:
            problems.append(f"{path}:{n}: {rid} has no valid verdict (one of {sorted(verdicts)})")
            continue
        counts[verdict] += 1
        rest = " ".join(cells[column + 1:])
        if verdict not in NO_EVIDENCE_NEEDED:
            if not rest.strip():
                problems.append(f"{path}:{n}: {rid} is '{verdict}' with no evidence or quote")
            elif not LOCATED.search(rest):
                # a file name says where to look, not what it says: a verdict flipped to
                # Covered on "the file contains the word" is a grep, and the line is the proof
                problems.append(f"{path}:{n}: {rid} is '{verdict}' citing no line or section "
                                f"(D1:12, D1 §2.3) — a file name is not a citation")
            else:
                after = cells[column + 1:]
                why = check_citation(rid, after[0] if after else "",
                                     after[1] if len(after) > 1 else "", docs, base)
                if why:
                    problems.append(f"{path}:{n}: {why}")
        elif verdict != "Undecided":
            m = SEARCHED.search(rest)
            terms = [t for t in re.split(r"[,、，]", m.group(1)) if t.strip()] if m else []
            if not m or len(terms) < 2 or not m.group(2).strip():
                problems.append(f"{path}:{n}: {rid} is '{verdict}' without a checkable search — "
                                f"write `searched: <term>, <variant> in <Doc IDs>`; one spelling "
                                f"of the spec's own word is how a search failure becomes a gap")

    problems += [f"{path}: duplicate ID {rid} ({c} rows)" for rid, c in seen.items() if c > 1]
    problems += [f"{path}:{n}: table has a Verdict column but its first column is not an ID heading "
                 f"(Req ID, ID, Q ID, Requirement, Req); its rows were not linted" for n in unkeyed]

    if not counts:
        problems.append(f"{path}: no verdict rows found — is this the right file?")
    text = open(path, encoding="utf-8").read()
    if "## Round findings" not in text:
        problems.append(f"{path}: no '## Round findings' section — was the review loop run?")
    if "## Round log" not in text:
        problems.append(f"{path}: no '## Round log' table — convergence is asserted, not shown")
    if not re.search(r"^#+ .*(Source inventory|Inventory)", text, re.M | re.I):
        problems.append(f"{path}: no source inventory — which documents were read, and which were not?")
    elif "searched the tree for" not in text.lower():
        problems.append(f"{path}: the inventory was never checked against the tree — list the "
                        f"terms you searched the whole tree for (`Searched the tree for: …`); a "
                        f"set nobody checked is what a review loop then rediscovers one row per "
                        f"round")
    problems += lint_round_log(path, text)
    if re.search(r"\bshard|not-accessed\b", text, re.I) and "coverage" not in text.lower():
        problems.append(f"{path}: sharded audit with no coverage declaration")

    return problems, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", help="docs-review report (markdown)")
    parser.add_argument("--mode", type=str.lower, choices=("a", "b"), default="a",
                        help="a: requirement verdicts (default), b: investigation answers")
    parser.add_argument("--selfcheck", action="store_true", help="run the built-in self-checks")
    args = parser.parse_args()
    if args.selfcheck:
        selfcheck()
        return 0
    if args.report is None or not os.path.isfile(args.report):
        parser.error(f"report not found: {args.report}" if args.report else "a report path is required")
    problems, counts = lint(args.report, VERDICTS_B if args.mode == "b" else VERDICTS_A)

    print(f"{sum(counts.values())} rows: " + ", ".join(f"{v}={c}" for v, c in counts.most_common()))
    for p in problems:
        print("  " + p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
