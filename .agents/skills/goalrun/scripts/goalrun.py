#!/usr/bin/env python3
"""Decide whether a goal is met. The exit code IS the answer.

Named work: init/list/inspect/resume/checkpoint/release/migrate, then --run ID --token TOKEN.
Each run binds its ledger, baseline, requirements, signatures and evidence independently.
Legacy work without named runs reads `.testcases/goalrun/ledger.tsv` — one row per condition, tab-separated (UTF-8, BOM tolerated):

    id<TAB>what must be true<TAB>check<TAB>deliverable<TAB>break

`id`          unique.
`check`       a shell command, or `MANUAL:<owner>` when a human must decide. Never empty.
              `MANUAL:<owner> @ <path>...` also binds the signature to those files.
              A MANUAL row is decided by a person and cannot also name a deliverable.
`deliverable` optional path this row must have produced; `—`, `-` or empty means none.
`break`       the guarded file edit that plants the defect `check` exists to catch (`--verify`).
              A row without one has never gone red; `--lint-ledger` says so unless the
              ledger waives it with a comment line `# verify-ok: <id> — <reason>` — the
              legitimate reason being that the test was written first and its red phase
              was already witnessed by hand.
Extra columns are ignored.

Verdict per row:
  PASS  check exited 0 and (if named) the deliverable's content differs from the baseline
  FAIL  check exited non-zero, timed out, or the deliverable was not shipped
  WAIT  MANUAL row without a valid signature in the selected run's signoff.tsv

Modes (mutually exclusive):
  --baseline          legacy only: record the content of every file in the tree, in
                       `.testcases/goalrun/baseline.json`. Taken once, before the first
                       edit, and before the ledger exists; refused when one is present
                       (--reset replaces it). A deliverable ships when it differs from
                       this record, or was not in it
  --sign ID --who W   a human signs a MANUAL row; W must be the row's owner
  --only A,B          run a subset; prints PHASE OK / PHASE NOT OK, never DONE
  --verify [A,B]      for each row: make the edit its `break` describes, run the row's
                       `check`, demand red, and put the file back byte for byte
  --lint-ledger       problems with the ledger and missing requirements; named runs
                       read their own reqs.txt; legacy uses --requirements FILE (waive: `# no-row-ok: <id> — <why>`)

Only one goalrun runs checks in a tree at a time (`.testcases/goalrun.lock`): a check racing
another build goes red for reasons that are not the code.

Named completion requires a successful whole-ledger --verify with current evidence.
Ordinary checks measure; subset checks prove only a phase.
Exit 0 operation succeeded / checks pass, 1 not done, 2 misuse or broken ledger.
"""
import stat
import argparse, atexit, collections, datetime, fcntl, hashlib, json, os, re, shutil, \
    shlex, signal, subprocess, sys, tempfile, time

GOAL_DIR = os.path.join('.testcases', 'goalrun')
LEDGER = os.path.join(GOAL_DIR, 'ledger.tsv')
SIGNOFF = os.path.join(GOAL_DIR, 'signoff.tsv')
BASELINE = os.path.join(GOAL_DIR, 'baseline.json')
# beside the ledger directory, not inside it: a lock that lived under a directory a break
# could rewrite would be a lock that blinks out from under a racing run
LOCK = os.path.join('.testcases', 'goalrun.lock')
NONE = ('', '—', '-')
SWEEP_BUDGET = 900      # seconds of sweeping (not of the run) the default proof may spend
# a red under a break counts once it repeats: one red can be a flake that happened to land on
# the mutation run. ponytail: 2 halves a 50% flake's odds, not zero; raise it if flakes slip by
MUTATION_RUNS = 2

BREAK_SEP = '::'
SESSION = None  # run_cli binds this for the lifetime of a named CLI command
UNDO_DIR = os.path.join(GOAL_DIR, 'undo')   # bytes a break replaced, until it is put back
# a check that invokes one of these is a test; the zero-tests gate and the lint's
# searches-text rule both key off it, so a lint that echoes "0 tests failed" is not a runner
# that matched nothing, and a grep piped after a runner is still a test
RUNNER_RE = re.compile(r'\b(pytest|unittest|jest|vitest|mocha|rspec|phpunit|go\s+test|'
                       r'cargo\s+test|dotnet\s+test|mvn|gradle|npm\s+test|yarn\s+test|'
                       r'pnpm\s+test|bun\s+test|deno\s+test|playwright\s+test|cypress\s+run|'
                       r'ctest|swift\s+test|flutter\s+test|mix\s+test|sbt\s+test|bazel\s+test|'
                       r'make\s+test|tox|nox)\b(?:-[\w-]+)?(?![.\w/])')
# what a program that never got to run its tests says: the break made it unloadable rather than
# wrong. Under a deleting break as well: deleting the module a test imports proves the test
# imports it, not that it checks the clause
# ponytail: a list of spellings, not a parser. A crash spelled otherwise (PHP `Fatal error`, a
# Ruby `uninitialized constant`) reads as a caught red; add its spelling when one turns up. A
# type-check row (`tsc`) whose break plants a type error reads CRASHED: give it a runtime test
# Every spelling counts only where the tool puts it, at the start of a line (after pytest's `E`,
# or a compiler's `file:line:`): an assertion message that merely mentions `NameError` is a test
# failing, not a crash. AttributeError counts with them: a method the break removed is a name
# that is gone. TypeError or KeyError are what wrong code does at run time, so a test that
# raises one has caught the defect
CRASH_RE = re.compile(r'^\s*(?:E\s+)?(?:NameError|ImportError|ModuleNotFoundError|AttributeError|'
                      r'SyntaxError|IndentationError|TabError)(?::|$)|^ImportError while importing |'
                      r'^\s*(?:ReferenceError: \S+ is not defined|Cannot find module|error\[E\d+\])|'
                      r'^\S+(?:\(\d+,\d+\):|:\d+:\d+ -|:\d+:(?:\d+:)?)\s*error(?: (?:TS|CS)\d+|: cannot find symbol)|'
                      r'^_+ ERROR collecting |^\S+\.go:\d+:\d+: undefined: ', re.MULTILINE)
# what a runner prints when a test it ran failed. ponytail: spellings, like CRASH_RE; a red that
# shows none of them (a `cd` that failed, a missing binary) is not a test that went red
TEST_FAILED_RE = re.compile(r'(?<!\d)[1-9]\d*\s+(failed|failing|failures?)\b|\bFAILED\b|'
                            r'AssertionError|^E\s+assert\b|failures=[1-9]|\bnot ok \d|'
                            r'Tests?:\s+[1-9]\d* failed|--- FAIL:|✕|✗|Failed:\s*[1-9]|'
                            r'(?i:\bfailures:\s*[1-9])|<<< FAILURE!', re.M)
# notes run_check writes when a check ran nothing; a red of that kind is not a test going red
RAN_NOTHING = ('the test runner printed nothing', 'ran no test (')

Row = collections.namedtuple('Row', 'id what check deliverable brk')


class Misuse(Exception):
    """Wrong invocation or a broken ledger. main() turns it into exit 2."""


def load(path):
    if not os.path.exists(path):
        raise Misuse(f'no ledger at {path}')
    rows, seen = [], set()
    for raw in open(path, encoding='utf-8-sig'):
        line = raw.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = [p.strip() for p in line.split('\t')] + ['', '']
        if len(parts) < 5:
            raise Misuse(f'malformed row (need at least 3 tab-separated fields): {line!r}')
        rid, what, check, deliverable, brk = parts[:5]
        if not rid:
            raise Misuse(f'row with empty id: {line!r}')
        if rid in seen:
            raise Misuse(f'duplicate id {rid!r} — every row needs its own name')
        if not check:
            raise Misuse(f'{rid}: empty check — `sh -c ""` exits 0 and decides nothing')
        if check == 'MANUAL' or check.startswith('MANUAL '):
            raise Misuse(f'{rid}: MANUAL row needs an owner — write MANUAL:<owner>')
        deliverable = '' if deliverable in NONE else deliverable
        if check.startswith('MANUAL:') and deliverable:
            raise Misuse(f'{rid}: a MANUAL row is decided by a person and cannot also name '
                         f'a deliverable — a row belongs to a decider or a file, not both')
        seen.add(rid)
        rows.append(Row(rid, what, check, deliverable, '' if brk in NONE else brk))
    return rows


def waivers(path):
    """`# verify-ok: ID — reason` / `# no-row-ok: ID — reason` comment lines in the ledger.

    A gap the author accepted on purpose, with the reason written down. Silence is not a
    waiver, and a waiver with no reason is silence with a prefix — here that line is ignored,
    so the gap it meant to excuse is reported.

    `no-row-ok:` is deliberately not spelled `coverage-ok:`, which `testcase` uses for a
    different thing: there it excuses a requirement whose cases are all success-path, and it
    refuses to excuse a requirement with no case at all. Here it excuses a requirement with no
    row. One marker with opposite preconditions in two halves of one pipeline is a trap."""
    out = {'verify-ok': {}, 'no-row-ok': {}}
    if not os.path.exists(path):
        return out
    # the separator must be surrounded by spaces: ids contain `-` (REQ-A-001), so a looser
    # pattern lets a reasonless waiver split its own id and pass `001` off as the reason
    pat = re.compile(r'\s*#\s*(verify-ok|no-row-ok)\s*:\s*(\S+)\s+[—-]\s+(\S.*?)\s*$')
    with open(path, encoding='utf-8-sig') as f:
        for raw in f:
            m = pat.match(raw)
            if m:
                out[m.group(1)][m.group(2)] = m.group(3)
    return out



