# AGENTS.md

Agent skills in `.agents/skills/`. Python 3, stdlib only. Tests: `.github/workflows/test.yml`.

## Before you review or fix

1. Run `python3 scripts/review_skills.py --base origin/main` (`--fix` if you will edit skills).
2. Read each `SKILL.md` it prints. Follow it.
3. Apply each `note` line.

Cannot run the script? Pick by hand from
[sanyuan-skills](https://github.com/sanyuan0704/sanyuan-skills) at `SKILLS_SHA` in `.github/workflows/review.yml`:

- Any change → `code-review-expert`
- Non-`.py` file in `.agents/skills/` changed → also `skill-review`
- You edit that file → also `skill-forge`

## Code Review Rules

- goalrun says PASS/VERIFIED/DONE without a test that ran and failed for the right reason → flag it.
  Safe: a test that fails before the change.
- `ledger.tsv`, `signoff.tsv`, `verify-waivers.json` or run store renamed/reordered → flag it.
  Safe: append new columns or keys.
- `goalrun/SKILL.md` changed, `references/pressure-test.md` not → flag it.
- `goalrun` command or flag changed, `testcase`/`docs-review` SKILL.md not → flag it.
- Version edited by hand, or PR title type (`fix`/`feat`/`!`) wrong for the change → flag it.
