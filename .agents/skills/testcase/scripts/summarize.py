#!/usr/bin/env python3
"""Count and lint a markdown test case table, and optionally export it as CSV.

Counting rows by hand is the step a model gets wrong, so it is done here instead.
So is deciding whether the table is actually risk-covering or just happy-path heavy.

    python3 summarize.py "$TESTCASES"
    python3 summarize.py "$TESTCASES" --requirements "$GOAL_DIR/reqs.txt"
    python3 summarize.py "$TESTCASES" --csv "$TESTCASE_DIR/out.csv"
    python3 summarize.py --diff "$TESTCASE_DIR/previous.md" "$TESTCASES"
    python3 summarize.py --selfcheck
"""

import argparse
import csv
import os
import re
import sys
import tempfile
from collections import Counter

CATEGORIES = [
    "Positive", "Negative", "Boundary", "Validation", "State", "Permission",
    "Error", "Data", "UI", "Integration", "Regression",
]
PRIORITIES = ["P0", "P1", "P2"]
AUTOMATABLE = ["Y", "N"]

# Categories that verify something other than the feature working. A requirement
# covered only by cases outside this set was tested for success alone.
RISK_CATEGORIES = {"Negative", "Boundary", "Validation", "Error", "Permission"}

# Share of Positive cases above which the table is treated as happy-path heavy.
POSITIVE_SHARE_LIMIT = 0.40
# Under this many cases the ratio says nothing, so it is not checked.
RATIO_MIN_ROWS = 10

OBSOLETE = "[OBSOLETE]"

# Phrases that mean the step has no concrete test data.
VAGUE = [
    "valid value", "invalid value", "some value", "any value", "appropriate value",
    "適切な値", "正しい値", "有効な値", "任意の値",
]

# An accepted coverage gap, with the reason on the record:
#   <!-- coverage-ok: R7 — label is display-only, there is no invalid input -->
SUPPRESS_RE = re.compile(r"<!--\s*coverage-ok:(?P<body>.*?)-->", re.DOTALL)
SUPPRESS_SPLIT = re.compile(r"\s+(?:—|–|-{1,2})\s+")


def _cells(line):
    # ponytail: naive split on "|". A literal pipe inside a cell must be written
    # as &#124;. Full markdown escaping would need a real parser.
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _blocks(text):
    """Yield each run of consecutive lines starting with '|'."""
    block = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|"):
            block.append(line)
        elif block:
            yield block
            block = []
    if block:
        yield block


def _is_separator(line):
    return set(line.replace("|", "").replace(" ", "")) <= set("-:")


def _realign(row, headers, canonical):
    """Re-order one row's cells onto the canonical column order, by header name.

    A file written over several sessions ends up with tables that carry the same
    columns in a different order, or drop an optional one. Reading them all with
    the first table's indices would silently report the wrong column.
    """
    by_name = {h.lower(): c for h, c in zip(headers, row)}
    return [by_name.get(h.lower(), "") for h in canonical]


def parse_table(text):
    """Return (headers, rows) for EVERY test case table in the file, merged.

    A file grows one section per feature, each with its own table, and every one of
    them is live test cases. Reading only the first meant duplicate IDs across
    sections went unreported and whole sections were never linted — silently, since
    the count still looked plausible. Tables are merged onto the first Priority
    table's column order.

    Falls back to the biggest table when no header has a Priority column, so a
    mis-typed header still gets counted rather than skipped.
    """
    canonical = None
    merged = []
    best = None
    for block in _blocks(text):
        if len(block) < 3 or not _is_separator(block[1]):
            continue
        headers = _cells(block[0])
        rows = [_cells(l) for l in block[2:]]
        if "priority" in [h.lower() for h in headers]:
            if canonical is None:
                canonical = headers
                merged.extend(rows)
            else:
                merged.extend(_realign(r, headers, canonical) for r in rows)
        elif best is None or len(rows) > len(best[1]):
            best = (headers, rows)
    if canonical is not None:
        return canonical, merged
    return best if best else (None, [])


