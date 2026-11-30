#!/usr/bin/env python3
"""Which review skills a change needs, and where to read them (stdlib only).

  python3 scripts/review_skills.py [--base origin/main] [--fix]   skills for <base>...HEAD
  python3 scripts/review_skills.py --paths A B ...                 skills for these paths
  python3 scripts/review_skills.py --selfcheck

Prints one line per skill: name, the SKILL.md to read, and why. The skills come from the
sanyuan-skills repo at the commit pinned in .github/workflows/review.yml on the base branch (the
same pin the CI review bot uses; a PR cannot repoint it at its own skills), fetched once into
~/.cache/testcase-review-skills/ (outside the checkout, so a PR cannot plant one either). If the
fetch fails the line carries the GitHub URL instead, and the exit code is 2.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# the checkout under review, wherever this file runs from (AGENTS.md runs main's copy via stdin)
ROOT = Path(subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True,
                           text=True).stdout.strip() or '.')
REPO = 'https://github.com/sanyuan0704/sanyuan-skills'
SKILLS = ('code-review-expert', 'skill-review', 'skill-forge')
CACHE = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'testcase-review-skills'


class Stop(Exception):
    pass


def pin(base):
    """The pinned commit as the base branch has it: the PR under review cannot move it."""
    r = subprocess.run(['git', 'show', f'{base}:.github/workflows/review.yml'], cwd=ROOT,
                       capture_output=True, text=True)
    m = re.search(r'^\s*SKILLS_SHA:\s*([0-9a-f]{40})\s*$', r.stdout, re.M)
    if r.returncode or not m:
        raise Stop(f'no SKILLS_SHA in {base}:.github/workflows/review.yml; run `git fetch origin main`')
    return m.group(1)


def is_skill_text(path):
    # SKILL.md, references, agent metadata: what an agent reads. A skill's scripts/ are code.
    return path.startswith(('.agents/skills/', 'skills/')) and '/scripts/' not in path


def plan(paths, fix=False):
    """[(skill, why)] for these changed paths, plus repo-local reminders."""
    paths = ['.agents/' + p if p.startswith('skills/') else p for p in paths]
    out = [('code-review-expert', 'every change')]
    text = sorted(p for p in paths if is_skill_text(p))
    if text:
        out.append(('skill-review', 'skill text changed: ' + ', '.join(text)))
        if fix:
            out.append(('skill-forge', 'fixing skill text: follow its structure rules when editing'))
    notes = []
    if '.agents/skills/goalrun/SKILL.md' in paths and \
            '.agents/skills/goalrun/references/pressure-test.md' not in paths:
        notes.append('goalrun/SKILL.md changed without references/pressure-test.md: '
                     're-run the pressure test (AGENTS.md, Code Review Rules)')
    return out, notes


def complete(d):
    return all((d / 'skills' / s / 'SKILL.md').is_file() for s in SKILLS)


def fetch(sha):
    """Local folder holding skills/<name>/ at the pinned commit, or None if it cannot be fetched."""
    dest = CACHE / sha
    if complete(dest):
        return dest
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as t:
            r = Path(t) / 'r'
            for cmd in (['init', '-q', str(r)], ['-C', str(r), 'remote', 'add', 'origin', REPO],
                        ['-C', str(r), 'sparse-checkout', 'set', *(f'skills/{s}' for s in SKILLS)],
                        ['-C', str(r), 'fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', sha],
                        ['-C', str(r), 'checkout', '-q', 'FETCH_HEAD']):
                # bounded and never prompting: an unreachable GitHub must not hang a review
                if subprocess.run(['git', *cmd], capture_output=True, timeout=120,
                                  env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'}).returncode != 0:
                    return None
            if not complete(r):             # the pin names a commit without one of the skills
                return None
            shutil.rmtree(r / '.git')
            try:
                os.rename(r, dest)          # atomic: a concurrent run sees all of it or none
            except OSError:                 # dest exists: another run's copy, or a broken one
                if not complete(dest):
                    shutil.rmtree(dest, ignore_errors=True)
                    os.rename(r, dest)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return dest


def changed(base):
    r = subprocess.run(['git', 'diff', '--name-only', '--no-renames', f'{base}...HEAD'], cwd=ROOT,
                       capture_output=True, text=True)
    if r.returncode:
        raise Stop(f'cannot diff {base}...HEAD; run `git fetch origin main`, or pass --paths')
    return [p for p in r.stdout.splitlines() if p]


def selfcheck():
    names = lambda paths, fix=False: [s for s, _ in plan(paths, fix)[0]]
    assert names(['.agents/skills/goalrun/scripts/goalrun.py']) == ['code-review-expert']
    assert names(['README.md']) == ['code-review-expert']
    assert names(['.agents/skills/testcase/SKILL.md']) == ['code-review-expert', 'skill-review']
    assert names(['.agents/skills/goalrun/references/ledger-design.md'], fix=True) == \
        ['code-review-expert', 'skill-review', 'skill-forge']
    assert plan(['.agents/skills/goalrun/SKILL.md'])[1], 'pressure-test reminder'
    assert plan(['skills/goalrun/SKILL.md'])[1], 'the symlinked spelling is the same file'
    assert names(['.agents/skills/playwright-cdp/scripts/doc.mjs']) == ['code-review-expert']
    assert not plan(['.agents/skills/goalrun/SKILL.md',
                     '.agents/skills/goalrun/references/pressure-test.md'])[1]
    assert re.fullmatch(r'[0-9a-f]{40}', pin('HEAD'))
    print('selfcheck ok')
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', default='origin/main')
    ap.add_argument('--paths', nargs='+')
    ap.add_argument('--fix', action='store_true', help='the reviewer will also edit skills')
    ap.add_argument('--selfcheck', action='store_true')
    a = ap.parse_args()
    if a.selfcheck:
        return selfcheck()
    try:
        skills, notes = plan(a.paths or changed(a.base), a.fix)
        sha = pin(a.base)
    except Stop as e:
        print(e, file=sys.stderr)
        return 2
    local = fetch(sha)
    for name, why in skills:
        where = local / 'skills' / name / 'SKILL.md' if local else \
            f'{REPO}/blob/{sha}/skills/{name}/SKILL.md'
        print(f'{name}\t{where}\t{why}')
    for n in notes:
        print(f'note\t{n}')
    return 0 if local else 2


if __name__ == '__main__':
    sys.exit(main())
