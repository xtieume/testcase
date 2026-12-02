<p align="center">
  <a href="README.md"><img alt="English" src="https://img.shields.io/badge/EN-English-blue?style=flat-square"></a>
  <a href="README.vi.md"><img alt="Tiếng Việt" src="https://img.shields.io/badge/VI-Tiếng_Việt-cc6699?style=flat-square"></a>
</p>

<h1 align="center">proveit</h1>

<p align="center"><strong>Your agent says done. Make it prove it.</strong></p>

<p align="center">
  <a href=".claude-plugin/plugin.json"><img alt="Version" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxtieume%2Fproveit%2Fmain%2F.claude-plugin%2Fplugin.json&query=%24.version&label=version&color=6c63ff&style=flat-square"></a>
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude_Code-ready-d97757?style=flat-square">
  <img alt="Codex" src="https://img.shields.io/badge/Codex-ready-412991?style=flat-square">
  <img alt="ZCode" src="https://img.shields.io/badge/ZCode-ready-informational?style=flat-square">
  <img alt="Cursor" src="https://img.shields.io/badge/Cursor-ready-black?style=flat-square">
  <img alt="Antigravity" src="https://img.shields.io/badge/Antigravity-ready-4285F4?style=flat-square">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/xtieume/proveit?color=green&style=flat-square"></a>
  <a href="https://github.com/xtieume/proveit/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/xtieume/proveit?color=f5a623&style=flat-square"></a>
</p>

<p align="center">
  <a href="#get-started"><img alt="Get started" src="https://img.shields.io/badge/Get_started-2EA043?style=for-the-badge"></a>
  <a href="docs/how-it-works.md"><img alt="How it works" src="https://img.shields.io/badge/How_it_works-1F6FEB?style=for-the-badge&logo=mermaid&logoColor=white"></a>
  <a href="../../releases"><img alt="Releases" src="https://img.shields.io/badge/Releases-6E7681?style=for-the-badge&logo=github&logoColor=white"></a>
</p>

<p align="center">
  <a href="docs/how-it-works.md#1-the-pipeline"><img alt="The pipeline" src="https://img.shields.io/badge/1-The_pipeline-8957e5?style=flat-square"></a>
  <a href="docs/how-it-works.md#2-what-changes"><img alt="What changes" src="https://img.shields.io/badge/2-What_changes-1f6feb?style=flat-square"></a>
  <a href="docs/how-it-works.md#3-how-one-row-is-decided"><img alt="How a row is decided" src="https://img.shields.io/badge/3-How_a_row_is_decided-2ea043?style=flat-square"></a>
  <a href="docs/how-it-works.md#4-proving-the-checks-themselves"><img alt="Proving the checks" src="https://img.shields.io/badge/4-Proving_the_checks-d97757?style=flat-square"></a>
</p>

proveit is a set of agent skills that won't take "done" on faith. It pins down every requirement, turns each one into a real test, builds until every check exits 0 — then breaks your code on purpose to prove each test actually catches the bug it guards.

## "Done" is a claim. proveit wants evidence.

You ask an AI agent to build a feature. It says done. You check: a requirement is missing, a test was never written, the edge case from the third comment on the ticket got ignored. You ask again. It finds more. Repeat.

Worse: the tests it did write are green. Are they testing anything?

proveit ends that loop.

**Every requirement counted.** Each one gets an id, a yes/no question and the line it came from. Nothing quietly drops out.

**Real tests, not a checklist.** Requirements become test cases, and test cases become tests in your repo's own framework, run by your repo's own runner.

**Done means exit 0.** `goalrun` builds phase by phase and won't say done until the whole ledger passes. Not "done pending X". Not "I checked by hand".

**Tests that bite.** `--verify` plants the exact bug each test exists to catch and runs it again. Still green? `HOLLOW`. Red because the program crashed, nothing ran, or the red won't repeat? `CRASHED`, `RAN NOTHING`, `FLAKY`. Only a test that fails for the right reason counts.

## From ticket to shipped

The core pipeline, one handoff per stage. Use any stage alone, or chain them and hand off the whole job:

| Step | Skill | You get |
| ---- | ----- | ------- |
| 1. Require | `docs-review` | Atomic `REQ-` ids, each a yes/no, each citing its source line |
| 2. Test | `testcase` | `TC-` ids traced to a `REQ-`, implemented as tests in the repo's own framework |
| 3. Build & prove | `goalrun` | The implementation, phase by phase, until the ledger exits 0 and every check is shown to catch its bug |

Four diagrams of the pipeline, and of how `goalrun` decides a row and proves a check: [How these skills work](docs/how-it-works.md).

## Get started