def col(headers, *names):
    low = [h.lower() for h in headers]
    for n in names:
        if n in low:
            return low.index(n)
    return None


def get(row, idx):
    return row[idx] if idx is not None and idx < len(row) else ""


def is_obsolete(headers, row):
    """The marker counts only in the ID or Test Case cell. Anywhere else it is
    content — an expected result may legitimately quote the word."""
    for idx in (col(headers, "id"), col(headers, "test case")):
        if OBSOLETE in get(row, idx):
            return True
    return False


def live_rows(headers, rows):
    """Rows still in force. Obsolete cases stay in the file but are not counted."""
    return [r for r in rows if not is_obsolete(headers, r)]


def norm(key):
    """Comparison form for Req values, requirement-list IDs and coverage-ok keys."""
    return key.strip().casefold()


def suppressions(text):
    """Return ({key: reason}, problems) for the coverage-ok comments in the file.

    `goalrun` has a sibling marker, `no-row-ok:`, for a requirement with no ledger row.
    Deliberately a different word: this one never excuses a requirement with no case.
    """
    found, problems = {}, []
    for m in SUPPRESS_RE.finditer(text):
        parts = SUPPRESS_SPLIT.split(m.group("body").strip(), maxsplit=1)
        key = re.sub(r"[\s—–-]+$", "", parts[0].strip())
        reason = parts[1].strip() if len(parts) > 1 else ""
        if not key:
            problems.append("coverage-ok comment with no key")
        elif not reason:
            problems.append(f"coverage-ok: {key} — no reason given, state why the gap is accepted")
        else:
            found[key] = reason
    return found, problems


def lint(headers, rows):
    """Return a list of human-readable problems."""
    problems = []
    i_id = col(headers, "id")
    i_cat = col(headers, "category")
    i_pri = col(headers, "priority")
    i_exp = col(headers, "expected result", "expected")
    i_steps = col(headers, "steps")
    i_req = col(headers, "req", "requirement")
    i_auto = col(headers, "automatable")
    i_evidence = col(headers, "evidence")

    for name, idx in [("ID", i_id), ("Category", i_cat), ("Priority", i_pri),
                      ("Expected Result", i_exp), ("Steps", i_steps), ("Req", i_req), ("Evidence", i_evidence)]:
        if idx is None:
            problems.append(f"missing column: {name}")

    seen = Counter(get(r, i_id) for r in rows if get(r, i_id))
    for tc_id, n in seen.items():
        if n > 1:
            problems.append(f"duplicate ID: {tc_id} appears {n} times")

    for n, row in enumerate(rows, 1):
        tc_id = get(row, i_id) or f"row {n}"
        if not get(row, i_id):
            problems.append(f"row {n}: empty ID")
        if is_obsolete(headers, row):
            continue
        if i_evidence is not None and not get(row, i_evidence):
            problems.append(f"{tc_id}: empty Evidence (use — for none)")
        if not get(row, i_exp):
            problems.append(f"{tc_id}: empty Expected Result")
        if not get(row, i_req):
            problems.append(f"{tc_id}: no Req traceability (use REG for regression)")
        pri = get(row, i_pri)
        if pri and pri not in PRIORITIES:
            problems.append(f"{tc_id}: invalid Priority {pri!r} (use P0/P1/P2)")
        cat = get(row, i_cat)
        if cat and cat not in CATEGORIES:
            problems.append(f"{tc_id}: unknown Category {cat!r}")
        auto = get(row, i_auto)
        if i_auto is not None and auto and auto not in AUTOMATABLE:
            problems.append(f"{tc_id}: invalid Automatable {auto!r} (use Y/N)")
        steps = get(row, i_steps).lower()
        for phrase in VAGUE:
            if phrase in steps:
                problems.append(f"{tc_id}: vague step — {phrase!r}, use concrete data")
                break

    return problems