WAIVER_BINDINGS = 'verify-waivers.json'


def waiver_hash(row):
    """Bind an observation to every semantic field, including its check and break."""
    return hashlib.sha256(json.dumps(list(row), ensure_ascii=False).encode()).hexdigest()


def _waiver_bindings(path):
    full = os.path.join(os.path.dirname(path), WAIVER_BINDINGS)
    absolute = os.path.abspath(full)
    if os.path.islink(full) or os.path.realpath(absolute) != absolute:
        raise Misuse(f'waiver binding path is symlinked: {full}')
    if not os.path.exists(full):
        return full, {'version': 1, 'bindings': {}}
    try:
        with open(full, encoding='utf-8') as f:
            data = json.load(f)
        if data.get('version') != 1 or not isinstance(data.get('bindings'), dict):
            raise ValueError('unknown binding schema')
        for binding in data['bindings'].values():
            if not isinstance(binding, dict) or not isinstance(binding.get('row_hash'), str) or \
                    not isinstance(binding.get('reason'), str) or \
                    not isinstance(binding.get('used_reasons'), list) or \
                    not all(isinstance(reason, str) for reason in binding['used_reasons']):
                raise ValueError('invalid binding')
    except (ValueError, AttributeError, TypeError) as e:
        raise Misuse(f'invalid waiver bindings at {full}: {e}')
    return full, data


