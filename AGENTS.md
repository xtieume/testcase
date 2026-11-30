# AGENTS.md

Agent skills (`.agents/skills/`), packaged for several hosts. Python 3, stdlib only.
Tests: see `.github/workflows/test.yml`.

## Before you review or fix

Run `python3 scripts/review_skills.py --base origin/main` (add `--fix` if you will edit
skills). Read every `SKILL.md` it lists and follow it; apply its `note` lines too.
Cannot run it: always `code-review-expert`, plus `skill-review` when a non-`.py` file under
`.agents/skills/` changed, plus `skill-forge` when you edit one — from
[sanyuan-skills](https://github.com/sanyuan0704/sanyuan-skills) at `SKILLS_SHA` in
`.github/workflows/review.yml`.

## Code Review Rules

- **goalrun must never report a false DONE.** Flag any change in
  `.agents/skills/goalrun/scripts/` that lets a row pass or verify without a test that ran
  and failed for the right reason (non-zero exit read as pass, no test ran, crash or timeout
  counted as caught, waiver or signature without evidence). Safe path: a test that fails
  before the change.
- **Old files must still load.** `ledger.tsv`, `signoff.tsv`, `verify-waivers.json` and run
  stores outlive upgrades: append columns or keys, never rename or reorder.
- **Skill text moves with its callers.** `goalrun/SKILL.md` changes need
  `references/pressure-test.md` updated; `testcase` and `docs-review` quote `goalrun`
  commands and must change with them.
- **No hand-edited versions.** Release bumps them from the PR title type (`fix`, `feat`, `!`);
  flag a title whose type does not match the change.
