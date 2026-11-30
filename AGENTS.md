# AGENTS.md

## Overview

Agent skills for the requirement-to-ship pipeline, packaged for many agent hosts.

- `testcase`: requirement → test cases → runnable tests
- `goalrun`: build until a ledger of checks proves done (the engine the others call)
- `docs-review`: audit docs against a spec
- `normalize`: rewrite a loose prompt into an engineering prompt
- `playwright-cdp`: pull Notion/Slack pages into markdown

## Layout

- `.agents/skills/<name>/`: `SKILL.md`, `references/`, `scripts/` (`skills/` is a symlink to it)
- `.*-plugin/`, `package.json`, `gemini-extension.json`: host manifests
- `docs/`, `README.md`: English, each with a `.vi.md` twin
- `scripts/`: repo tools · `tests/`: packaging tests

## Build and test

- Python 3, stdlib only. No install step.
- Run what CI runs: `.github/workflows/test.yml`.
- Added or renamed a skill → `python3 scripts/sync_plugins.py`.

## Making changes

1. Branch from `main`. Never push to `main`.
2. Change code → add a test that fails before the change.
3. Change `goalrun/SKILL.md` → re-run `references/pressure-test.md` and update it.
4. Change a `goalrun` command or flag → update `testcase` and `docs-review` `SKILL.md`.
5. Change an English doc → update its `.vi.md` twin.
6. PR title in Conventional Commits (`fix`, `feat`, `!` for breaking). Release bumps the version from it; never edit versions by hand.

## Review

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
- A step in "Making changes" skipped → flag it.
