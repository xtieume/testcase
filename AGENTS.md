# AGENTS.md

Agent skills for the requirement-to-ship pipeline (`testcase`, `goalrun`, `docs-review`,
`normalize`, `playwright-cdp`), packaged for several agent hosts. Skills live in
`.agents/skills/` (`skills` is a symlink to it); the `.*-plugin/` folders are host manifests.

- Scripts are Python 3, standard library only.
- Tests: `python3 .agents/skills/goalrun/scripts/test_goalrun.py` and
  `python3 -m unittest discover -s .agents/skills/goalrun/scripts -p 'test_run*.py'`.
  CI also runs `scripts/sync_plugins.py --check` and `tests/test_plugins.py`.

## Before you review or fix

This repo is itself a set of skills, so a review checks code and skill text with different
skills. Find the ones this change needs:

```sh
python3 scripts/review_skills.py --base origin/main          # review
python3 scripts/review_skills.py --base origin/main --fix    # review, then fix
```

Each output line is `skill <tab> SKILL.md to read <tab> why`. Read every listed `SKILL.md`
and follow its workflow; `note` lines are repo checks to apply as well. The skills come from
[sanyuan-skills](https://github.com/sanyuan0704/sanyuan-skills) at the commit pinned in
`.github/workflows/review.yml`, the same pin the CI review bot uses.

If you cannot run the script, apply its rule by hand: always `code-review-expert`; add
`skill-review` when a file under `.agents/skills/` that is not a `.py` changed; add
`skill-forge` when you will edit such a file. Read them at
`https://github.com/sanyuan0704/sanyuan-skills/tree/<SKILLS_SHA>/skills/<name>/SKILL.md`.

## Code Review Rules

### goalrun must never report a false DONE

`goalrun` exists to say "done" only when a check really proved it. Flag any change to
`.agents/skills/goalrun/scripts/` that lets a row reach PASS, VERIFIED or DONE without a
test that ran and failed for the right reason: a check that passes on a non-zero exit, a
runner that ran no test, a red caused by a crash or a timeout counted as caught, a waiver or
`MANUAL` signature accepted without the evidence the skill asks for.
Safe path: the change adds a test in `test_goalrun.py` or `test_run*.py` that fails before
it. A verdict that only blocks more often (a false HOLLOW or NOT DONE) is lower priority.

### Files written by earlier releases must still load

Users keep `ledger.tsv`, `signoff.tsv`, `verify-waivers.json` and named-run stores
(`.testcases/runs/`) across upgrades. Flag a change that renames, reorders or removes a
column or key, or makes the reader reject a file an earlier release wrote.
Safe path: append new columns or keys, and treat a missing one as the old behaviour.

### Skill text and its callers move together

- When `goalrun/SKILL.md` changes what an agent must do, `references/pressure-test.md`
  must be re-run and updated in the same PR (the skill requires it).
- `testcase` and `docs-review` call `goalrun`. A change to a `goalrun` command, flag or
  output that they quote must update those `SKILL.md` files too.
- A verdict or flag added to the engine must appear in the `SKILL.md` that tells the agent
  how to act on it.

### Releases

Do not edit `version` in the plugin manifests, `package.json` or `gemini-extension.json`:
the Release workflow bumps them on merge from the commit type (`fix` patch, `feat` minor,
`!` or `BREAKING CHANGE` major). Flag a PR whose title type does not match the change, for
example a breaking change to the ledger format titled `fix:`.
