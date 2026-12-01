# AGENTS.md

## Overview

proveit: agent skills for the requirement-to-ship pipeline, packaged for many agent hosts.
Nothing is done until a check proves it. The plugin is `proveit`; `testcase` is one of its skills.

- `testcase`: requirement → test cases → runnable tests
- `goalrun`: build until a ledger of checks proves done (the engine the others call)
- `docs-review`: audit docs against a spec
- `normalize`: rewrite a loose prompt into an engineering prompt
- `playwright-cdp`: pull Notion/Slack pages into markdown

## Layout

- `.agents/skills/<name>/`: `SKILL.md`, `references/`, `scripts/` (`skills/` is a symlink to it)
- `.*-plugin/`, `package.json`, `gemini-extension.json`: host manifests
- `README.md`, `docs/how-it-works.md`: English, each with a `.vi.md` twin
- `scripts/`: repo tools · `tests/`: packaging tests

## Build and test

- Python tooling: Python 3, stdlib only, no install step. `playwright-cdp` is the exception: Node + `playwright-core`.
- Run what CI runs: `.github/workflows/test.yml`.
- Added or renamed a skill → `python3 scripts/sync_plugins.py`.

## Making changes

1. Branch from `main`. Never push to `main`.
2. Change code → add a test that fails before the change.
3. Change `.agents/skills/goalrun/SKILL.md` → re-run `.agents/skills/goalrun/references/pressure-test.md` and update it.
4. Change a `goalrun` command or flag → update `.agents/skills/testcase/SKILL.md` and `.agents/skills/docs-review/SKILL.md`.
5. Change `README.md` or `docs/how-it-works.md` → update its `.vi.md` twin.
6. PR title in Conventional Commits (`fix`, `feat`, `!` for breaking). Release bumps the version from it; never edit versions by hand.

## Review

1. Run main's copy, never the PR's, isolated from the checkout's modules: `git show origin/main:scripts/review_skills.py | python3 -I - --base origin/main` (`--fix` if you will edit skills). No output means `main` has no copy: pick by hand (below).
2. Read each `SKILL.md` it prints. Follow it.
3. Apply each `note` line.

Cannot run it, or `main` has no copy yet? Pick by hand from
[sanyuan-skills](https://github.com/sanyuan0704/sanyuan-skills) at `SKILLS_SHA` in `.github/workflows/review.yml` on `main` (never the PR's copy):

- Any change → `code-review-expert`
- File in `.agents/skills/` outside `scripts/` changed → also `skill-review`
- You edit that file → also `skill-forge`

## Code Review Rules

- goalrun (engine or `SKILL.md`) reaches VERIFIED or DONE without a break that made a real test fail → flag it.
  PASS needs only exit 0 with a test run; MANUAL needs a current signature. Safe: a test that fails before the change.
- `ledger.tsv`, `signoff.tsv`, `verify-waivers.json` or run store renamed/reordered → flag it.
  Safe: append new columns or keys.
- A step in "Making changes" skipped → flag it.