1. Install the plugin (Claude Code shown; [other hosts below](#install)):
   ```bash
   claude plugin marketplace add xtieume/proveit
   claude plugin install proveit@proveit-marketplace
   ```
2. Point it at a spec: *"write test cases for spec.md"*.
3. Hand off the build: *"/goalrun build the export feature and don't stop until it's done"*.

> [!TIP]
> **On Claude Code, start with `/goal`.** `/goal` sets a condition that is checked after every turn, and Claude keeps working until it holds — so the run doesn't stop halfway to ask whether to continue:
> ```
> /goal /goalrun build the export feature — done when whole-ledger --verify exits 0 with current evidence
> ```

> [!TIP]
> **Already think it's finished?** Ask *"is this actually done?"* — `goalrun` audits the work against its ledger and tells you what's still red.

## Continue across agents

Each goal is a named run under `.testcases/runs/<id>/`, out of git; its test case table goes
into the repo only if you name a path. Another agent in the same workspace picks it up:

```bash
GOALRUN=.agents/skills/goalrun/scripts/goalrun.py
python3 "$GOALRUN" init export-v1 --goal "Ship CSV export" --spec spec.md   # before any edit
python3 "$GOALRUN" resume export-v1 --owner agent-a   # copy the JSON token into TOKEN
python3 "$GOALRUN" checkpoint export-v1 --token "$TOKEN" --phase build --next "Implement TC-EXP-004"
python3 "$GOALRUN" release export-v1 --token "$TOKEN" --note "Continue TC-EXP-004"
python3 "$GOALRUN" resume export-v1 --owner agent-b   # receives a new token
```

The new owner reruns the whole-ledger `--verify` before calling it done. Details:
[How these skills work §5](docs/how-it-works.md#5-independent-runs-and-agent-handoff).

## Report and evidence

Every run of the ledger is recorded as R1, R2, … in the run's `history.jsonl`. One command turns
that history into a single HTML page, with no model involved: the verdict, the latest run against
the one before it, every run with its time, the rows that need attention and every row with a filter.

```bash
python3 "$GOALRUN" report export-v1                   # English page in .testcases/runs/export-v1/
python3 "$GOALRUN" report export-v1 --lang vi         # any language; requirement text from a translation cache
python3 "$GOALRUN" report export-v1 --evidence        # with screenshots, videos, logs; exit 1 when any is missing
python3 "$GOALRUN" evidence export-v1                 # what each test case has and lacks
```

Evidence is whatever the `Evidence` column of `testcases.md` declares (`IMG`, `VID`, `LOG`, `API`,
`FILE`, `PDF`…). Tests write it to `$GOALRUN_ARTIFACTS`; hover a thumbnail to see the run before
and the run after side by side. Details: [goalrun/references/report.md](.agents/skills/goalrun/references/report.md).

## Install

**Claude Code** — marketplace install, gets every skill in the repo:

```bash
claude plugin marketplace add xtieume/proveit
claude plugin install proveit@proveit-marketplace
```

**ZCode** — same flow, reading `.zcode-plugin/`:

```bash
zcode plugin marketplace add xtieume/proveit
zcode plugin install proveit@proveit-marketplace
```

**Codex app / CLI** — add this repository's marketplace, then install:

```bash
codex plugin marketplace add xtieume/proveit
codex plugin add proveit@proveit-marketplace
```

For a local checkout, use `codex plugin marketplace add ./proveit` instead.
In the app, select the `proveit` marketplace in Plugins. Restart the session.
See [Codex setup](.codex/INSTALL.md) for older CLI versions, Windows, and updates.
This repository marketplace is separate from OpenAI's public directory.

**Other plugin hosts** — all use the same skill catalog:

| Host | Install | Packaging |
| ---- | ------- | --------- |
| Cursor | Add the GitHub repository URL in Settings → Plugins when supported, or use native skills below | `.cursor-plugin/plugin.json` |
| Devin CLI | `devin plugins install xtieume/proveit` | `.devin-plugin/plugin.json` + root `skills/` |
| Kimi Code | `/plugins install https://github.com/xtieume/proveit` | `.kimi-plugin/plugin.json` |
| Hermes Agent | `hermes plugins install xtieume/proveit --enable` | `.hermes-plugin/` registers each skill |
| Muse | Clone the repo, then `muse plugins install ./proveit` | `.muse-plugin/` lists each skill explicitly |
| Gemini CLI | `gemini extensions install https://github.com/xtieume/proveit` | `gemini-extension.json` + root `skills/` |
| Pi | `pi install git:github.com/xtieume/proveit` | `package.json` → `pi.skills` |
| Factory Droid | `droid plugin marketplace add https://github.com/xtieume/proveit`, then `droid plugin install proveit@proveit-marketplace` | Claude-compatible marketplace |
| GitHub Copilot CLI | `copilot plugin marketplace add xtieume/proveit`, then `copilot plugin install proveit@proveit-marketplace` | Claude-compatible marketplace |
| Qwen Code | `qwen extensions install xtieume/proveit` | Claude-compatible marketplace |

Install from a local checkout where the host supports local paths until these
files are published. Restart active sessions after installation. Native skill
loading follows each host's capabilities: workflows requesting independent
subagents need a host with delegation tools. Browser capture also needs the
setup described below. Packaging follows [Superpowers' host adapters](https://github.com/obra/superpowers).

**Cursor / Antigravity / OpenCode — native skills** — clone to a permanent
location, then link individual skills into the target project:

```bash
git clone https://github.com/xtieume/proveit.git /absolute/path/to/proveit
mkdir -p .agents/skills
for skill in /absolute/path/to/proveit/.agents/skills/*; do
  ln -s "$skill" .agents/skills/
done
```

Existing entries are preserved: `ln -s` reports same-name collisions. For global
installation, create the host's directory below and link or copy each skill into it:

| Host | Global skill directory |
| ---- | ---------------------- |
| Codex | `~/.agents/skills/` |
| Cursor | `~/.cursor/skills/` |
| Antigravity | `~/.gemini/antigravity/skills/` |
| OpenCode | `~/.config/opencode/skills/` |
| Claude Code | `~/.claude/skills/` |

See [OpenCode setup](.opencode/INSTALL.md) for complete commands. On Windows, copy
folders instead of symlinking. Install once per host; avoid loading the same
catalog through both a plugin and native skill links.

**One skill only** — copy `.agents/skills/<name>/` into the relevant directory.
Include `goalrun/` alongside `docs-review/` or `testcase/` for their persistent run context.
Skills trigger on natural language. Explicit invocation is host-specific:
`$testcase` on Codex, `/<name>` where supported, or OpenCode's `skill` tool.

## Skills

Each name links to its `SKILL.md`, which is the reference for that skill — triggers, workflow, flags, scripts.

### Build

| Skill | Does | Trigger |
| ----- | ---- | ------- |
| 🎯 [`goalrun`](.agents/skills/goalrun/SKILL.md) | Turns a goal into a ledger of checks, builds each phase through an independent subagent, and will not say done until the script exits 0. Also audits work someone else called finished | "build X and don't stop until it's done", "is this actually done?" |
| ✍️ [`normalize`](.agents/skills/normalize/SKILL.md) | Rewrites a rambling everyday prompt into a compact engineering prompt — same requirements, imperative form, explicit escalation and done criteria | "rewrite this prompt for /goalrun" |

### Verify

| Skill | Does | Trigger |
| ----- | ---- | ------- |
| 🧪 [`testcase`](.agents/skills/testcase/SKILL.md) | Test cases from a requirement or a Figma design, attacks its own output for missed cases, then implements the automatable ones as runnable tests and files what fails | "write test cases for…" |
| 📋 [`docs-review`](.agents/skills/docs-review/SKILL.md) | Audits docs against a spec: required vs actually written, with a citation per verdict | "review the docs against spec.md" |

### Capture

| Skill | Does | Trigger |
| ----- | ---- | ------- |
| 📥 [`playwright-cdp`](.agents/skills/playwright-cdp/SKILL.md) | Notion pages and Slack threads → markdown through a logged-in browser: body, every comment, and the attachments downloaded | "read this Notion page", "pull this Slack thread" |

## House rules

Conventions every skill here follows, so a new one is predictable before you open it:

- **`SKILL.md` stays small.** Detail goes in `references/`, loaded only when the task needs it.
- **Review before returning.** Skills that produce a deliverable end with an independent subagent pass that re-derives the work and attacks it, repeating until a round adds nothing.
- **Scripts are stdlib.** Python or Node, no install step unless the skill says otherwise; they lint the output rather than trusting it.
- **Verdicts carry evidence.** Any claim about a document or requirement cites the line it came from.

Setup beyond cloning, where a skill needs it:

```bash
cd .agents/skills/playwright-cdp/scripts && npm install   # once
```

## Adding a skill

Drop a folder into `.agents/skills/<name>/` with a `SKILL.md` (frontmatter `name` + `description`), plus optional `references/` and `scripts/`. Directory-based hosts discover it automatically. Muse requires an explicit list: run `python3 scripts/sync_plugins.py` after adding or removing a skill; CI checks for drift. Add a row to the table above. Versions are not edited by hand: merging to `main` synchronizes versions across all plugin, marketplace, Gemini, Pi, and Hermes manifests, tags the commit and publishes a release — `feat:` gives a minor bump, `!` or `BREAKING CHANGE` a major one, anything else a patch.

## Layout

```
.agents/skills/<name>/     SKILL.md + references/ + scripts/
.claude-plugin/            Claude Code manifests
.zcode-plugin/             ZCode manifests
.codex-plugin/             Codex plugin metadata
.agents/plugins/           Codex repository marketplace
.cursor-plugin/            Cursor plugin metadata
.devin-plugin/             Devin plugin metadata
.kimi-plugin/              Kimi plugin metadata
.hermes-plugin/            Hermes manifest + native skill registration
.muse-plugin/              Muse manifest + marketplace
.codex/INSTALL.md          Codex installation guide
.opencode/INSTALL.md       OpenCode native skill installation guide
skills -> .agents/skills   Shared catalog for convention-based hosts
gemini-extension.json      Gemini CLI extension metadata
package.json               Pi package metadata
scripts/sync_plugins.py    Release versions + Muse skill catalog
```

## License

MIT
