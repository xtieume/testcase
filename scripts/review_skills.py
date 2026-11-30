#!/usr/bin/env python3
"""Which review skills a change needs, and where to read them (stdlib only).

  python3 scripts/review_skills.py [--base origin/main] [--fix]   skills for <base>...HEAD
  python3 scripts/review_skills.py --paths A B ...                 skills for these paths
  python3 scripts/review_skills.py --selfcheck

Prints one line per skill: name, the SKILL.md to read, and why. The skills come from the
sanyuan-skills repo at the commit pinned in .github/workflows/review.yml (the same pin the CI
review bot uses), fetched once into .review-skills/ (gitignored). If the fetch fails the line
carries the GitHub URL instead, and the exit code is 2.
"""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ('code-review-expert', 'skill-review', 'skill-forge')


def pin():
    text = (ROOT / '.github/workflows/review.yml').read_text()
    get = lambda key: re.search(rf'^\s*{key}:\s*(\S+)', text, re.M).group(1)
    return get('SKILLS_REPO'), get('SKILLS_SHA')


def is_skill_text(path):
    # SKILL.md, references, agent metadata: what an agent reads. A skill's scripts are code.
    return path.startswith(('.agents/skills/', 'skills/')) and not path.endswith('.py')


def plan(paths, fix=False):
    """[(skill, why)] for these changed paths, plus repo-local reminders."""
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


def fetch(repo, sha):
    """Local folder holding skills/<name>/ at the pinned commit, or None if it cannot be fetched."""
    dest = ROOT / '.review-skills' / sha[:12]
    if all((dest / 'skills' / s / 'SKILL.md').is_file() for s in SKILLS):
        return dest
    with tempfile.TemporaryDirectory() as t:
        r = Path(t) / 'r'
        for cmd in (['init', '-q', str(r)], ['-C', str(r), 'remote', 'add', 'origin', repo],
                    ['-C', str(r), 'sparse-checkout', 'set', *(f'skills/{s}' for s in SKILLS)],
                    ['-C', str(r), 'fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', sha],
                    ['-C', str(r), 'checkout', '-q', 'FETCH_HEAD']):
            if subprocess.run(['git', *cmd], capture_output=True).returncode != 0:
                return None
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(r / 'skills', dest / 'skills')
    return dest


def changed(base):
    out = subprocess.run(['git', 'diff', '--name-only', f'{base}...HEAD'], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [p for p in out.splitlines() if p]


def selfcheck():
    names = lambda paths, fix=False: [s for s, _ in plan(paths, fix)[0]]
    assert names(['.agents/skills/goalrun/scripts/goalrun.py']) == ['code-review-expert']
    assert names(['README.md']) == ['code-review-expert']
    assert names(['.agents/skills/testcase/SKILL.md']) == ['code-review-expert', 'skill-review']
    assert names(['.agents/skills/goalrun/references/ledger-design.md'], fix=True) == \
        ['code-review-expert', 'skill-review', 'skill-forge']
    assert plan(['.agents/skills/goalrun/SKILL.md'])[1], 'pressure-test reminder'
    assert not plan(['.agents/skills/goalrun/SKILL.md',
                     '.agents/skills/goalrun/references/pressure-test.md'])[1]
    repo, sha = pin()
    assert repo.startswith('https://') and re.fullmatch(r'[0-9a-f]{40}', sha), (repo, sha)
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
    skills, notes = plan(a.paths or changed(a.base), a.fix)
    repo, sha = pin()
    local = fetch(repo, sha)
    for name, why in skills:
        where = (local / 'skills' / name / 'SKILL.md').relative_to(ROOT) if local else \
            f'{repo}/blob/{sha}/skills/{name}/SKILL.md'
        print(f'{name}\t{where}\t{why}')
    for n in notes:
        print(f'note\t{n}')
    return 0 if local else 2


if __name__ == '__main__':
    sys.exit(main())