def coverage(headers, rows, suppressed):
    """Return (problems, notes) for happy-path bias and per-requirement risk cover.

    Rule 1 of the skill — never generate only happy paths — is checked here rather
    than left to the model's own judgement about its own output.
    """
    problems, notes = [], []
    i_cat = col(headers, "category")
    i_req = col(headers, "req", "requirement")
    live = live_rows(headers, rows)

    sup = {norm(k): (k, v) for k, v in suppressed.items()}

    if len(live) >= RATIO_MIN_ROWS:
        pos = sum(1 for r in live if get(r, i_cat) == "Positive")
        share = pos / len(live)
        over = share > POSITIVE_SHARE_LIMIT
        if over and "positive-ratio" not in sup:
            problems.append(
                f"happy-path heavy: {pos}/{len(live)} live cases are Positive "
                f"({share:.0%} > {POSITIVE_SHARE_LIMIT:.0%}) — add risk cases, or accept it with "
                "<!-- coverage-ok: positive-ratio — reason -->")
        elif over:
            notes.append(f"Positive share {share:.0%} accepted: {sup['positive-ratio'][1]}")
        else:
            notes.append(f"Positive share: {share:.0%} of {len(live)} live cases")

    by_req = {}
    for row in live:
        req = get(row, i_req)
        if req and norm(req) != "reg":
            by_req.setdefault(norm(req), (req, set()))[1].add(get(row, i_cat))

    for key, (req, cats) in by_req.items():
        if cats & RISK_CATEGORIES:
            continue
        if key in sup:
            notes.append(f"{req} success-path only, accepted: {sup[key][1]}")
            continue
        have = "/".join(sorted(c for c in cats if c)) or "uncategorized"
        problems.append(
            f"{req}: success-path cases only ({have}) — add a "
            f"Negative/Boundary/Validation/Error/Permission case, or accept it with "
            f"<!-- coverage-ok: {req} — reason -->")

    for key, (orig, _) in sup.items():
        if key == "positive-ratio":
            continue
        if key not in by_req:
            problems.append(f"stale coverage-ok: {orig} has no live case, remove the comment")
        elif by_req[key][1] & RISK_CATEGORIES:
            problems.append(f"stale coverage-ok: {orig} now has risk cases, remove the comment")

    return problems, notes


def read_requirements(path):
    """Requirement IDs, one per line. '#' comments and 'ID: description' both fine.
    Duplicates keep their first occurrence."""
    ids, seen = [], set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                rid = re.split(r"[:\s]", line, maxsplit=1)[0]
                if norm(rid) not in seen:
                    seen.add(norm(rid))
                    ids.append(rid)
    return ids


def requirement_coverage(headers, rows, req_ids):
    """Return (problems, report) mapping the requirement list onto the table.

    The table only proves case -> requirement. This is the other direction: a
    requirement nothing traces to is the gap a second pass over the table cannot see.
    """
    i_req = col(headers, "req", "requirement")
    # one case may trace to several requirements (`R1, R2`), split as goalrun's report splits them
    cells = [[p.strip() for p in re.split(r"[,;/+]", get(r, i_req)) if p.strip()]
             for r in live_rows(headers, rows)]
    counts = Counter(norm(p) for parts in cells for p in parts)
    listed = {norm(r) for r in req_ids}

    problems, out = [], ["## Requirement Coverage", ""]
    for rid in req_ids:
        n = counts.get(norm(rid), 0)
        out.append(f"{rid}: {n} case(s)" if n else f"{rid}: 0  <- no test case traces here")
        if not n:
            problems.append(f"requirement {rid}: no test case traces to it")

    originals = {norm(p): p for parts in cells for p in parts}
    for key in sorted(k for k in counts if k and k != "reg" and k not in listed):
        problems.append(f"Req {originals[key]!r} is not in the requirement list — typo, or the list is stale")

    return problems, "\n".join(out)