def bind_waivers(path, rows=None):
    """Adopt legacy observations once; refresh only an explicit new red observation.

    Retain prior observations even when their row or comment disappears, so deleting and
    reintroducing an ID or an already-used reason cannot make stale consent fresh.
    Named commands call this before taking their input fingerprint.
    """
    rows = load(path) if rows is None else rows
    full, data = _waiver_bindings(path)
    reasons = waivers(path)['verify-ok']
    changed = False
    for row in rows:
        if row.id not in reasons or row.brk or row.check.startswith('MANUAL:'):
            continue
        reason = reasons[row.id]
        prior = data['bindings'].get(row.id)
        fresh = (prior is not None and reason not in prior['used_reasons'] and
                 re.search(r'\btest-first\b.*\bseen red\b', reason, re.IGNORECASE))
        if prior is None or fresh:
            used = prior['used_reasons'] + [reason] if prior else [reason]
            data['bindings'][row.id] = {'row_hash': waiver_hash(row), 'reason': reason,
                                        'used_reasons': used}
            changed = True
    if changed:
        os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.verify-waivers-', dir=os.path.dirname(full) or '.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, sort_keys=True)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, full)
            directory = os.open(os.path.dirname(full) or '.', os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def authorized_waivers(path, rows=None):
    """Keep lint diagnostics for malformed waiver targets; exclude stale observations."""
    rows = load(path) if rows is None else rows
    _, data = _waiver_bindings(path)
    out = waivers(path)
    seen = witnessed_reds()
    for row in rows:
        if row.id not in out['verify-ok'] or row.brk or row.check.startswith('MANUAL:'):
            continue
        prior = data['bindings'].get(row.id)
        if prior is None or prior['row_hash'] != waiver_hash(row) or \
                prior['reason'] != out['verify-ok'][row.id] or not witnessed_red(row, seen):
            del out['verify-ok'][row.id]
    return out


def witnessed_reds():
    """{(row id, row hash)} of every red the run journal saw that a test-first waiver can stand
    on: a measurement, failing a test rather than timing out, running none or crashing before
    any assertion ran (a test that only calls the code goes red on a NameError and green on any
    wrong answer). Read once per authorization pass: the journal grows with every check.
    None in a legacy run, which keeps no journal; there the waiver's sentence is all there is."""
    evidence = getattr(SESSION, 'evidence_dir', None)
    if evidence is None:
        return None
    seen = set()
    for name in os.listdir(evidence) if os.path.isdir(evidence) else ():
        if '-check-' not in name or not name.endswith('.json'):
            continue
        try:
            with open(os.path.join(evidence, name), encoding='utf-8') as f:
                e = json.load(f)
        except (OSError, ValueError):
            continue
        output = str(e.get('output') or '') if isinstance(e, dict) else ''
        if isinstance(e, dict) and e.get('phase') == 'measurement' and e.get('passed') is False \
                and not e.get('timed_out') and e.get('note') != 'interrupted' \
                and not str(e.get('note') or '').startswith(RAN_NOTHING) \
                and not CRASH_RE.search(output) and TEST_FAILED_RE.search(output):
            seen.add((e.get('row_id'), e.get('row_hash')))
    return seen


def witnessed_red(row, seen=None):
    seen = witnessed_reds() if seen is None else seen
    return seen is None or (row.id, waiver_hash(row)) in seen


def read_requirements(path):
    """Requirement ids, one per line. `#` comments and `ID: description` both fine."""
    ids, seen = [], set()
    with open(path, encoding='utf-8-sig') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                head, sep, desc = line.partition(':')
                # `REQ-A-001 REQ-A-002` — with or without a trailing description — would
                # silently measure only the first, and a requirement missing from this file
                # is the blind spot the gate has
                if len(head.split()) > 1:
                    raise Misuse(f'{path}: {line!r} holds more than one id — one per line, or '
                                 f'`REQ-A-001: description`')
                rid = head.strip()
                if not re.match(r'^[A-Za-z0-9][\w.-]*$', rid) or not re.search(r'[A-Za-z]', rid):
                    raise Misuse(f'{path}: {rid!r} is not a requirement id — one id per line, '
                                 f'`REQ-A-001: description` or bare')
                if rid not in seen:
                    seen.add(rid)
                    ids.append(rid)
    if not ids:
        raise Misuse(f'no requirement ids in {path} — an empty list gates nothing')
    return ids


# `MANUAL:<owner>` or `MANUAL:<owner> @ <path>...`; a trailing `@` with no path still says scoped
_MANUAL = re.compile(r'MANUAL:(.*?)(?:\s@(?:\s+(.*))?)?\s*$', re.S)


def owner_of(row):
    m = _MANUAL.match(row.check)
    return ' '.join(m.group(1).split()) if m else ''


def _scope_text(row):
    """The text after ` @ `, '' for a bare `@`, None for an unscoped row."""
    m = _MANUAL.match(row.check) if row.check.startswith('MANUAL:') else None
    if not m or (m.group(2) is None and not re.search(r'\s@\s*$', row.check)):
        return None
    return m.group(2) or ''


def scope_of(row):
    """`MANUAL:<owner> @ <path> [<path>...]`: what the signature vouches for besides the
    wording. Change any of it and the signature no longer covers what is there."""
    text = _scope_text(row)
    if text is None:
        return []
    if not text.strip():
        return ['']                         # `@` and nothing after it: scope_problem says so
    try:
        return shlex.split(text)            # "docs/Dark Mode.png" names one path
    except ValueError:                      # an unclosed quote: scope_problem says so
        return [text]


def _scope_walk(full, cwd=None, onerror=None):
    """os.walk over a scoped folder, past git's store and the workspace's own .testcases (the
    signoff being written): both change without the work changing. A nested .testcases is work."""
    state = os.path.realpath(os.path.join(cwd or '.', '.testcases'))
    for top, dirs, files in os.walk(full, onerror=onerror):
        dirs[:] = sorted(d for d in dirs if d != '.git' and os.path.realpath(os.path.join(top, d)) != state)
        yield top, dirs, files


def scope_problem(paths, cwd=None):
    """Why these scope paths cannot be signed for, or None. A signature vouches for files in
    the work: a path outside the tree, or a symlink whose target can change unseen, is not one."""
    for path in paths:
        if not path.strip():
            return '`@` names no path; list the files the signature covers, or drop the `@`'
        if os.path.isabs(path) or os.pardir in path.split(os.sep):
            return f'{path} is outside the tree; a signature vouches for the work, not the machine'
        full = os.path.join(cwd or '.', path)
        if not os.path.lexists(full):
            return f'{path} does not exist; a signature over nothing covers nothing'
        if os.path.realpath(os.path.dirname(os.path.abspath(full))) != os.path.dirname(os.path.abspath(full)):
            return f'{path} is reached through a symlink; scope the real path'
        found, unreadable = [full], []
        if os.path.isdir(full) and not os.path.islink(full):
            for top, dirs, files in _scope_walk(full, cwd, lambda e: unreadable.append(e.filename)):
                found += [os.path.join(top, n) for n in dirs + files]
        for f in found:
            if os.path.islink(f):
                return f'{os.path.relpath(f, cwd or ".")} is a symlink; scope the file it points to'
            if os.path.isfile(f) and not os.access(f, os.R_OK):
                unreadable.append(f)
        if unreadable:
            # a file goalrun cannot read hashes to a constant: its bytes could change unseen
            return f'{os.path.relpath(unreadable[0], cwd or ".")} cannot be read; a signature needs its bytes'
    return None


def scope_hash(paths, cwd=None):
    h = hashlib.sha256()
    for path in paths:
        # the declaration itself: `@ dir` and `@ dir/x` are two different things to sign
        h.update(b'scope\0' + os.fsencode(path) + f'\0{os.path.isdir(os.path.join(cwd or ".", path))}\0'.encode())
        full = os.path.join(cwd or '.', path)
        found = [(path, full)]
        if os.path.isdir(full) and not os.path.islink(full):
            found = []
            # everything the human named, build output included
            for top, dirs, files in _scope_walk(full, cwd):
                found += [(os.path.relpath(os.path.join(top, n), cwd or '.'), os.path.join(top, n))
                          for n in sorted(files)]
        for relative, f in found:
            # content, never size and mtime: a same-size edit must still go stale. A FIFO or
            # device is never opened (reading one blocks): its type stands for it
            mode = os.lstat(f).st_mode if os.path.lexists(f) else 0
            mark = (f'{_digest(f)}:{mode & 0o7777:o}' if stat.S_ISREG(mode) else _digest(f)
                    if stat.S_ISLNK(mode) else f'type:{stat.S_IFMT(mode)}')
            h.update(os.fsencode(relative) + f'\0{mark}\0'.encode())
    return h.hexdigest()


def what_hash(what):
    return hashlib.sha256(what.strip().encode()).hexdigest()[:12]


def _kill_group(p):
    """Kill the check's whole session; the race with its own exit is not an error."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    p.wait()


def _zero_tests_matched(text):
    """Common test-runner spellings for 'ran, but matched nothing'. A check that invokes a
    runner with a filter matching zero tests exits 0 and reads as PASS unless caught here —
    not exhaustive, add a spelling when a runner's own phrasing isn't one of these.

    The numeric ones guard against a digit right before the `0` (`10 tests` must not match
    `0 tests`), since a plain substring search would."""
    low = text.lower()
    # at the start of a line, past the runner's rules (`=== no tests ran ===`): the code under
    # test may print the same words, and only the runner's own summary says nothing ran
    for marker in ('no tests ran', 'no test matches', 'collected 0 items', 'no tests found',
                   'no tests were found', 'no test files found'):
        if re.search(rf'^[\s=*>:-]*{marker}', low, re.M):
            return marker
    # `0 tests ran/collected/found`, never `0 tests failed`: the second is a suite that passed
    if re.search(r'(?<!\d)0\s+tests?\b(?!\s+(failed|failing|skipped|errored|errors?|pending))', low):
        return '0 tests'
    if re.search(r'(?<!\d)0\s+passing\b', low):
        return '0 passing'
    if 'test run successful' in low and re.search(r'passed:\s*0\b', low):
        return 'Test Run Successful … Passed: 0'
    # every test the check ran was skipped: the runner is happy, nothing was exercised, and a
    # row whose only test is `@skip` reads as PASS while measuring exactly nothing
    if re.search(r'\bok\b\s*\(skipped=\d+\)', low) and not re.search(r'(?<!\d)[1-9]\d*\s+passed', low):
        ran = re.search(r'ran\s+(\d+)\s+tests?', low)
        skip = re.search(r'skipped=(\d+)', low)
        if ran and skip and ran.group(1) == skip.group(1):
            return 'every test skipped'
    if re.search(r'(?<!\d)[1-9]\d*\s+skipped', low) and \
            not re.search(r'(?<!\d)[1-9]\d*\s+(passed|failed|errors?)\b', low):
        return 'every test skipped'
    return None


# Python validates a cached module by source mtime in whole seconds and size, so a same-length
# break planted or restored within the second it was compiled would run the stale body. Checks
# share one bytecode cache per source state; planting or restoring a break starts a new one.
_pycache = []


def source_changed():
    while _pycache:
        # a backgrounded child may still be writing here; never fail the run over it
        shutil.rmtree(_pycache.pop(), ignore_errors=True)


atexit.register(source_changed)


def run_check(cmd, timeout=1800, cwd=None, row_id=None, phase='measurement', detail=None, row_hash=None):
    """Return (ok, one-line summary, timed_out). A check passes only on exit 0 and, if it
    looks like a test runner, only when it actually matched something to run.

    Timeout is reported structurally, not as text: a check that hangs says nothing either way,
    and a check's own output may legitimately end in the words "timed out".

    Output goes to a tempfile, not a pipe, so a backgrounded child that inherits stdout
    cannot hold the run open; the whole session is killed on timeout.

    `detail`, a dict when given, receives the full output as `text`: --verify reads why a
    check went red, not only that it did."""
    detail = {} if detail is None else detail
    if not _pycache:
        _pycache.append(tempfile.mkdtemp(prefix='goalrun-pycache-'))
    scratch_artifacts = (tempfile.mkdtemp(prefix='goalrun-verify-artifacts-')
                         if phase != 'measurement' and 'GOALRUN_ARTIFACTS' in os.environ else None)
    env = {**os.environ, 'PYTHONPYCACHEPREFIX': _pycache[0]}
    if scratch_artifacts is not None:
        env['GOALRUN_ARTIFACTS'] = scratch_artifacts
    try:
        with tempfile.TemporaryFile() as out:
            p = subprocess.Popen(cmd, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, start_new_session=True,
                                 env=env,
                                 pass_fds=(SESSION.workspace_fd,) if SESSION is not None else ())
            try:
                code = p.wait(timeout)
            except subprocess.TimeoutExpired:
                _kill_group(p)
                out.seek(0)
                if SESSION is not None:
                    SESSION.record_check(cmd, p.returncode, out.read().decode('utf-8', errors='replace'), True,
                                         row_id=row_id, phase=phase, passed=False,
                                         note=f'timed out after {timeout}s', row_hash=row_hash)
                return False, f'timed out after {timeout}s', True
            except KeyboardInterrupt:
                _kill_group(p)
                out.seek(0)
                if SESSION is not None:
                    SESSION.record_check(cmd, p.returncode, out.read().decode('utf-8', errors='replace'), False,
                                         row_id=row_id, phase=phase, passed=False, note='interrupted',
                                         row_hash=row_hash)
                raise
            out.seek(0)
            text = out.read().decode('utf-8', errors='replace')
    finally:
        if scratch_artifacts is not None:
            shutil.rmtree(scratch_artifacts, ignore_errors=True)
    # misfire() quotes this text in a printed note: it must not carry the writer token either
    detail['text'] = text.replace(SESSION.token, '[redacted]') if SESSION is not None and SESSION.token else text
    ok, note = code == 0, None
    if RUNNER_RE.search(cmd):
        # a runner that ran anything says so. Silence with exit 0 means the command never
        # reached it — one ledger carried `cd dir \&\& dotnet test ...`, and `sh -c` ran the
        # `cd` with two stray arguments, exit 0, and never called dotnet
        if code == 0 and not text.strip():
            ok, note = False, ('the test runner printed nothing — the command never reached it; '
                               'a stray backslash before && or || in the ledger is the usual cause')
        else:
            # read on a red too: pytest exits 5 when its filter matched nothing, and that red
            # under a break is no test catching it
            marker = _zero_tests_matched(text)
            if marker:
                ok, note = False, (f'ran no test ({marker}) — the filter matched nothing, or every '
                                   f'test it matched was skipped')
    tail = [l.strip() for l in text.splitlines() if l.strip()]
    note = note if note is not None else tail[-1][:96] if tail else f'exit {code}'
    if SESSION is not None and SESSION.token:
        # the note is printed and journalled as-is from here on; a check that echoes
        # its parent command line (ps) would otherwise carry the writer token into
        # the run log and the terminal, not just the private evidence files
        note = note.replace(SESSION.token, '[redacted]')
    if SESSION is not None:
        # Publish the interpreted outcome, retaining the raw process exit code.
        # A runner that matched nothing is already a failure at this boundary.
        SESSION.record_check(cmd, code, text, False, row_id=row_id, phase=phase, passed=ok, note=note,
                             row_hash=row_hash)
    return ok, note, False


def _digest(path):
    """Content id of one path. A symlink is its target, not what the target holds — reading
    through it compares the wrong file, and a relative link dangles from inside a clone."""
    try:
        if os.path.islink(path):
            return 'link:' + os.readlink(path)
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):   # an artifact can be large
                h.update(block)
        return h.hexdigest()
    except OSError:
        return 'unreadable'


def _tree_hashes(root):
    from run_cli import source_entries
    return {os.path.normpath(relative): _mark(full)
            for relative, full, directory in source_entries(root, sys.modules[__name__]) if not directory}


BASELINE_SKIP = {'.git', 'node_modules', '__pycache__', '.venv', '.tox', '.mypy_cache',
                 'obj', 'bin', 'target', 'dist', 'build', '.next', '.testcases', '.codegraph',
                 '.terraform', '.gradle', '.cache', '.pytest_cache', '.ruff_cache', 'coverage'}
# output directories: excluded only where Git ignores them; the rest of BASELINE_SKIP always
OUTPUT_DIRS = {'bin', 'obj', 'target', 'dist', 'build'}
# a deliverable is never this big; a database dump or a cached asset is, and reading it is
# most of the walk. Its size and mtime stand in for its content — a change still registers
BIG_FILE = 32 << 20


def _mark(path):
    """What the baseline records for one path: its digest, or for a file past BIG_FILE its
    size and mtime — `big:<size>:<mtime_ns>` — since hashing gigabytes to notice a change that
    also moves the mtime buys nothing."""
    try:
        st = os.lstat(path)
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            return f'type:{stat.S_IFMT(st.st_mode)}:{st.st_mode & 0o7777}:{st.st_rdev}'
        if not os.path.islink(path) and st.st_size > BIG_FILE:
            return f'big:{st.st_size}:{st.st_mtime_ns}'
    except OSError:
        return 'unreadable'
    return _digest(path)


def take_baseline(cwd=None, path=None, reset=False):
    """Record the content id of every file in the tree — the mark this run's work is measured
    against — and return (data, count).

    The whole tree, not the ledger's deliverables: the ledger does not exist yet at the moment
    this must be taken, which is before the first edit. A baseline taken after the work began
    reads every deliverable as `unchanged` for ever, and the only cure is to undo the work by
    hand. Build outputs are skipped — no requirement ships one — which also keeps the walk short.

    A second baseline is refused unless `reset`: retaking it mid-run moves every mark to now and
    erases the evidence that anything shipped."""
    path = path or BASELINE
    full = os.path.join(cwd or '.', path)
    if os.path.exists(full) and not reset:
        raise Misuse(f'a baseline already exists at {path} — the marks this run is measured '
                     f'against. Retaking it would read every deliverable as unchanged; '
                     f'`--baseline --reset` if that is really what you want')
    root = cwd or '.'
    files = _tree_hashes(root)
    from run_cli import ignore_rules, source_exclusions
    engine = sys.modules[__name__]
    data = {'taken': int(time.time()), 'files': files,
            'excluded': source_exclusions(root, engine), 'ignore_rules': ignore_rules(root, engine)}
    os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
    with open(full, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write('\n')
    return data, len(files)


def read_baseline(path=None, cwd=None):
    path = path or BASELINE
    full = os.path.join(cwd or '.', path)
    if not os.path.exists(full):
        return None
    with open(full, encoding='utf-8') as f:
        return json.load(f)


def not_shipped(path, baseline_files, cwd=None, baseline_exclusions=None, baseline_rules=None):
    """'' when the deliverable exists and differs from the baseline, else the reason.

    An authoritative file the baseline never saw is new since then, so it shipped.
    Excluded outputs cannot be deliverables. A directory shipped when an authoritative
    file under it was added, removed or changed.

    A path the baseline never saw is classified by the ignore rules recorded with it, so
    force-adding a file or editing the rules later cannot turn output into new work."""
    from run_cli import baseline_ignores
    with baseline_ignores(baseline_rules or []) as ignored:
        return _not_shipped(path, baseline_files, cwd, baseline_exclusions, baseline_rules, ignored)


def _not_shipped(path, baseline_files, cwd, baseline_exclusions, baseline_rules, ignored):
    from run_cli import source_entries
    norm = os.path.normpath(path)
    if os.path.isabs(norm) or norm.split(os.sep)[0] == '..':
        return 'path leaves the repository'
    full = os.path.join(cwd or '.', norm)
    if not os.path.lexists(full):
        return 'does not exist'
    authoritative = set(baseline_files)
    for relative in baseline_files:
        parent = os.path.dirname(relative)
        while parent:
            authoritative.add(parent)
            parent = os.path.dirname(parent)

    legacy_candidates = BASELINE_SKIP - OUTPUT_DIRS
    if baseline_rules is None:
        # A workspace can sit inside a parent worktree without its own .git.
        # Resolve that context once, rather than spawning Git for every file.
        try:
            context = subprocess.run(['git', '-C', os.path.abspath(cwd or '.'),
                                      'rev-parse', '--is-inside-work-tree'],
                                     capture_output=True, timeout=10)
        except FileNotFoundError:
            pass
        else:
            if context.returncode == 0 and context.stdout.strip() == b'true':
                legacy_candidates = BASELINE_SKIP

    def excluded_at_baseline(relative, directory):
        if relative in authoritative:
            return False
        if baseline_exclusions is not None and any(
                relative == boundary or relative.startswith(boundary + os.sep)
                for boundary in baseline_exclusions):
            return True
        parts = relative.split(os.sep)
        if baseline_rules is None:
            # Older baselines have no record of the ignore rules. A late tracked
            # override cannot prove such a target was absent at initialization.
            candidates = legacy_candidates
        else:
            candidates = BASELINE_SKIP - OUTPUT_DIRS
            outputs = parts if directory else parts[:-1]
            if any(part in OUTPUT_DIRS and ignored(os.sep.join(parts[:index + 1]))
                   for index, part in enumerate(outputs)):
                return True
        return any(part in candidates for part in parts) or parts[-1] in {'coverage.xml', 'junit.xml'} or \
               parts[-1] == '.coverage' or parts[-1].startswith('.coverage.')

    if norm != os.curdir and excluded_at_baseline(norm, os.path.isdir(full) and not os.path.islink(full)):
        return 'excluded at baseline; later tracking or ignore edits cannot establish a new deliverable'
    selected = {os.path.normpath(relative): (source, directory)
                for relative, source, directory in source_entries(cwd or '.', sys.modules[__name__])
                if not excluded_at_baseline(os.path.normpath(relative), directory)}
    if norm != os.curdir and norm not in selected:
        return 'excluded generated, cache or private path; use an authoritative deliverable'
    if os.path.isdir(full) and not os.path.islink(full):
        def inside(relative):
            return norm == os.curdir or relative == norm or relative.startswith(norm + os.sep)
        # Keep the workspace root's exclusions and tracked overrides. Walking
        # only the deliverable directory loses ignored-output ancestor context.
        now = {relative: _mark(source) for relative, (source, directory) in selected.items()
               if not directory and inside(relative)}
        then = {relative: mark for relative, mark in baseline_files.items() if inside(relative)}
        return '' if now != then else 'unchanged since baseline'
    return '' if _mark(full) != baseline_files.get(norm) else 'unchanged since baseline'


def load_signatures(path=None):
    """id -> {who, date, what_hash, note}. Last line for an id wins."""
    path = path or SIGNOFF
    sigs = {}
    if not os.path.exists(path):
        return sigs
    for raw in open(path, encoding='utf-8-sig'):
        line = raw.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = [p.strip() for p in line.split('\t')] + ['']
        if len(parts) < 5:
            continue
        sigs[parts[0]] = dict(zip(('who', 'date', 'what_hash', 'note', 'scope_hash'),
                                  parts[1:6] + [''] * (6 - len(parts))))
    return sigs


def decide(row, signatures, baseline_files=None, timeout=1800, cwd=None, baseline_exclusions=None,
           baseline_rules=None):
    """Resolve one row to (status, note); status is PASS, FAIL or WAIT."""
    if row.check.startswith('MANUAL:'):
        owner = owner_of(row) or 'unassigned'
        sig = signatures.get(row.id)
        if not sig:
            return 'WAIT', f'awaiting {owner}'
        if ' '.join(sig['who'].split()) != owner_of(row):
            return 'WAIT', f'awaiting {owner} — signature is from a different owner'
        if sig['what_hash'] != what_hash(row.what):
            return 'WAIT', f'awaiting {owner} — signature is for an older wording'
        scope = scope_of(row)
        problem = scope_problem(scope, cwd)
        if problem:
            return 'WAIT', f'awaiting {owner} — {problem}'
        if scope and sig.get('scope_hash') != scope_hash(scope, cwd):
            return 'WAIT', f'awaiting {owner} — signed against an older {" ".join(scope)}'
        return 'PASS', f'signed by {sig["who"]} on {sig["date"]} — {sig["note"]}'
    ok, note, _ = run_check(row.check, timeout, cwd, row_id=row.id, row_hash=waiver_hash(row))
    if not ok:
        return 'FAIL', note
    if row.deliverable:
        why = not_shipped(row.deliverable, baseline_files or {}, cwd, baseline_exclusions, baseline_rules)
        if why:
            return 'FAIL', f'deliverable not shipped: {row.deliverable} — {why}'
    return 'PASS', note


def report(rows, signatures, baseline_files, timeout, cwd=None, times=None, baseline_exclusions=None,
           baseline_rules=None):
    """Print the table. Return [(status, row)]. `times`, if given, collects how long each
    distinct check took, which is what lets a caller price the work it is about to do."""
    width = max(len(r.id) for r in rows)
    results = []
    for row in rows:
        began = time.monotonic()
        status, note = decide(row, signatures, baseline_files, timeout, cwd, baseline_exclusions, baseline_rules)
        if times is not None and not row.check.startswith('MANUAL:'):
            times.setdefault(row.check, time.monotonic() - began)
        print(f'{row.id:<{width}}  {status}  {row.what} — {note}')
        results.append((status, row))
        if SESSION is not None:
            SESSION.record_row(row, status, note)
    return results


def summary(results):
    failing = [r.id for s, r in results if s == 'FAIL']
    waiting = collections.OrderedDict()
    for s, r in results:
        if s == 'WAIT':
            waiting.setdefault(owner_of(r) or 'unassigned', []).append(r.id)
    parts = [f'{len(failing)} failing ({", ".join(failing)})'] if failing else []
    parts += [f'{len(ids)} waiting on {who} ({", ".join(ids)})' for who, ids in waiting.items()]
    return ', '.join(parts)


def sign(rows, row_id, who, note, path=None, today=None):
    """Append a human signature. The signer must be the row's owner."""
    path = path or SIGNOFF
    row = next((r for r in rows if r.id == row_id), None)
    if row is None:
        raise Misuse(f'no row {row_id!r} in the ledger')
    if not row.check.startswith('MANUAL:'):
        raise Misuse(f'{row_id} is decided by its check, not by a signature')
    who = ' '.join((who or '').split())
    if not who:
        raise Misuse('--sign needs --who <person>; an unsigned approval is not one')
    owner = owner_of(row)
    if who != owner:
        raise Misuse(f'{row_id} is owned by {owner or "nobody"}; --who {who} cannot sign it')
    problem = scope_problem(scope_of(row))
    if problem:
        raise Misuse(f'{row_id}: {problem}')
    note = ' '.join((note or '').split())
    today = today or datetime.date.today().isoformat()
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    new = not os.path.exists(path)
    with open(path, 'a', encoding='utf-8') as f:
        if new:
            f.write('# id\twho\tdate\twhat_hash\tnote\tscope_hash\n')
        scope = scope_of(row)
        f.write(f'{row_id}\t{who}\t{today}\t{what_hash(row.what)}\t{note}\t'
                f'{scope_hash(scope) if scope else ""}\n')
    return today


def lint(rows, signatures=None, has_baseline=True, waived=None, requirements=None):
    """Problems with the ledger itself. Empty list means the ledger measures something.

    Two gaps a ledger closes by omission, so both are checked here rather than trusted to
    prose: a row with no `break` (nothing proves its check can fail) and a requirement with
    no row (nothing measures it at all). Either can be waived in the ledger with a reason."""
    problems = []
    if waived is None:
        waived = {'verify-ok': {}, 'no-row-ok': {}}
    if not rows:
        return ['ledger has no rows — nothing is being measured']
    manual = [r for r in rows if r.check.startswith('MANUAL:')]
    for row in manual:
        if not owner_of(row):
            problems.append(f'{row.id}: MANUAL with no owner — name who decides')
    # one subjective row is normal — there is usually something a human must eyeball.
    # more than one is worth a second look, and past 30% of rows the ledger is a
    # list of promises — hence both conditions below.
    if 1 < len(manual) < len(rows) and len(manual) / len(rows) > 0.30:
        problems.append(f'{len(manual)} of {len(rows)} rows are MANUAL (>30%) — this ledger '
                        f'is mostly promises, not checks')
    shipping = [r.id for r in rows if r.deliverable]
    if shipping and not has_baseline:
        problems.append(f'rows {", ".join(shipping)} name deliverables but no baseline is '
                        f'recorded — run --baseline first')
    unbreakable = [r.id for r in rows
                   if not r.brk and not r.check.startswith('MANUAL:')
                   and r.id not in waived['verify-ok']]
    if unbreakable:
        problems.append(f'rows {", ".join(unbreakable)} have no break — nothing proves their '
                        f'check can fail; add one, or waive it in the ledger with '
                        f'`# verify-ok: <id> — <reason>` — legitimate when this is test-first '
                        f'and its red phase was already witnessed. In a named run the waiver '
                        f'counts only once the run journal holds that check going red: run '
                        f'`--only <id>` while a stub makes its assertion fail (a crash such '
                        f'as NameError is not counted)')
    # `\&\&` in a TSV cell is shell escaping that leaked from the heredoc or printf that wrote
    # the row: `sh -c` turns it into a literal `&` argument, the first command runs alone and
    # exits 0, and the runner after it never runs. Nothing legitimate spells && that way
    leaked = [r.id for r in rows if re.search(r'\\&\\&|\\\|\\\|', r.check)]
    if leaked:
        problems.append(f'rows {", ".join(leaked)} contain `\\&\\&` or `\\|\\|` — escaping that '
                        f'leaked into the ledger when it was written; under `sh -c` the command '
                        f'before it runs alone and exits 0, and the check never runs')
    # a break is an edit, and the ledger says which one. A shell command here is the older
    # spelling, and it is not read: it would leave the tree changed with nothing to reverse it
    misshapen = []
    for r in rows:
        if not r.brk:
            continue
        try:
            path, old_text, _ = parse_break(r.brk)
        except Misuse as e:
            misshapen.append(f'{r.id} ({e})')
            continue
        if old_text is None and re.match(r'^(?:sed|rm|cp|mv|echo|printf|perl|python[0-9.]*|sh|bash|node)\s', path):
            misshapen.append(f'{r.id} (shell command instead of a path)')
        if old_text is not None and not old_text:
            misshapen.append(f'{r.id} (nothing to find in {path})')
    if misshapen:
        problems.append(f'breaks that are not an edit: {", ".join(misshapen)} — a break reads '
                        f'`path {BREAK_SEP} what it says now {BREAK_SEP} what it should say '
                        f'instead`, or a bare path to delete the file')
    # the contract is `check` runs the test implementing this requirement's TC. A search over
    # text is the shape that slips past `--verify` too: pair it with a break that edits the
    # same string and the two agree with each other while measuring nothing
    # the waiver the message offers below has to be honoured. ponytail: an inline script that
    # reads a file is not flagged — an assertion on a file's content is often the real test,
    # and a blacklist of spellings is one `check.py` away from bypassed anyway
    searching = [r.id for r in rows
                 if not r.check.startswith('MANUAL:') and r.id not in waived['verify-ok']
                 and re.search(r'\b(grep|rg|ag|ack)\b', r.check)
                 and not RUNNER_RE.search(r.check)]
    if searching:
        problems.append(f'rows {", ".join(searching)} search text instead of running a test — a '
                        f'search proves the word is present, which survives every defect the '
                        f'requirement is about; give the claim a test in the repo, or say in '
                        f'the ledger why this row is hygiene rather than a requirement '
                        f'(`# verify-ok: <id> — <reason>`)')
    # a check that is a constant: it exits 0 whatever the code does
    constant = [r.id for r in rows if re.fullmatch(r'\s*(true|:|exit\s+0|echo\b[^;&|]*)\s*', r.check)]
    if constant:
        problems.append(f'rows {", ".join(constant)} cannot fail — the check exits 0 whatever the '
                        f'code does; give the row a test that runs the code')
    # the shell reports the last command it ran: `pytest | tee log`, `pytest || true`,
    # `make test; true` and `pytest & wait` exit 0 with every test red. Quoted text is an
    # argument (`-k "a|b"`), not shell syntax. ponytail: no full shell parser; escaped
    # quotes and `pipefail` spelled inside a string fool it, and --verify still catches those
    swallowed = []
    for r in rows:
        m = RUNNER_RE.search(r.check)
        rest = re.sub(r"'[^']*'|\"[^\"]*\"|\d*>&\d*-?|&>>?", '', r.check[m.end():]) if m else ''
        # `pytest; exit $?` and `pytest; rc=$?; cleanup; exit $rc` keep the runner's status
        rest = re.sub(r'\s*;\s*(exit\s+\$\?|(\w+)=\$\?\s*;.*exit\s+"?\$\2"?)\s*$', '', rest)
        if '||' in rest or re.search(r';|(?<!&)&(?!&)', rest) or \
                (re.search(r'(?<!\|)\|(?!\|)', rest) and 'pipefail' not in r.check):
            swallowed.append(r.id)
    if swallowed:
        problems.append(f'rows {", ".join(swallowed)} hand the exit code to a later command '
                        f'(`|`, `||`, `;` or `&` after the test runner) — the shell keeps the '
                        f'last exit code, so a red test reads as PASS; end the check with the '
                        f'runner, or for a pipe run it under bash: `bash -o pipefail -c \'...\'` '
                        f'(`/bin/sh` may be dash, which has no pipefail)')
    ids = {r.id for r in rows}
    for sid in (signatures or {}):
        if sid not in ids:
            problems.append(f'signature for {sid!r} but no such row — stale signoff.tsv')
    manual_ids = {r.id for r in manual}
    broken = {r.id for r in rows if r.brk}
    for wid in waived['verify-ok']:
        if wid in broken and wid not in manual_ids:
            problems.append(f'`# verify-ok: {wid}` waives a row that has a break — the waiver '
                            f'silently removes it from every sweep; delete one of the two')
        elif wid in manual_ids:
            problems.append(f'`# verify-ok: {wid}` waives a break on a MANUAL row, which never '
                            f'needs one — delete the line')
        elif wid not in ids:
            problems.append(f'`# verify-ok: {wid}` but no such row — a waiver for nothing reads '
                            f'as a gap someone accepted; delete the line or fix the id')
    if requirements is not None:
        for wid in waived['no-row-ok']:
            if wid not in requirements:
                problems.append(f'`# no-row-ok: {wid}` but no such requirement — delete the '
                                f'line or fix the id')
    if requirements:
        # a waiver excuses a gap someone looked at; past a third of the list it is a bulk pass
        # wearing per-id clothes, and the gate it defeats is the only one that sees a
        # requirement no row measures. Varying the wording does not make it smaller
        skipped = [r for r in requirements if r in waived['no-row-ok']]
        if len(skipped) > 1 and len(skipped) / len(requirements) > 0.30:
            problems.append(
                f'{len(skipped)} of {len(requirements)} requirements are waived with '
                f'`# no-row-ok:` (>30%) — a ledger measuring {len(requirements) - len(skipped)} '
                f'of them is not gated by this list; add rows, or cut the list down to what '
                f'this run is about')
    for req in unmeasured(rows, requirements, waived):
        problems.append(f'{req}: no row measures it — a requirement with no row is a '
                        f'permanent pass; add a row, or waive it in the ledger with '
                        f'`# no-row-ok: {req} — <reason>`')
    return problems


def unmeasured(rows, requirements, waived):
    """Requirements that no row names and no `# no-row-ok:` waiver excuses."""
    missing = []
    for req in (requirements or []):
        if req in waived['no-row-ok']:
            continue
        # whole-token match, so REQ-1 is not satisfied by a row that names REQ-10
        pat = re.compile(rf'(?<![\w.-]){re.escape(req)}(?![\w.-])')
        if not any(pat.search(r.id) or pat.search(r.what) for r in rows):
            missing.append(req)
    return missing


def blast_radius(row, rows, timeout, waived=(), allowance=None, cwd=None):
    """Other rows whose check also goes red under this row's planted break, run inside the
    tree the break was planted in.

    Returns (same-deliverable siblings, crossed rows, rows that hung, checks run, rows the
    sweep had no time left for).

    `waived` names rows the sweep must ignore: ones waived from needing a break, and ones
    already red before anything was planted.

    A sibling delivering the same file is expected collateral — `rm -f src/export.py` reddens
    every row that ships it. A row delivering something else going red means its check cannot
    tell this defect from its own, so neither row proves what it claims. A row waived from
    needing a break has already declared itself undiscriminating (a whole-suite row reddens on
    every defect, which is its job) and is not counted.
    """
    # ponytail: O(rows²) checks. On by default for the whole-ledger proof, bounded by an
    # absolute deadline; --no-blast opts out, a --verify subset never sweeps
    ships = lambda r: os.path.normpath(r.deliverable) if r.deliverable else ''
    hit, stuck, unswept, seen = [], [], [], {}
    # the clock starts when the sweeping does — a row's own break and check are the proof,
    # not the sweep, and charging them to the sweep's budget stops it before it begins
    deadline = time.monotonic() + allowance if allowance is not None else None
    for other in rows:
        if other.id == row.id or other.check.startswith('MANUAL:') or other.id in waived:
            continue
        # rows running the identical command share one result under this break; that is the
        # ledger shape the sweep exists to catch, and also the one that would cost the most
        if other.check not in seen:
            left = deadline - time.monotonic() if deadline else None
            if left is not None and left < 1:
                seen[other.check] = 'unswept'
            else:
                lim = timeout if left is None else min(timeout, int(left))
                ok, _, hung = run_check(other.check, lim, cwd, row_id=other.id, phase='blast')
                # hitting the sweep's own cap is the sweep running out of time, not the check
                # hanging — calling that `stuck` would file a real BLAST as a footnote
                seen[other.check] = ('unswept' if hung and lim < timeout else
                                     'ok' if ok else 'stuck' if hung else 'red')
        verdict = seen[other.check]
        if verdict == 'unswept':
            unswept.append(other.id)
        elif verdict == 'stuck':
            stuck.append(other)
        elif verdict == 'red':
            hit.append(other)
    same = [o.id for o in hit if ships(o) and ships(o) == ships(row)]
    crossed = [o.id for o in hit if o.id not in same]
    swept = sum(1 for v in seen.values() if v != 'unswept')
    return same, crossed, [o.id for o in stuck], swept, unswept


def hold_lock(path=LOCK):
    """One goalrun runs checks in a tree at a time. Returns the open lock, or raises Misuse.

    Two runs building the same tree — or two clones of it racing over an external resource
    such as a port or a database — produce reds that belong to neither: such a red is
    indistinguishable from a real one in the table, so the second run is refused instead.

    `flock` rather than a pid file: the kernel drops the lock when the holder dies, however it
    dies, so a crashed run cannot wedge the next one and there is no stale entry to detect, to
    race over, or to fail to delete. The pid written inside is only there to name the holder."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    try:
        # `a+`, never `w`: `w` truncates before the lock is taken, wiping the pid of whoever
        # is holding it. The truncate below happens after the lock is ours
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        fd = os.fdopen(descriptor, 'a+', encoding='utf-8')
    except OSError as e:
        raise Misuse(f'cannot open the run lock {path}: {e}')
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fd.seek(0)
        who = fd.read().strip() or 'unknown pid'
        fd.close()
        raise Misuse(f'another goalrun is running checks here ({who}) — a check racing another '
                     f'build goes red for reasons that are not the code. Wait for it, or if it '
                     f'is dead, kill the pid: the lock releases with it')
    fd.seek(0)
    fd.truncate()
    fd.write(f'pid {os.getpid()} since {datetime.datetime.now():%H:%M:%S}\n')
    fd.flush()
    return fd


def drop_lock(fd):
    """Release it. The file stays: unlinking a flocked path races the next run onto a lock
    nobody else can see."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
    except OSError:
        pass


def parse_break(text):
    """`path :: text it has :: text it should have instead` -> (path, old, new), or a bare
    `path` -> (path, None, None), meaning the file itself goes away.

    A break is an edit goalrun makes, not a command it runs: what the script wrote, the script
    can write back, so the proof needs no copy of your tree to mutate. It also removes a class
    of ledger bug — no shell quoting, no `sed -i ''` that is BSD on one machine and GNU on the
    next, and no command that exits 0 having done nothing."""
    parts = [f.strip() for f in text.split(BREAK_SEP)]
    if len(parts) == 1:
        return parts[0], None, None
    if len(parts) != 3 or not parts[0]:
        raise Misuse(f'break {text!r} is not `path {BREAK_SEP} old {BREAK_SEP} new` '
                     f'(or a bare path, to delete the file)')
    return parts[0], parts[1], parts[2]


def plant(brk, cwd=None, row_id=None):
    """Make the edit. Return (undo, why-not): `undo` is what restore() needs, or None with a
    reason the break could not fire — which is a finding about the break, and is known before
    the check ever runs."""
    path, old, new = parse_break(brk)
    full = os.path.join(cwd or '.', path)
    if os.path.isabs(path) or os.pardir in path.split(os.sep):
        return None, f'{path} is outside the tree; a break edits the work, not the machine'
    if not os.path.isfile(full):
        return None, f'{path} is not a file here'
    with open(full, 'rb') as fh:
        was = fh.read()
    if old is None:
        if SESSION is not None:
            SESSION.prepare(row_id, path, was, None)
            SESSION.delete(full)
        else:
            os.remove(full)
        source_changed()
        return (full, was), None
    try:
        text = was.decode('utf-8')
    except UnicodeDecodeError:
        return None, f'{path} is not text, so there is nothing to substitute in it'
    seen = text.count(old)
    if seen == 0:
        return None, f'{path} does not contain {old!r}, so the break changes nothing'
    if seen > 1:
        return None, (f'{path} contains {old!r} {seen} times — a break names one place, so '
                      f'that the defect it plants is the one the requirement describes')
    planted = text.replace(old, new).encode('utf-8')
    if SESSION is not None:
        SESSION.prepare(row_id, path, was, planted)
        SESSION.plant(full, planted)
    else:
        with open(full, 'wb') as fh:
            fh.write(planted)
    source_changed()
    return (full, was), None


def restore(undo):
    """Put back exactly the bytes that were there."""
    full, was = undo
    if SESSION is not None:
        SESSION.restore(full, was)
    else:
        os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
        with open(full, 'wb') as fh:
            fh.write(was)
    source_changed()


def keep_undo(row_id, undo, cwd=None):
    """Write the original bytes where the next run will find them. A verify killed outright
    never reaches its own restore, and a file left broken is worse than a slow proof."""
    if SESSION is not None:
        return  # named runs journal before planting, never afterwards
    d = os.path.join(cwd or '.', UNDO_DIR)
    os.makedirs(d, exist_ok=True)
    full, was = undo
    with open(os.path.join(d, row_id), 'wb') as fh:
        fh.write(was)
    with open(os.path.join(d, row_id + '.path'), 'w', encoding='utf-8') as fh:
        fh.write(os.path.relpath(full, cwd or '.'))


def drop_undo(row_id, cwd=None):
    if SESSION is not None:
        SESSION.restored(row_id)
        return
    for suffix in ('', '.path'):
        try:
            os.remove(os.path.join(cwd or '.', UNDO_DIR, row_id + suffix))
        except OSError:
            pass


def undo_a_killed_run(cwd=None):
    """Restore anything a killed verify left planted, before this run reads a broken file and
    calls it a finding. Returns the rows it put back."""
    d = os.path.join(cwd or '.', UNDO_DIR)
    put_back = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if name.endswith('.path'):
            continue
        try:
            with open(os.path.join(d, name + '.path'), encoding='utf-8') as fh:
                rel = fh.read().strip()
            with open(os.path.join(d, name), 'rb') as fh:
                was = fh.read()
        except OSError:
            continue
        restore((os.path.join(cwd or '.', rel), was))
        drop_undo(name, cwd)
        put_back.append(f'{name} ({rel})')
    if put_back:
        print(f'put back what a killed verify left planted: {", ".join(put_back)}')
    return put_back


def misfire(row, note, text):
    """(verdict, note) for a check that went red under its break: VERIFIED, or why the red
    is not the break being caught."""
    if note.startswith(RAN_NOTHING):
        return 'RAN NOTHING', note
    # a deleting break too: a test whose import fails never reached the clause it names. A row
    # about the file itself checks for the file (`test -f`), which prints no crash
    crash = CRASH_RE.search(text)
    if crash:
        line = text[text.rfind('\n', 0, crash.start()) + 1:].split('\n', 1)[0].strip()
        return 'CRASHED', line[:96]
    # a runner says when a test failed; a runner red without that never reached a test (a
    # compile error in a spelling CRASH_RE lacks). A non-runner check (`test -f`) has no such
    # report, so only the crash spellings above apply to it
    if RUNNER_RE.search(row.check) and not TEST_FAILED_RE.search(text):
        return 'CRASHED', f'no test reported a failure — {note}'[:96]
    return 'VERIFIED', note


def _dur(seconds):
    if seconds < 10:
        return f'{seconds:.1f}s'
    return f'{seconds:.0f}s' if seconds < 90 else f'{seconds / 60:.0f} min'


def verify(rows, ids, timeout, cwd=None, blast=False, waived=(), budget=SWEEP_BUDGET,
           signatures=None, baseline_files=None, baseline_exclusions=None, baseline_rules=None):
    """Run the ledger, then plant each row's break, prove its check goes red under it, and
    put the file back. Return True if every row passed and every break was caught.

    The table is the ordinary run — the same work a run does anyway, so the proof is one
    command, not two. A break is an edit this script makes and reverses byte for byte, so
    nothing is copied and nothing stays planted: interrupted, the restore still runs; killed
    outright, the next run puts it back before reading anything."""
    everything = rows                       # --blast scans the whole ledger, not the selection
    if ids:
        rows = select(rows, ids)
    # the table first, in the tree: a row that does not pass where you work proves nothing by
    # going red under a break, and it would redden every other row's sweep for reasons that
    # have nothing to do with the planted defect. This is the run's own table, so the proof
    # does not re-run every check to learn what the run already printed
    scan = everything if blast else rows
    cost = {}
    results = report(scan, signatures or {}, baseline_files or {}, timeout, cwd, cost, baseline_exclusions,
                     baseline_rules)
    already = {r.id for st, r in results if st != 'PASS'}
    print()
    live = [r for r in rows
            if r.brk and not r.check.startswith('MANUAL:') and r.id not in already]
    if live and cost:
        # the pre-pass just timed every check, so the run can say up front what it is about
        # to cost instead of going quiet for as long as rows × checks takes
        own = MUTATION_RUNS * sum(cost[r.check] for r in live)
        line = (f'{len(live)} break row(s); a check takes {_dur(min(cost.values()))}–'
                f'{_dur(max(cost.values()))}; proof ≈ {_dur(own)}')
        if blast:
            sweep = sum(c for r in live for cmd, c in cost.items() if cmd != r.check)
            line += f', sweep ≈ {_dur(sweep)}'
            if budget is not None:
                line += (f' of a {_dur(budget)} budget' +
                         (' — it will stop short; `--blast SECONDS` raises it, `--verify A,B` '
                          'proves a subset without one' if sweep > budget else ''))
        print(line)
    all_ok, ran, sweeps, spent = True, 0, 0, 0.0
    incomplete = []
    for row in rows:
        if row.check.startswith('MANUAL:'):
            print(f'skip {row.id} — MANUAL row')
            if SESSION is not None and row.id not in already:
                SESSION.record_row(row, 'VERIFIED', 'current human signature')
            continue
        if not row.brk:
            print(f'skip {row.id} — no break column')
            if SESSION is not None and row.id not in already:
                valid_waiver = not ids and row.id in waived
                SESSION.record_row(row, 'VERIFIED' if valid_waiver else 'SKIPPED',
                                   'test-first waiver' if valid_waiver else 'no break column')
                if not valid_waiver:
                    all_ok = False
            continue
        if row.id in already:
            all_ok = False
            print(f'ALREADY RED {row.id} — its check fails before the break is planted, so '
                  f'the break proves nothing; fix the row, then verify it')
            continue
        undo, why = plant(row.brk, cwd, row.id)
        if not undo:
            all_ok, ran = False, ran + 1
            if SESSION is not None:
                SESSION.record_row(row, 'BREAK FAILED', why)
            print(f'BREAK FAILED {row.id} — {why}')
            continue
        try:
            # journaling the original can itself fail — an id shaped like a path, a full
            # disk — and the tree is already mutated, so the journal write belongs inside
            # the try whose finally restores the break this row never got to verify
            keep_undo(row.id, undo, cwd)
            detail = {}
            ok, note, hung = run_check(row.check, timeout, cwd, row_id=row.id, phase='mutation',
                                       detail=detail)
            verdict = 'STUCK' if hung else 'HOLLOW' if ok else 'VERIFIED'
            if verdict == 'VERIFIED':
                verdict, note = misfire(row, note, detail['text'])
            # one red can be a flake that happened to land on this run; a caught break is
            # caught every time it is planted
            for _ in range(MUTATION_RUNS - 1):
                if verdict != 'VERIFIED':
                    break
                again_detail = {}
                again, again_note, again_hung = run_check(row.check, timeout, cwd, row_id=row.id,
                                                          phase='mutation', detail=again_detail)
                if again_hung:
                    verdict, note = 'STUCK', again_note
                elif again:
                    verdict = 'FLAKY'
                else:
                    # red again, but each red is read for its reason: a flake on the first run
                    # and a crash on the second are two reds, neither of them a caught defect
                    verdict, again_note = misfire(row, again_note, again_detail['text'])
                    if verdict != 'VERIFIED':
                        note = again_note
            # a verdict other than VERIFIED is known the moment its own mutation checks
            # end; the sweep after it can block for the whole budget, and a kill
            # during that window must not bury the failure the way it buries an
            # unfinished footnote. An expected failure stays unpublished until the
            # sweep is done: it is not a witnessed regression.
            if SESSION is not None and verdict != 'VERIFIED':
                SESSION.record_row(row, verdict, note)
            if blast:
                began = time.monotonic()
                left = None if budget is None else max(0.0, budget - spent)
                same, crossed, stuck, swept, unswept = blast_radius(
                    row, everything, timeout, set(waived) | already, left, cwd=cwd)
                spent, sweeps = spent + time.monotonic() - began, sweeps + swept
                if unswept:
                    incomplete.append(row.id)
            else:
                same, crossed, stuck, unswept = [], [], [], []
            # the row's own verdict first, its sweep footnotes after — printed the other way
            # round, `shared` reads as the previous row's fallout
            if SESSION is not None:
                SESSION.record_row(row, verdict, note)
            ran += 1
            if verdict != 'VERIFIED':
                all_ok = False
            if verdict == 'STUCK':
                print(f'STUCK {row.id} — its check timed out under the break rather than '
                      f'failing; a check that hangs proves nothing about the defect')
            elif verdict == 'HOLLOW':
                print(f'HOLLOW {row.id} — check still passed after break; it does not test '
                      f'what it claims')
            elif verdict == 'FLAKY':
                print(f'FLAKY {row.id} — red under the break once, green under the same break '
                      f'the next time; the red was not the break being caught ({note}). '
                      f'Make the check deterministic, then verify it')
            elif verdict == 'CRASHED':
                print(f'CRASHED {row.id} — {note}: the break stopped the program from loading, '
                      f'so no test got to judge the behaviour. Make the break a wrong value that '
                      f'still runs, then verify it')
            elif verdict == 'RAN NOTHING':
                print(f'RAN NOTHING {row.id} — under the break {note}; a runner that runs no '
                      f'test has not caught anything')
            else:
                print(f'VERIFIED {row.id} — {note}')
            if crossed:
                all_ok = False
                if SESSION is not None:
                    SESSION.record_row(row, 'BLAST', ', '.join(crossed))
                print(f'BLAST {row.id} — its break also reddens {", ".join(crossed)}, which '
                      f'ship elsewhere; those checks cannot tell this defect from their own')
            if stuck:
                all_ok = False
                if SESSION is not None:
                    SESSION.record_row(row, 'STUCK', ', '.join(stuck))
                print(f'stuck {row.id} — {", ".join(stuck)} timed out under its break; those '
                      f'checks hang rather than fail, which the sweep cannot read either way')
            if unswept and SESSION is not None:
                SESSION.record_row(row, 'UNSWEPT', ', '.join(unswept))
            if same:
                print(f'shared {row.id} — {", ".join(same)} went red too, as rows delivering '
                      f'the same file do')
        finally:
            restore(undo)
            drop_undo(row.id, cwd)
    if already:
        all_ok = False
    if not ran:
        if SESSION is not None and not ids and not already and all(
                r.check.startswith('MANUAL:') or (not r.brk and r.id in waived) for r in rows):
            print('no mutation required — current human signatures/test-first waivers validated')
            return True
        # rule 2, turned on the script itself: a run that proved nothing is not a pass
        where = 'no row in this selection' if ids else 'no row'
        print(f'NOTHING VERIFIED — {where} ran a break; --verify proved nothing')
        return False
    if not blast and not ids:
        # a blind spot the run does not name is one nobody closes, so it prints its own price
        # alongside it: the cost of sweeping is knowable from the pre-pass, and deciding
        # whether to pay is the caller's
        would = f'about {_dur(sum(c for r in rows for cmd, c in cost.items() if cmd != r.check))}' \
                if cost else 'a check per row per row'
        print(f'sweep skipped — rows are not proven against each other\'s defects; `--blast` '
              f'sweeps for them, {would}')
    if blast and incomplete:
        # not 'spent the budget': a budget under a check's runtime buys no sweep at all,
        # and 0 check(s) in 0s having spent 1s reads as a bug in the accounting
        print(f'SWEEP STOPPED — a {budget:g}s sweep budget was not enough; {sweeps} sibling '
              f'check(s) ran in {spent:.1f}s and the sweeps for {", ".join(incomplete)} '
              f'are incomplete, '
              f'so those rows are unproven against the rest. Rerun with `--blast SECONDS` for '
              f'a bigger budget, or accept the proof without the sweep')
        all_ok = False
    elif blast:
        print(f'swept {sweeps} sibling check(s) across {ran} break(s) in {spent:.0f}s')
    return all_ok


def select(rows, ids):
    wanted = [s.strip() for s in ids.split(',') if s.strip()]
    if not wanted:
        raise Misuse('no row ids given — name at least one id from the ledger')
    known = {r.id for r in rows}
    unknown = [w for w in wanted if w not in known]
    if unknown:
        raise Misuse(f'no such row(s) in the ledger: {", ".join(unknown)}')
    return [r for r in rows if r.id in wanted]


def main():
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # so SIGTERM kills the check too
    # a --verify pushed to the background writes to a file, and a block-buffered file shows
    # nothing until exit — forty minutes of an empty log reads as a dead run, and gets restarted
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    from run_cli import ACTIONS, lifecycle, named_engine
    from run_store import RunError
    if len(sys.argv) > 1 and sys.argv[1] in ACTIONS:
        try:
            return lifecycle(sys.modules[__name__], sys.argv[1:])
        except KeyboardInterrupt:
            sys.stderr.write('interrupted — evidence and pending journals retained\n')
            return 130
        except (Misuse, RunError, OSError, ValueError) as e:
            sys.stderr.write(f'{e}\n')
            return 2
    ap.add_argument('--run', help='persistent work id (init/list/inspect/resume to manage)')
    ap.add_argument('--token', help='current writer token returned by resume')
    ap.add_argument('--ledger')
    ap.add_argument('--timeout', type=int, default=1800, help='seconds per check')
    ap.add_argument('--requirements', metavar='PATH',
                    help='file of requirement ids, one per line; with --lint-ledger, names '
                         'the ones no row measures')
    ap.add_argument('--who')
    ap.add_argument('--note', default='')
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--only', metavar='A,B', help='run a subset of rows')
    mode.add_argument('--sign', metavar='ID')
    mode.add_argument('--baseline', nargs='?', const='', default=None, metavar='(no argument)',
                      help='record the tree before any work: what every deliverable is later '
                           'measured against. Refused when one exists')
    ap.add_argument('--reset', action='store_true',
                    help='with --baseline: replace the existing baseline')
    mode.add_argument('--lint-ledger', action='store_true')
    mode.add_argument('--verify', nargs='?', const='', metavar='A,B')
    blast = ap.add_mutually_exclusive_group()
    def _seconds(v):
        n = int(v)
        if n < 0:
            raise argparse.ArgumentTypeError('seconds (or nothing for no budget); '
                                             '--no-blast skips the sweep')
        return n

    blast.add_argument('--blast', dest='blast', nargs='?', const=SWEEP_BUDGET, type=_seconds,
                       default=None,
                       metavar='SECONDS',
                       help='with --verify: also run every other row under each planted break, '
                            'to find rows whose checks cannot tell one defect from another. Off '
                            f'unless asked; bare --blast sweeps under a {SWEEP_BUDGET}s budget, '
                            'SECONDS sets another (0 sweeps nothing)')
    blast.add_argument('--no-blast', dest='blast', action='store_const', const=-1,
                       help='say explicitly that the sweep is not wanted; the default already '
                            'skips it')
    a = ap.parse_args()
    try:
        return named_engine(sys.modules[__name__], a)
    except KeyboardInterrupt:
        sys.stderr.write('interrupted — evidence and pending journals retained\n')
        return 130
    except (Misuse, RunError) as e:
        sys.stderr.write(f'{e}\n')
        return 2
    except Exception as e:  # ponytail: any crash is a broken ledger or setup, never a verdict
        sys.stderr.write(f'{type(e).__name__}: {e}\n')
        return 2


def run(a, locked=False):
    a.ledger = a.ledger or LEDGER
    if (a.who or a.note) and not a.sign:
        raise Misuse('--who/--note only mean something with --sign')
    if a.reset and a.baseline is None:
        raise Misuse('--reset is read by --baseline')
    if a.requirements and not a.lint_ledger:
        raise Misuse('--requirements is read by --lint-ledger')
    if a.blast is not None and a.verify is None:
        raise Misuse('--blast/--no-blast is read by --verify')
    if a.timeout < 1:
        raise Misuse('--timeout is seconds per check; 0 or less times out every check '
                     'and files each sibling as stuck')

    if a.requirements and not os.path.exists(a.requirements):
        raise Misuse(f'no requirements file at {a.requirements}')

    if a.baseline is not None:
        if a.baseline:
            raise Misuse(f'--baseline takes no argument — it records the tree as it is; '
                         f'drop {a.baseline!r}')
        # under the lock like the checks: two writers to the baseline file at once could
        # interleave and leave it holding neither write
        lock = None if locked else hold_lock()
        try:
            _, count = take_baseline(reset=a.reset)
        finally:
            if lock is not None:
                drop_lock(lock)
        print(f'baseline: {count} file(s) recorded -> {BASELINE}')
        return 0

    rows = load(a.ledger)
    bind_waivers(a.ledger, rows)

    if a.sign:
        lock = None if locked else hold_lock()
        try:
            date = sign(rows, a.sign, a.who, a.note)
        finally:
            if lock is not None:
                drop_lock(lock)
        print(f'{a.sign} signed by {" ".join(a.who.split())} on {date}')
        return 0

    baseline = read_baseline()

    if a.lint_ledger:
        waived = authorized_waivers(a.ledger, rows)
        reqs = read_requirements(a.requirements) if a.requirements else None
        problems = lint(rows, load_signatures(), has_baseline=baseline is not None,
                        waived=waived, requirements=reqs)
        for p in problems:
            print(p)
        if reqs:
            skipped = sum(1 for r in reqs if r in waived['no-row-ok'])
            gaps = len(unmeasured(rows, reqs, waived))
            print(f'coverage: {len(reqs)} requirement(s) · {len(reqs) - skipped - gaps} carried by '
                  f'rows · {skipped} waived ({skipped * 100 // len(reqs)}%)')
        if not a.requirements:
            print('coverage not checked — no --requirements file; only the rows that exist '
                  'were linted')
        print('ledger measures something' if not problems else
              f'{len(problems)} problem(s) with the ledger itself')
        return 1 if problems else 0

    if not rows:
        raise Misuse('ledger has no rows')

    lock = None if locked else hold_lock()      # from here on the modes that run checks; nothing else builds
    try:
        return _run_checks(a, rows, baseline)
    finally:
        if lock is not None:
            drop_lock(lock)


def _run_checks(a, rows, baseline):
    if a.verify is not None:
        waived = authorized_waivers(a.ledger, rows)['verify-ok']
        supplied = waivers(a.ledger)['verify-ok']
        selected = select(rows, a.verify) if a.verify else rows
        stale = [r.id for r in selected if not r.brk and not r.check.startswith('MANUAL:')
                 and r.id in supplied and r.id not in waived]
        if stale:
            print(f'STALE WAIVER {", ".join(stale)} — witness the revised test red (in a named '
                  'run: `--only <id>` while a stub makes its assertion fail), then replace its '
                  'verify-ok reason with a new test-first, seen red observation')
            return 1
        if SESSION is None:
            undo_a_killed_run()
        # the sweep costs a check per row per row, which on a slow check is most of the run,
        # so it is asked for rather than assumed; bare --blast means no budget, --blast N sets
        # one, N=0 sweeps nothing rather than everything, and --no-blast (-1) is explicit
        blast = a.blast is not None and a.blast != -1
        budget = max(0, a.blast or 0)
        ok = verify(rows, a.verify, a.timeout, blast=blast, budget=budget,
                    waived=waived, signatures=load_signatures(),
                    baseline_files=baseline['files'] if baseline else {},
                    baseline_exclusions=baseline.get('excluded') if baseline else None,
                    baseline_rules=baseline.get('ignore_rules') if baseline else None)
        print()
        if SESSION is not None and a.verify:
            print('PHASE OK — selected rows verified' if ok else 'PHASE NOT OK — selected rows unproven')
        else:
            print(f'DONE — the ledger passes and every break was caught' if ok else
                  'NOT DONE — the ledger is not proven')
        return 0 if ok else 1

    # `is not None`, not truthiness: `--only ''` names no row, and falling through to the
    # whole ledger turns a phase run into a `DONE` — the one verdict --only may never print
    chosen = select(rows, a.only) if a.only is not None else rows
    shipping = [r.id for r in chosen if r.deliverable]
    if shipping and baseline is None:
        raise Misuse(f'rows {", ".join(shipping)} name deliverables but no baseline is '
                     f'recorded — run --baseline first')

    results = report(chosen, load_signatures(), baseline['files'] if baseline else {}, a.timeout,
                     baseline_exclusions=baseline.get('excluded') if baseline else None,
                     baseline_rules=baseline.get('ignore_rules') if baseline else None)
    passed = sum(1 for s, _ in results if s == 'PASS')
    print()
    if a.only is not None:
        tail = f'({len(chosen)} of {len(rows)} in ledger)'
        if passed == len(chosen):
            print(f'PHASE OK — {passed} row(s) pass {tail}')
            return 0
        print(f'PHASE NOT OK — {summary(results)} {tail}')
        return 1
    if passed == len(chosen):
        # a run says what it measured, not only that it passed: every break row here is a
        # check nothing has ever shown able to fail, and a DONE that hides that is the
        # claim this script exists to refuse
        unproven = [r.id for r in chosen if r.brk and not r.check.startswith('MANUAL:')]
        tail = (f', 0 of {len(unproven)} break row(s) proven — run --verify'
                if unproven else '')
        verdict = 'MEASURED' if SESSION is not None else 'DONE'
        print(f'{verdict} — all {passed} check(s) pass{tail}')
        return 0
    print(f'NOT DONE — {summary(results)}')
    return 1


if __name__ == '__main__':
    sys.exit(main())