def diff_tables(old_text, new_text):
    """Return (report, problems) comparing two test case tables by ID."""
    o_head, o_rows = parse_table(old_text)
    n_head, n_rows = parse_table(new_text)
    if not o_head or not n_head:
        return "", ["--diff needs a markdown test case table in both files"]

    def index(headers, rows):
        # the marker is allowed in the ID cell, so strip it before matching — otherwise
        # marking a case obsolete there reads as the ID being deleted outright
        i = col(headers, "id")
        out, clashes = {}, []
        for r in rows:
            key = get(r, i).replace(OBSOLETE, "").strip()
            # a raw duplicate id is lint's finding elsewhere; a collision created by stripping
            # the marker — a live case and its [OBSOLETE] namesake — the diff cannot read
            if key in out and (OBSOLETE in get(r, i)) != (OBSOLETE in get(out[key], i)):
                clashes.append(f"--diff: {key} appears both live and [OBSOLETE] — the diff "
                               f"cannot tell which row changed")
            out[key] = r
        return out, clashes

    (old, o_clash), (new, n_clash) = index(o_head, o_rows), index(n_head, n_rows)
    if o_clash or n_clash:
        # same shape as an unreadable table above: no report, and the reason on the problem
        # channel this function already returns, not a process kill from inside a helper
        return "", o_clash + n_clash
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]

    new_cols = [h for h in n_head if col(o_head, h.lower()) is None]
    obsoleted, changed = [], []
    for tc_id in (k for k in new if k in old):
        fields = [h for h in n_head
                  if col(o_head, h.lower()) is not None
                  and get(old[tc_id], col(o_head, h.lower())) != get(new[tc_id], col(n_head, h.lower()))]
        if not fields:
            continue
        if is_obsolete(n_head, new[tc_id]) and not is_obsolete(o_head, old[tc_id]):
            obsoleted.append(tc_id)
        else:
            changed.append((tc_id, fields))

    out = ["## Diff", "",
           f"added: {len(added)}   changed: {len(changed)}   "
           f"marked obsolete: {len(obsoleted)}   deleted: {len(removed)}", ""]
    for h in new_cols:
        out.append(f"new column: {h} (not compared)")
    for tc_id in added:
        out.append(f"+ {tc_id}")
    for tc_id in obsoleted:
        out.append(f"~ {tc_id} [OBSOLETE]")
    for tc_id, fields in changed:
        out.append(f"* {tc_id}: {', '.join(fields)}")
    for tc_id in removed:
        out.append(f"- {tc_id}")

    problems = [f"{tc_id} was deleted — IDs are permanent, mark it {OBSOLETE} instead"
                for tc_id in removed]
    return "\n".join(out), problems


def summary(headers, rows):
    i_cat = col(headers, "category")
    i_pri = col(headers, "priority")
    i_auto = col(headers, "automatable")
    live = live_rows(headers, rows)
    cats = Counter(get(r, i_cat) for r in live)
    pris = Counter(get(r, i_pri) for r in live)

    out = ["## Coverage Summary", "", f"Total test cases: {len(live)}"]
    obsolete = len(rows) - len(live)
    if obsolete:
        out.append(f"Obsolete, not counted: {obsolete}")
    out.append("")
    for p in PRIORITIES:
        out.append(f"{p}: {pris.get(p, 0)}")
    out.append("")
    for c in CATEGORIES:
        n = cats.get(c, 0)
        out.append(f"{c}: {n}" if n else f"{c}: 0  <- none, confirm N/A or add cases")
    extra = set(cats) - set(CATEGORIES) - {""}
    for c in sorted(extra):
        out.append(f"{c} (unrecognized): {cats[c]}")
    if i_auto is not None:
        autos = Counter(get(r, i_auto) for r in live)
        out += ["", f"Automatable Y: {autos.get('Y', 0)}   N: {autos.get('N', 0)}"]
    return "\n".join(out)


def to_csv(headers, rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)


SAMPLE = """
Intro text.

| ID | Req | Category | Test Case | Preconditions | Steps | Expected Result | Priority | Automatable | Evidence |
| -- | --- | -------- | --------- | ------------- | ----- | --------------- | -------- | ----------- | --- |
| TC-A-001 | R1 | Positive | happy | none | enter `100` | saved | P0 | Y | — |
| TC-A-001 | R1 | Boundary | dup id | none | enter `0` | saved | P1 | N | — |
| TC-A-003 | | Nonsense | no req | none | enter a valid value | | P5 | maybe | — |
| TC-A-004 | R2 | Positive | gone | none | enter `1` | saved | P2 | Y | — |
"""

# 11 live cases, 9 of them Positive. R3 is covered by Positive only, R4 by Boundary.
RATIO_SAMPLE = """
| ID | Req | Category | Steps | Expected Result | Priority | Evidence |
| -- | --- | -------- | ----- | --------------- | -------- | --- |
""" + "".join(
    f"| TC-B-{n:03d} | R3 | Positive | enter `{n}` | saved | P1 | — |\n" for n in range(1, 9)
) + """| TC-B-009 | R4 | Boundary | enter `0` | rejected | P0 | — |
| TC-B-010 | R4 | Positive | enter `1` | saved | P1 | — |
| TC-B-011 | REG | Regression | reopen | unchanged | P2 | — |
| TC-B-012 [OBSOLETE] | R5 | Positive | old | saved | P2 | — |
"""


def selfcheck():
    headers, rows = parse_table(SAMPLE)
    assert headers[0] == "ID", headers
    assert len(rows) == 4, rows

    problems = "\n".join(lint(headers, rows))
    for expected in ["duplicate ID: TC-A-001", "TC-A-003: empty Expected Result",
                     "TC-A-003: no Req traceability", "invalid Priority 'P5'",
                     "unknown Category 'Nonsense'", "vague step",
                     "TC-A-003: invalid Automatable 'maybe'"]:
        assert expected in problems, f"missing {expected!r} in:\n{problems}"
    assert "missing column" not in problems, problems
    assert "\n".join(lint(["Test Case"], [["x"]])).count("missing column") == 7

    assert "missing column: Evidence" in lint(["ID"], [["TC-1"]])
    assert "TC-1: empty Evidence (use — for none)" in lint(["ID", "Evidence"], [["TC-1", ""]])
    assert not any("Evidence" in p for p in lint(["ID", "Evidence"], [["TC-1", "—"]]))

    text = summary(headers, rows)
    assert "Total test cases: 4" in text
    assert "P0: 1" in text and "P1: 1" in text and "P2: 1" in text
    assert "Permission: 0  <- none" in text
    assert "Nonsense (unrecognized): 1" in text
    assert "Automatable Y: 2   N: 1" in text
    assert "Obsolete" not in text

    # Ratio and per-requirement risk cover.
    r_head, r_rows = parse_table(RATIO_SAMPLE)
    assert len(live_rows(r_head, r_rows)) == 11, r_rows
    assert "Obsolete, not counted: 1" in summary(r_head, r_rows)
    cov, notes = coverage(r_head, r_rows, {})
    joined = "\n".join(cov)
    assert "happy-path heavy: 9/11" in joined, joined
    assert "R3: success-path cases only (Positive)" in joined, joined
    assert "R4" not in joined and "REG" not in joined, joined

    cov, notes = coverage(r_head, r_rows, {"positive-ratio": "read-only screen", "R3": "no invalid input"})
    assert cov == [], cov
    assert any("Positive share 82% accepted" in n for n in notes), notes
    assert any("R3 success-path only, accepted" in n for n in notes), notes

    cov, _ = coverage(r_head, r_rows, {"R4": "why", "R9": "why"})
    joined = "\n".join(cov)
    assert "stale coverage-ok: R4 now has risk cases" in joined, joined
    assert "stale coverage-ok: R9 has no live case" in joined, joined

    # Under RATIO_MIN_ROWS the ratio is not checked at all.
    cov, notes = coverage(headers, rows, {})
    assert not any("happy-path heavy" in p for p in cov), cov
    assert not any("Positive share" in n for n in notes), notes

    found, sup_problems = suppressions(
        "<!-- coverage-ok: R7 — display only -->\n"
        "<!-- coverage-ok: R8 -->\n"
        "<!-- coverage-ok: R9 —  -->\n"
        "<!-- coverage-ok:  -->\n")
    assert found == {"R7": "display only"}, found
    assert "coverage-ok: R8 — no reason given" in "\n".join(sup_problems), sup_problems
    assert "coverage-ok: R9 — no reason given" in "\n".join(sup_problems), sup_problems
    assert "coverage-ok comment with no key" in "\n".join(sup_problems), sup_problems

    # Case-insensitive matching: table R3 vs suppression r3, requirement list r4.
    cov, notes = coverage(r_head, r_rows, {"positive-ratio": "why", "r3": "no invalid input"})
    assert cov == [], cov
    assert any("R3 success-path only, accepted" in n for n in notes), notes
    req_problems, _ = requirement_coverage(r_head, r_rows, ["r3", "r4"])
    assert req_problems == [], req_problems

    # The marker only counts in the ID / Test Case cell, not in content.
    quoted = SAMPLE.replace("| saved | P2 | Y |", "| error says [OBSOLETE] per spec | P2 | Y |")
    q_head, q_rows = parse_table(quoted)
    assert len(live_rows(q_head, q_rows)) == len(q_rows), "content mention treated as obsolete"

    # Two-way traceability.
    req_problems, report = requirement_coverage(r_head, r_rows, ["R3", "R4", "R6"])
    assert "R6: 0  <- no test case traces here" in report, report
    joined = "\n".join(req_problems)
    assert "requirement R6: no test case traces to it" in joined, joined
    assert "Req 'R5' is not in the requirement list" not in joined, joined  # obsolete row
    shared = [["TC-X", "R3, R6", "P1"]]
    req_problems, _ = requirement_coverage(["ID", "Req", "Priority"], shared, ["R3", "R6"])
    assert req_problems == [], req_problems
    req_problems, _ = requirement_coverage(r_head, r_rows, ["R3"])
    assert "Req 'R4' is not in the requirement list" in "\n".join(req_problems), req_problems

    # Diff by ID.
    older = SAMPLE.replace("| TC-A-004 | R2 | Positive | gone | none | enter `1` | saved | P2 | Y | — |\n", "")
    report, diff_problems = diff_tables(SAMPLE, older)
    assert "+ " not in report and "- TC-A-004" in report, report
    assert "TC-A-004 was deleted" in "\n".join(diff_problems), diff_problems
    report, diff_problems = diff_tables(older, SAMPLE)
    assert "+ TC-A-004" in report and diff_problems == [], report
    marked = SAMPLE.replace("| TC-A-004 | R2 | Positive | gone |", "| TC-A-004 | R2 | Positive | gone [OBSOLETE] |")
    report, diff_problems = diff_tables(SAMPLE, marked)
    assert "~ TC-A-004 [OBSOLETE]" in report and diff_problems == [], report
    # SKILL.md allows the marker in the ID cell too; that must read as obsoleted, not deleted
    in_id = SAMPLE.replace("| TC-A-004 | R2 |", "| TC-A-004 [OBSOLETE] | R2 |")
    report, diff_problems = diff_tables(SAMPLE, in_id)
    assert "~ TC-A-004 [OBSOLETE]" in report and diff_problems == [], report
    # ...but a table holding the id both live and obsoleted is unreadable, not last-wins
    both = SAMPLE.replace("| TC-A-004 | R2 | Positive | gone |",
                          "| TC-A-004 | R2 | Positive | gone |\n"
                          "| TC-A-004 [OBSOLETE] | R2 | Positive | old |")
    report, diff_problems = diff_tables(SAMPLE, both)
    assert report == "" and any("both live and [OBSOLETE]" in p for p in diff_problems), \
        (report, diff_problems)
    edited = SAMPLE.replace("| saved | P2 | Y |", "| saved and logged | P0 | Y |")
    report, _ = diff_tables(SAMPLE, edited)
    assert "* TC-A-004: Expected Result, Priority" in report, report

    # A column OLD never had is announced once, never reported as a per-row change.
    without_auto = "\n".join(
        "|".join(line.split("|")[:9] + line.split("|")[10:]) if line.strip().startswith("|") else line
        for line in SAMPLE.splitlines())
    report, diff_problems = diff_tables(without_auto, SAMPLE)
    assert "new column: Automatable (not compared)" in report, report
    assert "* TC-" not in report and diff_problems == [], report
    assert diff_tables("nope", SAMPLE)[1] == ["--diff needs a markdown test case table in both files"]

    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as f:
        f.write("# comment\n\nR1: dropdown reflects in L1\nR2\n")
        req_file = f.name
    assert read_requirements(req_file) == ["R1", "R2"], read_requirements(req_file)
    os.unlink(req_file)

    assert parse_table("no table here") == (None, [])

    # Several sections, several tables: every one of them is live test cases. Reading
    # only the first hid whole sections — and the duplicate ID across them with it.
    multi = SAMPLE + """
## Another feature

| ID | Req | Category | Test Case | Preconditions | Steps | Expected Result | Priority | Automatable | Evidence |
| -- | --- | -------- | --------- | ------------- | ----- | --------------- | -------- | ----------- | --- |
| TC-C-001 | R9 | Negative | second table | none | enter `7` | rejected | P1 | N | — |
| TC-A-004 | R9 | Positive | id reused across sections | none | enter `8` | saved | P2 | Y | — |
"""
    m_head, m_rows = parse_table(multi)
    assert len(m_rows) == 6, m_rows
    assert "duplicate ID: TC-A-004 appears 2 times" in lint(m_head, m_rows)

    # Same columns, different order: cells must follow the header name, not the index.
    swapped = SAMPLE + """
| ID | Category | Req | Test Case | Preconditions | Steps | Expected Result | Priority | Automatable | Evidence |
| -- | -------- | --- | --------- | ------------- | ----- | --------------- | -------- | ----------- | --- |
| TC-D-001 | Boundary | R9 | swapped columns | none | enter `0` | rejected | P1 | Y | — |
"""
    s_head, s_rows = parse_table(swapped)
    assert get(s_rows[-1], col(s_head, "category")) == "Boundary", s_rows[-1]
    assert get(s_rows[-1], col(s_head, "req")) == "R9", s_rows[-1]
    assert lint(s_head, s_rows) == [p for p in lint(*parse_table(SAMPLE))], "swapped row must not add lint noise"

    print("selfcheck ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", help="markdown file containing the test case table")
    ap.add_argument("--csv", metavar="PATH", help="also export the table as CSV")
    ap.add_argument("--requirements", metavar="PATH",
                    help="file of requirement IDs, one per line; reports which have no case")
    ap.add_argument("--diff", nargs=2, metavar=("OLD", "NEW"),
                    help="compare two test case tables by ID and exit")
    ap.add_argument("--selfcheck", action="store_true", help="run built-in tests and exit")
    args = ap.parse_args()

    if args.selfcheck:
        selfcheck()
        return 0

    if args.diff:
        old, new = args.diff
        with open(old, encoding="utf-8") as f:
            old_text = f.read()
        with open(new, encoding="utf-8") as f:
            new_text = f.read()
        report, problems = diff_tables(old_text, new_text)
        if report:
            print(report)
        if problems:
            print("\n## Lint\n")
            for p in problems:
                print(f"- {p}")
        return 1 if problems else 0

    if not args.file:
        ap.error("file is required (or use --selfcheck / --diff)")

    with open(args.file, encoding="utf-8") as f:
        text = f.read()
    headers, rows = parse_table(text)

    if not headers:
        print(f"no markdown table found in {args.file}", file=sys.stderr)
        return 1

    print(summary(headers, rows))

    suppressed, problems = suppressions(text)
    cov_problems, notes = coverage(headers, rows, suppressed)
    problems += lint(headers, rows) + cov_problems

    if args.requirements:
        req_problems, report = requirement_coverage(headers, rows, read_requirements(args.requirements))
        print()
        print(report)
        problems += req_problems

    if notes:
        print("\n## Accepted\n")
        for n in notes:
            print(f"- {n}")

    print("\n## Lint\n")
    if problems:
        for p in problems:
            print(f"- {p}")
    else:
        print("clean")

    if args.csv:
        to_csv(headers, rows, args.csv)
        print(f"\nCSV written: {args.csv}")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
