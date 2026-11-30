#!/usr/bin/env python3
"""Self-checks for goalrun.py. Plain asserts, stdlib only: python3 test_goalrun.py"""
import contextlib, io, json, os, re, shutil, signal, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goalrun


def make_tree(tmp):
    """A minimal working tree with one real file — no git anywhere. `--verify` clones
    whatever is on disk, so nothing here needs version control to be meaningful."""
    open(os.path.join(tmp, 'old.txt'), 'w').write('old\n')


def ledger(tmp, text):
    """Write the ledger where the CLI looks for it; return its path."""
    d = os.path.join(tmp, goalrun.GOAL_DIR)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, 'ledger.tsv')
    open(path, 'w', encoding='utf-8').write(text)
    return path


def run_cli(cwd, *args, timeout=None):
    """`timeout` only where a hang is the very thing under test: a test that hangs reports
    nothing, so the run has to be cut short and read as a failure."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'goalrun.py')
    return subprocess.run([sys.executable, script, *args],
                          cwd=cwd, capture_output=True, text=True, timeout=timeout)


def expect_misuse(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except goalrun.Misuse:
        return
    raise AssertionError('expected Misuse')


def fake_runner(tmp, output, code=0):
    """A stand-in test runner: prints `output`, exits `code`. Lets the zero-tests-matched
    gate be tested without any real framework installed."""
    path = os.path.join(tmp, 'pytest')          # the name is what makes the command a runner
    open(path, 'w').write(f'#!/bin/sh\ncat <<\'GOALRUN_EOF\'\n{output}\nGOALRUN_EOF\nexit {code}\n')
    os.chmod(path, 0o755)
    return path


# ---- ledger loading ---------------------------------------------------------------

def test_load_reads_five_columns():
    with tempfile.TemporaryDirectory() as tmp:
        rows = goalrun.load(ledger(tmp,
            '# id\twhat\tcheck\tdeliverable\tbreak\n'
            'BUILD\tsuite passes\ttrue\t—\n'
            'DARK\ttoggle works\tnpm test\tsrc/theme/toggle.ts\trm src/theme/toggle.ts\textra\n'))
    assert len(rows) == 2, rows
    assert rows[0].deliverable == '' and rows[0].brk == ''
    assert rows[1].deliverable == 'src/theme/toggle.ts'
    assert rows[1].brk == 'rm src/theme/toggle.ts', 'sixth column is ignored, fifth is break'


def test_load_accepts_three_columns_and_dash_for_none():
    with tempfile.TemporaryDirectory() as tmp:
        rows = goalrun.load(ledger(tmp, 'ASK\tno open questions\ttrue\nB\tb\ttrue\t-\t-\n'))
    assert rows[0].deliverable == '' and rows[1].deliverable == '' and rows[1].brk == ''


def test_load_rejects_two_columns():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.load, ledger(tmp, 'BAD\tonly two fields\n'))


def test_load_rejects_empty_check():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.load, ledger(tmp, 'A\tsays nothing\t\t—\n'))
        assert run_cli(tmp).returncode == 2, '`sh -c ""` exits 0; it must never be a check'


def test_load_rejects_duplicate_id():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.load, ledger(tmp, 'A\tone\ttrue\nA\ttwo\tfalse\n'))


def test_load_tolerates_a_bom():
    with tempfile.TemporaryDirectory() as tmp:
        p = ledger(tmp, 'A\tok\ttrue\n')
        open(p, 'wb').write(b'\xef\xbb\xbfA\tok\ttrue\n')
        rows = goalrun.load(p)
    assert rows[0].id == 'A', rows


def test_missing_ledger_is_misuse():
    with tempfile.TemporaryDirectory() as tmp:
        assert run_cli(tmp).returncode == 2


def test_empty_ledger_is_misuse_not_done():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, '# header only\n')
        out = run_cli(tmp)
        assert out.returncode == 2 and 'DONE' not in out.stdout, out.stdout


# ---- the run lock -----------------------------------------------------------------

def _script():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'goalrun.py')


def _wait_for(path, seconds=20):
    deadline = time.time() + seconds
    while not os.path.exists(path) and time.time() < deadline:
        time.sleep(0.02)
    assert os.path.exists(path), f'{path} never appeared'


def test_a_second_run_refuses_to_race_the_first_and_names_the_holder():
    """Two runs building one tree produce reds that belong to neither. The refusal names the
    holder and when it started, so a user facing a forty-minute --verify can decide whether
    to wait or to kill it."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tslow\tsleep 3\t—	old.txt\n')
        first = subprocess.Popen([sys.executable, _script()], cwd=tmp,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _wait_for(os.path.join(tmp, goalrun.LOCK))
            out = run_cli(tmp, '--only', 'A')
            assert out.returncode == 2 and 'another goalrun' in out.stderr, out
            assert re.search(r'pid \d+ since \d\d:\d\d:\d\d', out.stderr), out.stderr
        finally:
            first.wait()
        assert run_cli(tmp, '--only', 'A').returncode == 0, 'lock not released at exit'


def test_a_killed_run_leaves_no_lock_to_wedge_the_next():
    """SIGKILL: no atexit, no finally, no drop_lock. The kernel drops an flock with its holder,
    so whatever the dead run left in the file is just bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tslow\tsleep 30\t—	old.txt\n')
        first = subprocess.Popen([sys.executable, _script()], cwd=tmp,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait_for(os.path.join(tmp, goalrun.LOCK))
        first.kill(); first.wait()
        ledger(tmp, 'A\tfast\ttrue\t—	old.txt\n')
        assert run_cli(tmp, '--only', 'A').returncode == 0
        for leftover in ('', 'not-a-pid\n', 'pid 999999 since 00:00:00\n'):
            open(os.path.join(tmp, goalrun.LOCK), 'w').write(leftover)
            assert run_cli(tmp, '--only', 'A').returncode == 0, f'wedged by {leftover!r}'


def test_an_unwritable_lock_directory_is_a_refusal_not_a_hang():
    if os.geteuid() == 0:
        return                                # root writes through 0555
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tfast\ttrue\t—	old.txt\n')
        held = os.path.join(tmp, os.path.dirname(goalrun.LOCK))
        os.chmod(held, 0o555)
        try:
            out = run_cli(tmp, '--only', 'A', timeout=30)
        finally:
            os.chmod(held, 0o755)
        assert out.returncode == 2 and 'run lock' in out.stderr, out


# ---- running checks ---------------------------------------------------------------

def test_check_passes_on_exit_zero():
    ok, note, _hung = goalrun.run_check('true')
    assert ok, note


def test_check_fails_on_nonzero_with_last_line():
    ok, note, _hung = goalrun.run_check('echo boom >&2; exit 1')
    assert not ok and 'boom' in note


def test_check_times_out_and_kills_the_group():
    t = time.time()
    ok, note, hung = goalrun.run_check('sleep 30', timeout=1)
    assert hung is True, 'a timeout is reported structurally, not by its wording'
    assert not ok and 'timed out after 1s' in note
    assert time.time() - t < 5


def test_background_child_does_not_hold_the_run_open():
    t = time.time()
    ok, _, _hung = goalrun.run_check('(sleep 5 &) ; exit 0')
    assert ok
    assert time.time() - t < 3, 'the pipe was held by the orphan; use a file, not communicate()'


def test_non_utf8_output_does_not_crash():
    ok, note, _hung = goalrun.run_check("printf '\\xff ok'")
    assert ok, note
    ok, note, _hung = goalrun.run_check("printf '\\xff'; exit 1")
    assert not ok
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, "A\tbytes\tprintf '\\xff ok'\n")
        out = run_cli(tmp)
        assert out.returncode == 0 and 'Traceback' not in out.stderr, out.stderr


def test_timeout_flag_reaches_the_check():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tslow\tsleep 30\n')
        t = time.time()
        out = run_cli(tmp, '--timeout', '1')
        assert out.returncode == 1 and 'timed out after 1s' in out.stdout, out.stdout
        assert time.time() - t < 5


def test_run_check_takes_a_cwd():
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'here.txt'), 'w').write('x\n')
        ok, _, _ = goalrun.run_check('test -f here.txt', cwd=tmp)
        assert ok
        ok, _, _ = goalrun.run_check('test -f here.txt')
        assert not ok, 'ran in the real process cwd, not the one passed in'


# ---- the zero-tests-matched gate ---------------------------------------------------

def test_a_check_whose_tests_were_all_skipped_is_not_a_pass():
    """`OK (skipped=1)` exits 0 and reads as PASS, having exercised nothing. A row whose only
    test is `@skip` measures exactly as much as a row whose filter matched nothing."""
    for text in ('Ran 1 test in 0.000s\n\nOK (skipped=1)\n',
                 'Ran 3 tests in 0.001s\n\nOK (skipped=3)\n',
                 '3 skipped in 0.12s\n'):
        assert goalrun._zero_tests_matched(text), text
    # a run where something actually passed is fine, skips and all
    for text in ('Ran 4 tests in 0.01s\n\nOK (skipped=1)\n', '2 passed, 1 skipped in 0.3s\n'):
        assert not goalrun._zero_tests_matched(text), text


def test_lint_flags_a_check_that_searches_text_instead_of_running_a_test():
    rows = [goalrun.Row('TAX', 'REQ-1 the base includes the inline note',
                        "grep -q 'AddedLine' src/tax.cs", '', 'x'),
            goalrun.Row('REAL', 'REQ-2 rounds half-up',
                        'python3 -m unittest -q tests.test_tax.TC_002', '', 'x')]
    problems = goalrun.lint(rows)
    assert any('rows TAX search text' in p for p in problems), problems
    assert not any('REAL' in p for p in problems), problems
    # a test runner whose command also greps its own output is still a test
    piped = [goalrun.Row('A', 'REQ-1 x', 'pytest -q tests/test_a.py | grep -q passed', '',
                         'x')]
    assert not any('search text' in p for p in goalrun.lint(piped)), goalrun.lint(piped)


def test_zero_tests_spellings_all_fail_the_check():
    with tempfile.TemporaryDirectory() as tmp:
        spellings = ('no tests ran', 'No test matches', 'collected 0 items',
                    '0 passing (2ms)', 'Test Run Successful.\nPassed: 0, Failed: 0')
        for text in spellings:
            script = fake_runner(tmp, text)
            ok, note, _ = goalrun.run_check(f'sh {script}')
            assert not ok and 'ran no test' in note, (text, note)


def test_a_check_that_is_not_a_runner_may_say_zero_tests_failed():
    """A lint or a script that reports `0 tests failed` is a pass; the gate judges only what a
    test runner printed, because that is the only output where "zero" means "nothing ran"."""
    ok, note, _ = goalrun.run_check('echo "lint ok, 0 tests failed"')
    assert ok, note


def test_a_runner_that_ran_tests_may_say_zero_failed_or_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        for text in ('12 tests, 0 tests failed', 'Ran 4 tests\n0 tests skipped\nOK',
                     'Tests: 0 skipped, 5 passed', '0 errors, 3 tests'):
            script = fake_runner(tmp, text)
            ok, note, _ = goalrun.run_check(f'sh {script}')
            assert ok, (text, note)


def test_a_runner_that_prints_nothing_is_not_a_pass():
    """`cd dir \\&\\& dotnet test ...` — the escape leaked into the ledger, `sh -c` ran `cd` with two
    stray arguments and exited 0, dotnet never ran, and eight rows read DONE. A runner that ran
    anything says so; silence is the command never reaching it."""
    with tempfile.TemporaryDirectory() as tmp:
        script = fake_runner(tmp, '')                       # named pytest, prints nothing
        ok, note, _ = goalrun.run_check(f'sh {script}')
        assert not ok and 'printed nothing' in note, note
        # the shape that caused it, end to end: exit 0, no output, no test
        ok, note, _ = goalrun.run_check(f'cd {tmp} \\&\\& pytest -q')
        assert not ok, note


def test_lint_names_a_row_with_escaped_and_and():
    rows = [goalrun.Row('A', 'REQ-1 x', 'cd src \\&\\& dotnet test --filter X', '', 'x'),
            goalrun.Row('B', 'REQ-2 y', "grep -E 'a\\|b' f.txt | pytest -q", '', 'x')]
    problems = goalrun.lint(rows)
    assert any('rows A contain' in p for p in problems), problems
    assert not any('B' in p and 'contain' in p for p in problems), 'a single \\| is grep alternation'


def test_zero_tests_gate_does_not_false_positive_on_a_normal_pass():
    with tempfile.TemporaryDirectory() as tmp:
        for text in ('42 tests, 0 failures', '15 passing (300ms)', 'Ran 10 tests OK',
                    'Tests: 0 failed, 12 passed'):
            script = fake_runner(tmp, text)
            ok, note, _ = goalrun.run_check(f'sh {script}')
            assert ok, (text, note)


def test_cli_row_fails_when_its_runner_matched_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        script = fake_runner(tmp, 'collected 0 items')
        ledger(tmp, f'A\tsuite passes\tsh {script}\n')
        out = run_cli(tmp)
        assert out.returncode == 1, out.stdout
        assert 'FAIL' in out.stdout and 'ran no test' in out.stdout, out.stdout


# ---- baseline & shipping, by content -----------------------------------------------

def test_baseline_records_the_whole_tree_before_any_ledger_exists():
    """Taken at step 1, before the ledger names anything — because the moment it must be
    taken is before the first edit, and the ledger does not exist yet then."""
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'src'))
        os.makedirs(os.path.join(tmp, 'obj'))
        open(os.path.join(tmp, 'src/a.txt'), 'w').write('v1\n')
        open(os.path.join(tmp, 'obj/out.bin'), 'w').write('build output\n')
        open(os.path.join(tmp, '.gitignore'), 'w').write('obj/\n')
        subprocess.run(['git', 'init', '-q'], cwd=tmp, check=True)
        out = run_cli(tmp, '--baseline')                 # no ledger anywhere
        assert out.returncode == 0, out
        data = json.load(open(os.path.join(tmp, goalrun.BASELINE)))
        assert 'src/a.txt' in data['files']
        assert 'obj/out.bin' not in data['files'], 'build output is not a deliverable'
        assert not any(k.startswith('.testcases') for k in data['files'])
        # a second one is refused: it would move every mark to now
        again = run_cli(tmp, '--baseline')
        assert again.returncode == 2 and 'already exists' in again.stderr, again
        assert run_cli(tmp, '--baseline', '--reset').returncode == 0
        assert run_cli(tmp, '--reset').returncode == 2, '--reset without --baseline is misuse'


def test_a_huge_file_is_marked_by_size_and_mtime_not_hashed():
    """A 300MB database dump under docs/ is not a deliverable, and reading it is most of the
    walk. Its mark is size+mtime; a rewrite still registers because the mtime moves."""
    with tempfile.TemporaryDirectory() as tmp:
        big = os.path.join(tmp, 'dump.mdb')
        with open(big, 'wb') as f:
            f.seek(goalrun.BIG_FILE + 1); f.write(b'x')      # sparse: no real 32MB written
        mark = goalrun._mark(big)
        assert mark.startswith('big:'), mark
        base = {'dump.mdb': mark}
        assert goalrun.not_shipped('dump.mdb', base, cwd=tmp) == 'unchanged since baseline'
        os.utime(big, (1, 1))
        assert goalrun.not_shipped('dump.mdb', base, cwd=tmp) == ''
        small = os.path.join(tmp, 'a.txt'); open(small, 'w').write('x\n')
        assert not goalrun._mark(small).startswith('big:')


def test_shipping_is_content_against_the_baseline():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'src'))
        path = os.path.join(tmp, 'src/a.txt')
        open(path, 'w').write('v1\n')
        base = {'src/a.txt': goalrun._digest(path)}
        assert goalrun.not_shipped('src/a.txt', base, cwd=tmp) == 'unchanged since baseline'
        os.utime(path, None)                              # touch moves mtime, not content
        assert goalrun.not_shipped('src/a.txt', base, cwd=tmp) == 'unchanged since baseline'
        open(path, 'w').write('v2\n')
        assert goalrun.not_shipped('src/a.txt', base, cwd=tmp) == ''
        assert goalrun.not_shipped('./src/a.txt', base, cwd=tmp) == '', 'normpath'


def test_a_file_the_baseline_never_saw_is_new_and_therefore_shipped():
    """The ledger is written after the baseline, so a deliverable can name a file that did
    not exist at step 1. Absent then, present now: that is this run's work."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'new.txt'), 'w').write('x\n')
        assert goalrun.not_shipped('new.txt', {}, cwd=tmp) == ''
        assert goalrun.not_shipped('missing.txt', {}, cwd=tmp) == 'does not exist'


def test_directory_deliverable_ships_when_anything_inside_it_changes():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, 'out')
        os.makedirs(d)
        open(os.path.join(d, 'a.txt'), 'w').write('1\n')
        base = {'out/a.txt': goalrun._digest(os.path.join(d, 'a.txt'))}
        assert goalrun.not_shipped('out', base, cwd=tmp) == 'unchanged since baseline'
        open(os.path.join(d, 'b.txt'), 'w').write('2\n')             # added
        assert goalrun.not_shipped('out', base, cwd=tmp) == ''
        os.remove(os.path.join(d, 'b.txt'))
        os.remove(os.path.join(d, 'a.txt'))                             # removed
        assert goalrun.not_shipped('out', base, cwd=tmp) == ''


def test_work_done_before_the_baseline_reads_unchanged_end_to_end():
    """The trap two pressure runs walked into: edit first, baseline second. The script cannot
    know the edit was this run's, so it says `unchanged` — and the fix is to take the baseline
    before touching anything, never to retake it after."""
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'src'))
        open(os.path.join(tmp, 'src/a.py'), 'w').write('done already\n')
        run_cli(tmp, '--baseline')
        ledger(tmp, 'A\tREQ-1\ttrue\tsrc/a.py\tsrc/a.py\n')
        out = run_cli(tmp)
        assert 'unchanged since baseline' in out.stdout, out.stdout


def test_deliverable_without_baseline_exits_before_any_check_runs():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'DARK\ttoggle\ttouch ran.marker\tsrc/toggle.ts\n')
        out = run_cli(tmp)
        assert out.returncode == 2, out.stdout
        assert 'DARK' in out.stderr and 'baseline' in out.stderr, out.stderr
        assert not os.path.exists(os.path.join(tmp, 'ran.marker')), 'no check may run first'


def test_baseline_rejects_an_argument():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\ttrue\n')
        out = run_cli(tmp, '--baseline', 'deadbeef')
        assert out.returncode == 2 and 'no argument' in out.stderr, out.stderr
        assert not os.path.exists(os.path.join(tmp, goalrun.BASELINE))


def test_passing_check_with_missing_deliverable_fails_that_row():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'DARK\ttoggle\ttrue\tsrc/toggle.ts\n')
        run_cli(tmp, '--baseline')
        out = run_cli(tmp)
        assert out.returncode == 1, out.stdout
        lines = [l for l in out.stdout.splitlines() if l.startswith('DARK')]
        assert len(lines) == 1 and 'FAIL' in lines[0], out.stdout
        assert 'deliverable not shipped: src/toggle.ts' in lines[0]
        assert 'does not exist' in lines[0]


def test_missing_deliverable_is_not_shipped():
    assert goalrun.not_shipped('ghost.txt', {'ghost.txt': 'deadbeef'}) == 'does not exist'


def test_deliverable_outside_the_repo_is_not_shipped():
    assert goalrun.not_shipped('/etc/hosts', {}) != ''
    assert goalrun.not_shipped('../x', {}) != ''
    assert goalrun.not_shipped('a/../../x', {}) != ''


def test_full_baseline_run_verify_flow_needs_no_git_anywhere():
    with tempfile.TemporaryDirectory() as tmp:
        assert not os.path.isdir(os.path.join(tmp, '.git'))
        open(os.path.join(tmp, 'src.py'), 'w').write('def f(): return 1\n')
        ledger(tmp, 'BUILD\tfunction still there\tgrep -q "def f" src.py\t—\t'
                    'src.py :: def f :: def g\n'
                    'SHIP\tartifact written\ttrue\tout.txt\t—\n')
        assert run_cli(tmp, '--baseline').returncode == 0
        open(os.path.join(tmp, 'out.txt'), 'w').write('built\n')
        out = run_cli(tmp)
        assert out.returncode == 0 and 'DONE' in out.stdout, out.stdout
        verified = run_cli(tmp, '--verify', 'BUILD')
        assert verified.returncode == 0 and 'VERIFIED BUILD' in verified.stdout, verified.stdout
        assert not os.path.isdir(os.path.join(tmp, '.git')), 'must not have needed git'
        assert open(os.path.join(tmp, 'src.py')).read() == 'def f(): return 1\n'


# ---- signatures -------------------------------------------------------------------

UX = goalrun.Row('UX', 'looks ok', 'MANUAL:tuananh', '', '')


def test_manual_without_signature_waits():
    status, note = goalrun.decide(UX, signatures={})
    assert status == 'WAIT' and 'awaiting tuananh' in note, (status, note)


def test_sign_then_pass():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, 'signoff.tsv')
        goalrun.sign([UX], 'UX', 'tuananh', 'viewed 3 surfaces', path=p, today='2026-09-18')
        sigs = goalrun.load_signatures(p)
    status, note = goalrun.decide(UX, sigs)
    assert status == 'PASS', note
    assert 'signed by tuananh on 2026-09-18 — viewed 3 surfaces' in note


def test_changing_the_wording_voids_the_signature():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, 'signoff.tsv')
        goalrun.sign([UX], 'UX', 'tuananh', 'ok', path=p)
        sigs = goalrun.load_signatures(p)
    reworded = UX._replace(what='looks ok on mobile too')
    status, note = goalrun.decide(reworded, sigs)
    assert status == 'WAIT' and 'older wording' in note, (status, note)


def test_sign_refuses_empty_signer():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.sign, [UX], 'UX', '  ', 'note', path=os.path.join(tmp, 's.tsv'))


def test_sign_refuses_non_owner():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'UX\tlooks ok\tMANUAL:tuananh\n')
        out = run_cli(tmp, '--sign', 'UX', '--who', 'bob')
        assert out.returncode == 2
        assert 'UX is owned by tuananh; --who bob cannot sign it' in out.stderr, out.stderr
        assert not os.path.exists(os.path.join(tmp, goalrun.SIGNOFF))


def test_sign_refuses_non_manual_and_unknown_rows():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tok\ttrue\n')
        assert run_cli(tmp, '--sign', 'A', '--who', 'x').returncode == 2
        assert run_cli(tmp, '--sign', 'NOPE', '--who', 'x').returncode == 2
        assert run_cli(tmp, '--sign', 'A').returncode == 2, '--sign needs --who'


def test_note_cannot_forge_a_second_signature():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'UX\tlooks ok\tMANUAL:tuananh\nSEC\tsecure\tMANUAL:tuananh\n')
        forged = 'fine\nSEC\ttuananh\t2026-01-01\t' + goalrun.what_hash('secure') + '\tpwned'
        assert run_cli(tmp, '--sign', 'UX', '--who', 'tuananh', '--note', forged).returncode == 0
        sigs = goalrun.load_signatures(os.path.join(tmp, goalrun.SIGNOFF))
        assert 'SEC' not in sigs, sigs
        assert '\n' not in sigs['UX']['note'] and '\t' not in sigs['UX']['note']
        out = run_cli(tmp)
        assert out.returncode == 1 and 'waiting on tuananh (SEC)' in out.stdout, out.stdout


def test_cli_sign_turns_a_manual_row_green():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'UX\tlooks ok\tMANUAL:tuananh\n')
        assert run_cli(tmp).returncode == 1
        assert run_cli(tmp, '--sign', 'UX', '--who', ' tuananh ', '--note', 'ok').returncode == 0
        out = run_cli(tmp)
        assert out.returncode == 0 and 'DONE' in out.stdout, out.stdout


# ---- verdict and summary ----------------------------------------------------------

def test_summary_separates_failing_from_waiting():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'DARK\ttoggle\tfalse\nUX\tlooks ok\tMANUAL:tuananh\nOK\tfine\ttrue\n')
        out = run_cli(tmp)
        assert out.returncode == 1
        assert 'NOT DONE — 1 failing (DARK), 1 waiting on tuananh (UX)' in out.stdout, out.stdout


def test_only_waiting_rows_is_still_not_done():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'UX\tlooks ok\tMANUAL:tuananh\nOK\tfine\ttrue\n')
        out = run_cli(tmp)
        assert out.returncode == 1
        assert 'NOT DONE — 1 waiting on tuananh (UX)' in out.stdout, out.stdout
        assert 'failing' not in out.stdout


def test_manual_like_check_is_a_shell_command_not_a_manual_row():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tok\tMANUALIZE thing\n')
        out = run_cli(tmp)
        assert out.returncode == 1, out.stdout
        assert 'FAIL' in out.stdout and 'WAIT' not in out.stdout, out.stdout


def test_only_empty_selection_is_misuse():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tok\ttrue\n')
        out = run_cli(tmp, '--only', ',')
        assert out.returncode == 2 and 'no row ids given' in out.stderr, out.stderr
        assert run_cli(tmp, '--verify', ',').returncode == 2


def test_ctrl_c_kills_the_running_check():
    with tempfile.TemporaryDirectory() as tmp:
        # a marker unique to this run: `pgrep -f 'sleep 30'` matched any sleep on the machine,
        # so an unrelated process made the test fail and read like a leaked check
        mark = f'goalrun-ctrlc-{os.getpid()}-{int(time.time())}'
        ledger(tmp, f'A\tslow\tsleep 30 # {mark}\n')
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'goalrun.py')
        p = subprocess.Popen([sys.executable, script], cwd=tmp,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        time.sleep(1.0)
        os.kill(p.pid, signal.SIGINT)
        p.wait(timeout=10)
        time.sleep(0.5)
        r = subprocess.run(['pgrep', '-f', mark], capture_output=True)
        assert r.returncode != 0, 'the check outlived Ctrl-C'


def test_a_row_whose_own_check_hangs_under_the_break_is_not_verified():
    """A hang is not a red. Counting it as proof is the fake green this flag exists to kill —
    and the sweep already calls the same event `stuck` when it happens to a sibling."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        # passes at once while the file is there, hangs once the break removes it
        ledger(tmp, 'A\thangs\ttest -f old.txt || sleep 30\t—	old.txt\n')
        out = run_cli(tmp, '--verify', '--timeout', '1')
        assert out.returncode == 1, out.stdout
        assert 'STUCK A' in out.stdout and 'VERIFIED' not in out.stdout, out.stdout


def test_a_check_whose_output_says_timed_out_is_still_a_red_sibling():
    """`curl: (28) Connection timed out` is a failing check, not a hung one; classifying it by
    wording would silently downgrade a BLAST finding."""
    row = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    sib = goalrun.Row('SIB', 'y', 'echo "connection timed out."; exit 1', 'src/y.py', '')
    same, crossed, stuck, _, _ = goalrun.blast_radius(row, [row, sib], 5)
    assert crossed == ['SIB'] and stuck == [], (crossed, stuck)


def test_only_unknown_id_is_misuse():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'EVEN\tok\ttrue\n')
        out = run_cli(tmp, '--only', 'EVN,EVEN')
        assert out.returncode == 2 and 'EVN' in out.stderr, out


def test_only_subset_never_says_done():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'GOOD\tpasses\ttrue\nBAD\tfails\tfalse\nC\tc\ttrue\nD\td\ttrue\n')
        ok = run_cli(tmp, '--only', 'GOOD,C')
        assert ok.returncode == 0 and 'DONE' not in ok.stdout, ok.stdout
        assert 'PHASE OK — 2 row(s) pass (2 of 4 in ledger)' in ok.stdout, ok.stdout
        bad = run_cli(tmp, '--only', 'BAD')
        assert bad.returncode == 1 and 'PHASE NOT OK — 1 failing (BAD)' in bad.stdout, bad.stdout


def test_modes_are_mutually_exclusive():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tok\ttrue\n')
        assert run_cli(tmp, '--baseline', 'x', '--only', 'A').returncode == 2
        assert run_cli(tmp, '--lint-ledger', '--verify').returncode == 2
        assert run_cli(tmp, '--who', 'x').returncode == 2, '--who without --sign'


# ---- --verify: the tree is cloned, never mutated -----------------------------------

def test_verify_never_touches_the_real_tree_for_a_deleting_break():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\told is old\tgrep -q old old.txt\t—	old.txt\n'
                    'B\tno break\ttrue\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0, out
        assert 'VERIFIED A' in out.stdout and 'skip B — no break column' in out.stdout, out.stdout
        assert open(os.path.join(tmp, 'old.txt')).read() == 'old\n', \
            'the break deleted the file and it was not put back'


def test_a_break_may_not_reach_outside_the_tree():
    """An edit is made in your working tree, so the one thing it must never name is a path
    that leaves it."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\ttrue\t—\t../outside.txt :: a :: b\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'outside the tree' in out.stdout, out.stdout


def test_verify_needs_no_clean_tree_uncommitted_work_is_safe_by_construction():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        open(os.path.join(tmp, 'old.txt'), 'a').write('uncommitted work in progress\n')
        before = open(os.path.join(tmp, 'old.txt')).read()
        ledger(tmp, 'A\tgreps for old\tgrep -q old old.txt\t—	old.txt :: old :: new\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout
        assert open(os.path.join(tmp, 'old.txt')).read() == before, \
            'the uncommitted edit must survive --verify byte-for-byte'


def test_verify_flags_a_hollow_check():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tfake\ttrue\t—	old.txt :: old :: new\n'
                    'B\treal\tgrep -q old old.txt\t—	old.txt :: old :: x\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out
        assert 'HOLLOW A' in out.stdout and 'VERIFIED B' in out.stdout, out.stdout
        assert run_cli(tmp, '--verify', 'B').returncode == 0
        assert run_cli(tmp, '--verify', 'NOPE').returncode == 2


def test_verify_sees_a_same_size_break_python_cached_in_the_same_second():
    """Bytecode caches key on source mtime in whole seconds and size. A planted break
    of the same length, written in the second the measurement compiled it, reads as
    unchanged and the old body runs."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'app.py'), 'w').write('def ready():\n    return 1\n')
        open(os.path.join(tmp, 'test_app.py'), 'w').write(
            'import unittest, app\n'
            'class T(unittest.TestCase):\n'
            '    def test_ready(self):\n'
            '        self.assertEqual(app.ready(), 1)\n')
        ledger(tmp, f'A\tready is 1\t{sys.executable} -m unittest -q test_app\t—\t'
                    'app.py :: return 1 :: return 0\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout
        assert not os.path.exists(os.path.join(tmp, '__pycache__')), \
            'checks must not leave bytecode that can outlive a restored source'


def test_checks_share_a_bytecode_cache_until_a_break_changes_source():
    """Recompiling every module for every check made a sweep pay a full compile per check;
    only a planted or restored break needs a fresh cache."""
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as notes:
        make_tree(tmp)
        seen = os.path.join(notes, 'seen.txt')
        record = f'echo "$PYTHONPYCACHEPREFIX" >> {seen}'
        ledger(tmp, f'A\tfirst\t{record}; grep -q old old.txt\t—\told.txt :: old :: new\n'
                    f'B\tsecond\t{record}; grep -q old old.txt\t—\t—\n')
        out = run_cli(tmp, '--verify', '--no-blast')
        prefixes = open(seen).read().split()
        # the measurement of A and B, then A twice under its break: a red must repeat
        assert len(prefixes) == 2 + goalrun.MUTATION_RUNS, (prefixes, out.stdout)
        assert prefixes[0] == prefixes[1], 'checks on unchanged source should share one cache'
        assert prefixes[2] != prefixes[0], 'a planted break must not reuse the earlier cache'
        assert prefixes[2] == prefixes[3], 'repeats under one planted break share its cache'
        assert not any(os.path.exists(p) for p in prefixes), 'caches are removed'


def test_verify_restores_the_break_when_the_undo_journal_cannot_be_written():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        # an id shaped like a path cannot become a journal file, and the tree is
        # already planted when that surfaces — the restore must still run
        ledger(tmp, 'AUTH/LOGIN\tsign-in works\tgrep -q old old.txt\t—	old.txt :: old :: broken\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 2, out
        assert open(os.path.join(tmp, 'old.txt')).read() == 'old\n', \
            'a break whose journal cannot be written must not stay planted in the tree'


def test_break_editing_an_unrelated_file_is_still_hollow_in_the_clone():
    """The check never reads the file the break edits. If the row still went red, the
    mutation would have to have leaked out of the clone some other way than the check
    actually running against it — this is the property that pins the clone is real."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        open(os.path.join(tmp, 'unrelated.txt'), 'w').write('untouched\n')
        ledger(tmp, 'A\talways passes\ttrue\t—	unrelated.txt :: untouched :: mutated\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'HOLLOW A' in out.stdout, out.stdout
        assert open(os.path.join(tmp, 'unrelated.txt')).read() == 'untouched\n'


def test_verify_clones_the_ledger_directory_too():
    """A check may itself live under .testcases/ — `--verify` has to clone that directory
    along with everything else for such a check to even run, and never touch the real copy."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        chk = os.path.join(tmp, goalrun.GOAL_DIR, 'chk.sh')
        os.makedirs(os.path.dirname(chk), exist_ok=True)
        open(chk, 'w').write('grep -q old old.txt\n')
        ledger(tmp, 'A\told is old\tsh .testcases/goalrun/chk.sh\t—	old.txt\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout
        assert open(chk).read() == 'grep -q old old.txt\n', 'the real check script was touched'


def test_verify_reports_a_break_that_itself_fails():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tok\ttest -f old.txt\t—\trm no-such-file\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1
        assert 'BREAK FAILED A' in out.stdout, out.stdout
        assert 'HOLLOW' not in out.stdout, 'a broken break is not evidence the check is hollow'
        assert os.path.exists(os.path.join(tmp, 'old.txt')), 'real tree untouched'


def test_a_break_that_finds_nothing_to_change_is_break_failed_before_the_check_runs():
    """A break naming text the file does not hold plants no defect, and a check that passes
    afterwards has been run against untouched code. Because the script makes the edit itself,
    it knows that before spending a check on it — and a second occurrence is the same problem:
    which of the two the requirement means is not written down anywhere."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        open(os.path.join(tmp, 'twice.txt'), 'w').write('old\nold\n')
        ledger(tmp, 'A\told is old\tgrep -q old old.txt\t—\told.txt :: ancient :: new\n'
                    'B\ttwice\tgrep -q old twice.txt\t—\ttwice.txt :: old :: new\n'
                    'C\tgone\ttrue\t—\tno/such.txt :: a :: b\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out.stdout
        assert "does not contain 'ancient'" in out.stdout, out.stdout
        assert "contains 'old' 2 times" in out.stdout, out.stdout
        assert 'no/such.txt is not a file here' in out.stdout, out.stdout
        assert out.stdout.count('BREAK FAILED') == 3, out.stdout


# ---- --lint-ledger ----------------------------------------------------------------

def test_lint_empty_ledger():
    assert goalrun.lint([]) != []


def test_lint_catches_unowned_manual():
    problems = goalrun.lint([goalrun.Row('UX', 'looks ok', 'MANUAL:', '', '')])
    assert any('owner' in p for p in problems)


def test_load_rejects_manual_row_naming_a_deliverable():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.load, ledger(tmp, 'UX\tlooks ok\tMANUAL:t\tsrc/x\n'))
        out = run_cli(tmp, '--lint-ledger')
        assert out.returncode == 2 and 'not both' in out.stderr, out.stderr


def test_load_rejects_manual_without_colon():
    with tempfile.TemporaryDirectory() as tmp:
        expect_misuse(goalrun.load, ledger(tmp, 'UX\tlooks ok\tMANUAL\n'))
        assert 'owner' in run_cli(tmp).stderr


def test_lint_warns_when_mostly_manual_but_allows_one():
    r = lambda i, c: goalrun.Row(i, 'x', c, '', '' if c.startswith('MANUAL:') else 'x')
    assert any('30%' in p for p in goalrun.lint([r('A', 'MANUAL:me'), r('B', 'MANUAL:me'),
                                                 r('C', 'npm test')]))
    assert goalrun.lint([r('A', 'npm test'), r('B', 'npm run lint'), r('UX', 'MANUAL:t')]) == []


def test_lint_deliverables_need_a_baseline():
    row = goalrun.Row('DARK', 'x', 'npm test', 'src/t.ts', 'src/t.ts')
    assert any('baseline' in p for p in goalrun.lint([row], has_baseline=False))
    assert goalrun.lint([row], has_baseline=True) == []


def test_lint_flags_a_row_that_can_never_go_red():
    """A missing break is the cheapest way to fake a green ledger — lint has to say so."""
    rows = [goalrun.Row('A', 'suite passes', 'true', '', ''),
            goalrun.Row('UX', 'looks ok', 'MANUAL:t', '', '')]
    problems = goalrun.lint(rows)
    assert any('no break' in p and 'A' in p for p in problems), problems
    assert any('test-first' in p for p in problems), 'legitimate waiver reason not named'
    assert not any('UX' in p for p in problems), 'a MANUAL row has nothing to break'


def test_lint_honours_a_verify_ok_waiver():
    rows = [goalrun.Row('A', 'suite passes', 'pytest -q', '', '')]
    waived = {'verify-ok': {'A': 'smoke row'}, 'no-row-ok': {}}
    assert goalrun.lint(rows, waived=waived) == []


def test_waivers_need_a_reason():
    with tempfile.TemporaryDirectory() as tmp:
        path = ledger(tmp, '# verify-ok: A\n# verify-ok: B — measured upstream\n'
                           '# no-row-ok: REQ-1 — out of scope\nA\tx\ttrue\n')
        w = goalrun.waivers(path)
        assert w['verify-ok'] == {'B': 'measured upstream'}, w
        assert w['no-row-ok'] == {'REQ-1': 'out of scope'}, w


def test_a_reasonless_waiver_cannot_eat_its_own_id():
    """`# verify-ok: REQ-A-001` must not parse as id REQ-A with reason 001 — that waives
    a different row than the one written, and waives it without a reason at all."""
    with tempfile.TemporaryDirectory() as tmp:
        path = ledger(tmp, '# verify-ok: REQ-A-001\n'
                           '# verify-ok: REQ-A-010 - \n'
                           '# no-row-ok: REQ-B-002 — ships from the docs repo\n'
                           'A\tx\tpytest -q\n')
        w = goalrun.waivers(path)
        assert w['verify-ok'] == {}, w
        assert w['no-row-ok'] == {'REQ-B-002': 'ships from the docs repo'}, w
        rows = [goalrun.Row('REQ-A-1', 'x', 'pytest -q', '', ''),
                goalrun.Row('REQ-A-10', 'y', 'pytest -q', '', '')]
        assert len(goalrun.lint(rows, waived=w)) == 1, 'neither row is waived'


def test_an_empty_requirements_file_is_misuse():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\ttrue\t\tx\n')
        open(os.path.join(tmp, 'reqs.txt'), 'w').write('# only a comment\n\n')
        out = run_cli(tmp, '--lint-ledger', '--requirements', 'reqs.txt')
        assert out.returncode == 2 and 'no requirement ids' in out.stderr, out.stderr


def test_lint_says_when_coverage_was_not_checked():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\tpytest -q\t\tx\n')
        out = run_cli(tmp, '--lint-ledger')
        assert out.returncode == 0 and 'coverage not checked' in out.stdout, out.stdout


def test_blast_separates_shared_deliverables_from_crossed_ones():
    """Two rows shipping one file go red together on purpose; a row shipping something else
    going red means its check cannot tell this defect from its own."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'a.txt'), 'w').write('a\n')
        open(os.path.join(tmp, 'b.txt'), 'w').write('b\n')
        # SIB ships a.txt like A does; WIDE greps both files, so it reddens on A's break too
        ledger(tmp, 'A\tx\ttest -f a.txt\ta.txt	a.txt\n'
                    'SIB\ty\tgrep -q a a.txt\ta.txt\t—\n'
                    'WIDE\tz\tcat a.txt b.txt\tb.txt\t—\n')
        out = run_cli(tmp, '--verify', 'A', '--blast')
        assert 'shared A — SIB' in out.stdout, out.stdout
        assert 'BLAST A' in out.stdout and 'WIDE' in out.stdout, out.stdout
        assert out.returncode == 1, out.stdout
        # a row waived from needing a break is undiscriminating on purpose: not its fault
        ledger(tmp, '# verify-ok: WIDE — reads every file; it reddens on any defect\n'
                    'A\tx\ttest -f a.txt\ta.txt	a.txt\n'
                    'WIDE\tz\tcat a.txt b.txt\tb.txt\t—\n')
        quiet = run_cli(tmp, '--verify', 'A', '--blast')
        assert 'BLAST' not in quiet.stdout and quiet.returncode == 0, quiet.stdout


def test_blast_normalises_the_deliverable_before_comparing():
    """`./src/x` and `src/x` are one file; comparing raw strings flips shared into BLAST."""
    a = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    b = goalrun.Row('B', 'y', 'false', './src/x.py', '')
    c = goalrun.Row('C', 'z', 'exit 1', 'src/other.py', '')
    same, crossed, stuck, swept, _ = goalrun.blast_radius(a, [a, b, c], 5)
    assert same == ['B'] and crossed == ['C'] and stuck == [], (same, crossed, stuck)
    assert swept == 2, swept


def test_blast_separates_a_hung_check_from_a_confused_one():
    slow = goalrun.Row('SLOW', 'y', 'sleep 5', 'src/other.py', '')
    row = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    same, crossed, stuck, _, _ = goalrun.blast_radius(row, [row, slow], 1)
    assert stuck == ['SLOW'] and crossed == [] and same == [], (same, crossed, stuck)


def test_blast_runs_one_identical_check_once():
    """Rows sharing a command share its result — the pathological ledger is also the
    expensive one, so the sweep must not pay for it twice."""
    row = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    twins = [goalrun.Row(i, 'y', 'sleep 0.4; false', 'src/y.py', '') for i in ('B', 'C', 'D')]
    start = time.time()
    same, crossed, stuck, swept, _ = goalrun.blast_radius(row, [row] + twins, 5)
    assert swept == 1, swept
    assert crossed == ['B', 'C', 'D'], crossed
    assert time.time() - start < 1.2, 'the shared command ran more than once'


def test_lint_flags_a_waiver_pointing_at_nothing():
    rows = [goalrun.Row('A', 'REQ-1 x', 'true', '', 'x')]
    waived = {'verify-ok': {'GONE': 'stale'}, 'no-row-ok': {'REQ-9': 'stale'}}
    problems = goalrun.lint(rows, waived=waived, requirements=['REQ-1'])
    assert any('verify-ok: GONE' in p for p in problems), problems
    assert any('no-row-ok: REQ-9' in p for p in problems), problems
    # without a requirement list there is nothing to check coverage waivers against
    assert not any('REQ-9' in p for p in goalrun.lint(rows, waived=waived))


def test_lint_refuses_a_ledger_that_waives_most_of_the_list():
    rows = [goalrun.Row('A', 'REQ-1 x', 'pytest -q', '', 'x')]
    reqs = [f'REQ-{n}' for n in range(1, 11)]
    # nine ids waived one by one, each with its own reason — the shape that passed before
    waived = {'verify-ok': {}, 'no-row-ok': {r: f'reason {r}' for r in reqs[1:]}}
    problems = goalrun.lint(rows, waived=waived, requirements=reqs)
    assert any('9 of 10 requirements are waived' in p for p in problems), problems
    # a third of the list is still a gate
    ok = {'verify-ok': {}, 'no-row-ok': {r: 'ships elsewhere' for r in reqs[:2]}}
    rows = [goalrun.Row(r, f'{r} holds', 'pytest -q', '', 'x') for r in reqs[2:]]
    assert not goalrun.lint(rows, waived=ok, requirements=reqs), goalrun.lint(
        rows, waived=ok, requirements=reqs)


def test_lint_prints_the_coverage_ratio():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, '# no-row-ok: REQ-2 — ships in the other repo\n'
                    'A\tREQ-1 holds\ttrue\t—	old.txt\n')
        open(os.path.join(tmp, 'reqs.txt'), 'w').write('REQ-1\nREQ-2\n')
        out = run_cli(tmp, '--lint-ledger', '--requirements', 'reqs.txt')
        assert 'coverage: 2 requirement(s) · 1 carried by rows · 1 waived (50%)' in out.stdout, \
            out.stdout
        # a requirement no row names is a gap, not carried
        open(os.path.join(tmp, 'reqs.txt'), 'w').write('REQ-1\nREQ-2\nREQ-3\n')
        out = run_cli(tmp, '--lint-ledger', '--requirements', 'reqs.txt')
        assert 'coverage: 3 requirement(s) · 1 carried by rows · 1 waived (33%)' in out.stdout, \
            out.stdout


def test_requirements_file_rejects_a_line_that_is_not_an_id():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'reqs.txt')
        open(path, 'w').write('REQ-A-001: fine\n1. pasted from the spec\n')
        expect_misuse(goalrun.read_requirements, path)


def test_a_sibling_starved_by_the_deadline_is_unswept_not_stuck():
    """A slow check the sweep ran out of time for has not hung — filing it as `stuck` would
    turn a real BLAST into a footnote and let verify exit 0."""
    row = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    slow_red = goalrun.Row('SLOW-RED', 'y', 'sleep 3; exit 1', 'src/y.py', '')
    same, crossed, stuck, swept, unswept = goalrun.blast_radius(
        row, [row, slow_red], 60, allowance=1)
    assert unswept == ['SLOW-RED'], unswept
    assert stuck == [] and crossed == [] and swept == 0, (stuck, crossed, swept)


def test_the_allowance_bounds_the_whole_sweep_not_each_check():
    """Distinct slow commands inside one sweep must not each get the full budget."""
    row = goalrun.Row('A', 'x', 'true', 'src/x.py', 'src/x.py')
    slow = [goalrun.Row(f'S{i}', 'y', f'sleep 4; exit {i}', 'src/y.py', '') for i in range(1, 4)]
    began = time.monotonic()
    *_, unswept = goalrun.blast_radius(row, [row] + slow, 60, allowance=2)
    assert time.monotonic() - began < 6, 'one sweep spent more than the whole budget'
    assert len(unswept) >= 2, unswept


def test_the_budget_is_spent_on_sweeping_not_on_the_rows_own_checks():
    """A row's break and check are the proof, not the sweep. Charging them to the sweep's
    budget stopped it before it had run a single sibling."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        # slow breaks, fast checks: the sweep itself needs almost no time. Both ship the same
        # file, so under the other's break they are expected `shared` collateral, not BLAST
        ledger(tmp, 'A\tx\ttest -f old.txt\told.txt	old.txt\n'
                    'B\ty\ttest -f old.txt\told.txt	old.txt\n')
        out = run_cli(tmp, '--verify', '--blast', '3')
        assert 'SWEEP STOPPED' not in out.stdout, out.stdout
        assert out.returncode == 0, out.stdout


def test_sweep_stopped_names_the_rows_it_could_not_finish():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\ttest -f old.txt\t—	old.txt\n'
                    'B\ty\tsleep 4; test -f old.txt\t—\t—\n')
        here = os.getcwd()
        os.chdir(tmp)
        try:
            rows = goalrun.load(os.path.join(tmp, goalrun.GOAL_DIR, 'ledger.tsv'))
            import contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = goalrun.verify(rows, '', 60, blast=True, budget=1)
        finally:
            os.chdir(here)
        out = buf.getvalue()
        assert ok is False, out
        assert 'SWEEP STOPPED' in out and 'the sweeps for A are incomplete' in out, out


def test_a_row_already_red_is_not_verified_and_is_kept_out_of_the_sweep():
    """An honest row for unbuilt work is red before anything is planted. Its break proves
    nothing, and letting it into the sweep makes every other row report BLAST."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'GOOD\tx\ttest -f old.txt\t—	old.txt\n'
                    'UNBUILT\ty\ttest -f src/cli.py\t—	src/cli.py\n')
        out = run_cli(tmp, '--verify')
        assert 'UNBUILT  FAIL' in out.stdout, 'the table --verify prints is the run\'s own'
        assert 'ALREADY RED UNBUILT' in out.stdout, out.stdout
        assert 'VERIFIED GOOD' in out.stdout, out.stdout
        assert 'BLAST' not in out.stdout, 'a row red for its own reasons is not collateral'
        assert out.returncode == 1, out.stdout


def test_a_check_that_litters_litters_where_a_run_would():
    """The table half of --verify is the ordinary run, so a check that writes an artifact
    writes it where every other run of that check already did. Only the break half is
    isolated, and that is the half that matters: the mutation never reaches the tree."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\ttouch junk.junk && test -f old.txt\t—	old.txt\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout + out.stderr
        assert os.path.exists(os.path.join(tmp, 'old.txt')), 'the break escaped the clone'


def test_verify_works_in_a_directory_with_nothing_tracked_at_all():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\ttrue\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'NOTHING VERIFIED' in out.stdout, out.stdout + out.stderr


def test_requirements_file_rejects_two_ids_before_a_colon():
    """`REQ-A-001 REQ-A-002: shared description` escaped the no-colon guard and silently
    dropped the second id — the exact blind spot the gate exists to close."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'reqs.txt')
        open(path, 'w').write('REQ-A-001 REQ-A-002: shared description\n')
        expect_misuse(goalrun.read_requirements, path)


def test_lint_flags_a_verify_ok_on_a_row_that_has_a_break():
    """A verify-ok on a row that carries a break silently removes it from every sweep —
    the waiver turns off the detector."""
    rows = [goalrun.Row('A', 'x', 'true', '', 'x')]
    waived = {'verify-ok': {'A': 'why'}, 'no-row-ok': {}}
    assert any('has a break' in p for p in goalrun.lint(rows, waived=waived))


def test_lint_flags_a_verify_ok_on_a_manual_row():
    rows = [goalrun.Row('UX', 'looks ok', 'MANUAL:t', '', ''),
            goalrun.Row('A', 'x', 'true', '', 'x')]
    waived = {'verify-ok': {'UX': 'no break needed'}, 'no-row-ok': {}}
    assert any('MANUAL row' in p and 'UX' in p for p in goalrun.lint(rows, waived=waived))


def test_requirements_file_rejects_two_ids_on_one_line():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'reqs.txt')
        open(path, 'w').write('REQ-A-001 REQ-A-002\n')
        expect_misuse(goalrun.read_requirements, path)
        open(path, 'w').write('REQ-A-001: one id, then a description\n')
        assert goalrun.read_requirements(path) == ['REQ-A-001']


def test_blast_takes_a_budget_in_seconds():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\ttest -f old.txt\t—	old.txt\n'
                    'B\ty\tsleep 4; test -f old.txt\t—	old.txt\n')
        tight = run_cli(tmp, '--verify', '--blast', '1')
        assert 'SWEEP STOPPED' in tight.stdout and tight.returncode == 1, tight.stdout
        assert run_cli(tmp, '--blast', '30').returncode == 2, 'still needs --verify'


def test_the_sweep_stops_on_its_budget_and_says_so():
    """An O(rows²) sweep on a slow suite can run for hours; silence there would be the same
    lie as a proof that never ran."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        rows = [goalrun.Row(f'R{i}', 'x', f'sleep 0.3; grep -q old old.txt && : {i}', '',
                            f'old.txt :: old :: broken{i}') for i in range(4)]
        here = os.getcwd()
        os.chdir(tmp)
        try:
            ok = goalrun.verify(rows, '', 5, blast=True, budget=0.2)
        finally:
            os.chdir(here)
        assert ok is False, 'a partly-swept proof is not a pass'


def test_an_empty_only_is_misuse_not_a_whole_ledger_done():
    """`--only` may never print `DONE` — that is the whole point of a phase run. An empty
    selection falling through to the whole ledger printed exactly that."""
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tone\ttrue\t—\tfalse\nB\ttwo\ttrue\t—\tfalse\n')
        out = run_cli(tmp, '--only', '')
        assert out.returncode == 2, out.stdout + out.stderr
        assert 'DONE' not in out.stdout, out.stdout
        assert 'no row ids given' in out.stderr, out.stderr


def test_blast_zero_is_a_zero_second_budget_not_an_unlimited_one():
    """`--blast 0` reads as the smallest budget, so it must not mean the largest. The sweep
    is the part that runs for hours; a flag that silently removes its bound is the one
    mistake the budget exists to prevent."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'a.txt'), 'w').write('a\n')
        open(os.path.join(tmp, 'b.txt'), 'w').write('b\n')
        ledger(tmp, 'A\tx\tcat a.txt b.txt\ta.txt	a.txt\n'
                    'B\ty\tcat a.txt b.txt\tb.txt	b.txt\n')
        zero = run_cli(tmp, '--verify', '--blast', '0')
        assert 'SWEEP STOPPED' in zero.stdout and zero.returncode == 1, zero.stdout
        # ...while bare --blast still means no bound at all, and finds what the sweep is for
        bare = run_cli(tmp, '--verify', '--blast')
        assert 'BLAST' in bare.stdout and 'SWEEP STOPPED' not in bare.stdout, bare.stdout


def test_the_sweep_is_asked_for_and_says_its_price_when_it_is_not():
    """The sweep costs a check per row per row, which on a slow check is most of the run, so
    it is opt-in — and a skipped sweep names the blind spot and what closing it would cost,
    rather than passing over it in silence."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'a.txt'), 'w').write('a\n')
        open(os.path.join(tmp, 'b.txt'), 'w').write('b\n')
        ledger(tmp, 'A\tx\tcat a.txt b.txt\ta.txt	a.txt\n'
                    'B\ty\tcat a.txt b.txt\tb.txt	b.txt\n')
        quiet = run_cli(tmp, '--verify')
        assert 'BLAST' not in quiet.stdout and quiet.returncode == 0, quiet.stdout
        assert 'sweep skipped' in quiet.stdout and '`--blast` sweeps for them' in quiet.stdout
        asked = run_cli(tmp, '--verify', '--blast')
        assert 'BLAST' in asked.stdout and asked.returncode == 1, asked.stdout
        off = run_cli(tmp, '--verify', '--no-blast')
        assert 'BLAST' not in off.stdout and off.returncode == 0, off.stdout
        assert 'BLAST' in run_cli(tmp, '--verify', 'A', '--blast').stdout, 'asked for on a subset too'
        assert run_cli(tmp, '--no-blast').returncode == 2
        assert run_cli(tmp, '--blast').returncode == 2


def test_verify_says_the_selection_ran_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\ttrue\nB\ty\ttrue\t	old.txt\n')
        out = run_cli(tmp, '--verify', 'A')
        assert out.returncode == 1 and 'no row in this selection' in out.stdout, out.stdout


def test_waived_shape_survives_a_requirements_call():
    rows = [goalrun.Row('A', 'REQ-1 x', 'pytest -q', '', 'x')]
    with tempfile.TemporaryDirectory() as tmp:
        path = ledger(tmp, '# no-row-ok: REQ-2 — out of scope\nA\tREQ-1 x\tpytest -q\t\tx\n')
        problems = goalrun.lint(rows, waived=goalrun.waivers(path),
                                requirements=['REQ-1', 'REQ-2'])
        assert problems == [], problems


def test_lint_names_requirements_no_row_measures():
    rows = [goalrun.Row('EXPORT', 'REQ-EXP-001 csv export', 'pytest -q', '', 'x')]
    problems = goalrun.lint(rows, requirements=['REQ-EXP-001', 'REQ-DOC-002'])
    assert any('REQ-DOC-002' in p for p in problems), problems
    assert not any('REQ-EXP-001' in p for p in problems), problems
    waived = {'verify-ok': {}, 'no-row-ok': {'REQ-DOC-002': 'ships elsewhere'}}
    assert goalrun.lint(rows, requirements=['REQ-DOC-002'], waived=waived) == []


def test_lint_does_not_let_req_10_satisfy_req_1():
    rows = [goalrun.Row('A', 'REQ-10 done', 'pytest -q', '', 'x')]
    assert any('REQ-1:' in p for p in goalrun.lint(rows, requirements=['REQ-1']))
    assert goalrun.lint(rows, requirements=['REQ-10']) == []


def test_read_requirements_takes_ids_or_id_plus_description():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'reqs.txt')
        open(path, 'w').write('# comment\nREQ-A-001: amount rejects 0\nREQ-A-002\nREQ-A-001\n')
        assert goalrun.read_requirements(path) == ['REQ-A-001', 'REQ-A-002']


def test_cli_requirements_only_reads_with_lint():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tx\ttrue\t\tx\n')
        open(os.path.join(tmp, 'reqs.txt'), 'w').write('REQ-1\n')
        assert run_cli(tmp, '--requirements', 'reqs.txt').returncode == 2
        missing = run_cli(tmp, '--lint-ledger', '--requirements', 'nope.txt')
        assert missing.returncode == 2 and 'no requirements file' in missing.stderr
        out = run_cli(tmp, '--lint-ledger', '--requirements', 'reqs.txt')
        assert out.returncode == 1 and 'REQ-1' in out.stdout, out.stdout


def test_verify_that_ran_no_break_is_not_a_pass():
    """Exit 0 from a --verify that skipped every row is the fake green this flag exists to kill."""
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tsuite passes\ttrue\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out.stdout
        assert 'NOTHING VERIFIED' in out.stdout, out.stdout


def test_lint_flags_stale_signatures():
    rows = [goalrun.Row('A', 'x', 'npm test', '', '')]
    sigs = {'GONE': {'who': 'x', 'date': 'd', 'what_hash': 'h', 'note': ''}}
    assert any('GONE' in p for p in goalrun.lint(rows, sigs))


def test_cli_lint_ledger_end_to_end():
    with tempfile.TemporaryDirectory() as tmp:
        ledger(tmp, 'A\tunowned\tMANUAL:\nD\tship\ttrue\tsrc/x\n')
        bad = run_cli(tmp, '--lint-ledger')
        assert bad.returncode == 1 and 'no owner' in bad.stdout and 'baseline' in bad.stdout, bad.stdout
        run_cli(tmp, '--baseline')
        ledger(tmp, 'A\tsuite\tnpm test\t—\tsrc/a.js\n'
                    'B\tlint\tnpm run lint\t—\tsrc/a.js :: x :: y\n'
                    'UX\tok\tMANUAL:t\t—\n')
        good = run_cli(tmp, '--lint-ledger')
        assert good.returncode == 0, good.stdout
        ledger(tmp, '# nothing\n')
        assert run_cli(tmp, '--lint-ledger').returncode == 1

def test_verify_says_what_it_will_cost_before_the_first_break():
    """The pre-pass times every check; a proof that then goes quiet for rows × checks has no
    excuse — it prints the count and the estimate first, and names the way out when the
    sweep cannot fit its budget."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\ta\tgrep -q old old.txt\t—	old.txt :: old :: x\n'
                    'B\tb\tgrep -q new new.txt\t—\tnew.txt :: new :: x\n')
        open(os.path.join(tmp, 'new.txt'), 'w').write('new\n')
        out = run_cli(tmp, '--verify').stdout
        assert '2 break row(s); a check takes' in out and 'sweep ≈' not in out, out
        assert out.index('break row(s)') < out.index('VERIFIED A'), out
        tight = run_cli(tmp, '--verify', '--blast', '0').stdout
        assert 'stop short' in tight and '`--blast SECONDS` raises it' in tight, tight
        assert 'sweep ≈' not in run_cli(tmp, '--verify', 'A').stdout


def test_a_done_that_has_not_been_verified_says_so():
    """DONE is allowed without --verify; being quiet about it is not. Every break row in a
    plain run is a check nothing has yet shown able to fail."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\ttest -f old.txt\t—	old.txt\n'
                    'B\ty\ttest -f old.txt\t—\t—\n')
        out = run_cli(tmp)
        assert out.returncode == 0 and 'DONE — all 2 check(s) pass' in out.stdout, out.stdout
        assert '0 of 1 break row(s) proven — run --verify' in out.stdout, out.stdout


def test_every_row_meets_an_unbroken_tree_and_leaves_one_behind():
    """A break is put back before the next row plants anything: row B must not inherit A's
    defect, and when the last row is done the tree is byte for byte what it was."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        open(os.path.join(tmp, 'keep.txt'), 'w').write('keep\n')
        was = {f: open(os.path.join(tmp, f), 'rb').read() for f in ('old.txt', 'keep.txt')}
        ledger(tmp, 'A\tx\ttest -f old.txt\t—\told.txt\n'
                    'B\ty\tgrep -q keep keep.txt\t—\tkeep.txt :: keep :: gone\n'
                    'C\tz\ttest -f old.txt\t—\told.txt\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0, out.stdout + out.stderr
        for rid in ('A', 'B', 'C'):
            assert f'VERIFIED {rid}' in out.stdout, out.stdout
        for f, before in was.items():
            assert open(os.path.join(tmp, f), 'rb').read() == before, f'{f} was left changed'
        assert not os.listdir(os.path.join(tmp, goalrun.GOAL_DIR, 'undo')) \
            if os.path.isdir(os.path.join(tmp, goalrun.GOAL_DIR, 'undo')) else True


def test_a_verify_killed_mid_break_is_put_back_by_the_next_one():
    """The restore runs in a finally, which SIGKILL never reaches — so the bytes go to disk
    before the check starts, and the next run puts them back before reading anything."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        ledger(tmp, 'A\tx\tgrep -q old old.txt\t—\told.txt :: old :: new\n')
        undo = os.path.join(tmp, goalrun.GOAL_DIR, 'undo')
        os.makedirs(undo, exist_ok=True)
        open(os.path.join(undo, 'A'), 'wb').write(b'old\n')
        open(os.path.join(undo, 'A.path'), 'w').write('old.txt')
        open(os.path.join(tmp, 'old.txt'), 'w').write('new\n')       # as a killed run left it
        out = run_cli(tmp, '--verify')
        assert 'put back what a killed verify left planted: A (old.txt)' in out.stdout, out.stdout
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout
        assert open(os.path.join(tmp, 'old.txt')).read() == 'old\n', 'left planted twice over'


def test_lint_names_a_break_that_is_still_a_shell_command():
    rows = [goalrun.Row('A', 'x', 'pytest -q', '', "sed -i '' 's/a/b/' f.py"),
            goalrun.Row('B', 'y', 'pytest -q', '', 'f.py :: a :: b')]
    problems = ' '.join(goalrun.lint(rows))
    assert 'breaks that are not an edit: A' in problems, problems
    assert ' B ' not in problems, problems


# ---- red for the wrong reason ------------------------------------------------------

def test_verify_flags_a_break_that_crashes_the_program_instead_of_failing_a_test():
    """The break names a constant the module never imported: the check dies of NameError, and
    a check that cannot tell half-up from half-even read as VERIFIED."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'm.py'), 'w').write(
            'from decimal import ROUND_HALF_UP\ndef mode():\n    return ROUND_HALF_UP\n')
        open(os.path.join(tmp, 't.py'), 'w').write('import m\nassert m.mode() is not None\n')
        ledger(tmp, f'A\tx\t{sys.executable} t.py\t—\tm.py :: return ROUND_HALF_UP :: '
                    f'return ROUND_HALF_EVEN\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out.stdout
        assert 'CRASHED A' in out.stdout and 'NameError' in out.stdout, out.stdout
        assert 'VERIFIED A' not in out.stdout, out.stdout


def test_verify_flags_a_deleting_break_whose_red_is_only_the_import_failing():
    """Deleting the module a test imports reddens it before any assertion runs: the clause the
    row names stays untested, the same hole as an edit break that leaves a name undefined."""
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'm.py'), 'w').write('X = 1\n')
        open(os.path.join(tmp, 't.py'), 'w').write('import m\nassert m.X == 1\n')
        ledger(tmp, f'A\tx\t{sys.executable} t.py\t—\tm.py\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'CRASHED A' in out.stdout, out.stdout


def test_verify_accepts_a_deleting_break_on_a_row_about_the_file_itself():
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'notes.md'), 'w').write('# notes\n')
        ledger(tmp, 'A\tnotes exist\ttest -f notes.md\t—\tnotes.md\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 0 and 'VERIFIED A' in out.stdout, out.stdout


def test_verify_flags_a_flaky_check_whose_red_under_the_break_does_not_repeat():
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
        make_tree(tmp)
        counter = os.path.join(state, 'n')
        open(os.path.join(tmp, 'flaky.sh'), 'w').write(
            f'n=$(cat {counter} 2>/dev/null || echo 0)\necho $((n + 1)) > {counter}\n'
            f'[ $((n % 2)) -eq 0 ] || {{ echo "timeout talking to fixture"; exit 1; }}\n')
        ledger(tmp, 'A\tx\tsh flaky.sh\t—\told.txt :: old :: new\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out.stdout
        assert 'FLAKY A' in out.stdout and 'VERIFIED A' not in out.stdout, out.stdout
        assert open(os.path.join(tmp, 'old.txt')).read() == 'old\n'


def test_verify_reads_the_reason_of_every_red_under_the_break_not_only_the_first():
    """The first run under the break fails on a flake, the second on the NameError the break
    itself causes. Two reds, no caught defect."""
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
        counter = os.path.join(state, 'n')
        open(os.path.join(tmp, 'm.py'), 'w').write(
            'from decimal import ROUND_HALF_UP\ndef mode():\n    return ROUND_HALF_UP\n')
        open(os.path.join(tmp, 't.py'), 'w').write(
            f'import os, sys\nn = int(open({counter!r}).read()) if os.path.exists({counter!r}) else 0\n'
            f'open({counter!r}, "w").write(str(n + 1))\n'
            f'if n % 2: sys.exit("timeout talking to fixture")\n'
            f'import m\nassert m.mode() is not None\n')
        ledger(tmp, f'A\tx\t{sys.executable} t.py\t—\tm.py :: return ROUND_HALF_UP :: '
                    f'return ROUND_HALF_EVEN\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'CRASHED A' in out.stdout, out.stdout


def test_verify_flags_a_break_under_which_the_runner_ran_no_test():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        path = os.path.join(tmp, 'pytest')
        open(path, 'w').write("#!/bin/sh\nif grep -q old old.txt; then echo '1 passed'; "
                              "else echo 'collected 0 items'; fi\nexit 0\n")
        os.chmod(path, 0o755)
        ledger(tmp, 'A\tx\t./pytest -q\t—\told.txt :: old :: new\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1, out.stdout
        assert 'RAN NOTHING A' in out.stdout and 'VERIFIED A' not in out.stdout, out.stdout


# ---- a test-first waiver needs a red the run saw ------------------------------------

def test_named_test_first_waiver_needs_a_witnessed_red_in_the_journal():
    import types
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)             # /var is a symlink on macOS; bindings refuse one
        path = ledger(tmp, 'FIRST\tREQ-1 x\tpytest -q tests/test_first.py\n'
                           '# verify-ok: FIRST — test-first, seen red on 2026-11-30\n')
        rows = goalrun.load(path)
        goalrun.bind_waivers(path, rows)
        assert 'FIRST' in goalrun.authorized_waivers(path, rows)['verify-ok'], \
            'legacy runs have no journal; their waivers are unchanged'
        evidence = os.path.join(tmp, 'evidence')
        os.makedirs(evidence)
        goalrun.SESSION = types.SimpleNamespace(evidence_dir=evidence)
        try:
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a sentence saying "seen red" is not a red the run witnessed'
            entry = {'command': 'pytest -q tests/test_first.py', 'row_id': 'FIRST',
                     'row_hash': goalrun.waiver_hash(rows[0]),
                     'phase': 'measurement', 'passed': False, 'timed_out': False,
                     'note': 'ran no test (collected 0 items) — the filter matched nothing'}
            json.dump(entry, open(os.path.join(evidence, 'a-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a runner that ran nothing is not a red test'
            json.dump({**entry, 'command': 'pytest -q'}, open(os.path.join(evidence, 'b-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a red of another command is not this check going red'
            json.dump({**entry, 'note': 'interrupted', 'output': ''},
                      open(os.path.join(evidence, 'i-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a check stopped by Ctrl-C never finished: no test went red'
            json.dump({**entry, 'note': 'FAILED tests/test_first.py::test_x',
                       'output': "E   NameError: name 'first' is not defined"},
                      open(os.path.join(evidence, 'c-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a test that crashed never reached its assertion: that red proves nothing'
            json.dump({**entry, 'note': "sh: cd: can't cd to missing", 'output': "sh: cd: can't cd to missing"},
                      open(os.path.join(evidence, 'n-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a red where no test reported a failure is not a test going red'
            json.dump({**entry, 'note': 'FAILED tests/test_first.py::test_x',
                       'output': 'E   assert 2 == 1', 'row_hash': 'an older revision of the row'},
                      open(os.path.join(evidence, 'o-check-1.json'), 'w'))
            assert 'FIRST' not in goalrun.authorized_waivers(path, rows)['verify-ok'], \
                'a red seen before the row last changed was a red of another row'
            json.dump({**entry, 'note': 'FAILED tests/test_first.py::test_x',
                       'output': 'E   assert 2 == 1'},
                      open(os.path.join(evidence, 'd-check-1.json'), 'w'))
            assert 'FIRST' in goalrun.authorized_waivers(path, rows)['verify-ok']
        finally:
            goalrun.SESSION = None


def test_zero_test_summary_is_read_where_the_runner_prints_it():
    assert goalrun._zero_tests_matched('===== no tests ran in 0.01s =====')
    assert goalrun._zero_tests_matched('No tests found, exiting with code 1')
    # the application under test may print the words; the runner's own summary decides
    assert goalrun._zero_tests_matched('search page: no tests found for query\n3 passed in 0.1s') is None


def test_a_failing_suite_with_a_skip_is_not_an_empty_one():
    for text in ('1 failed, 1 skipped in 0.12s', '=== 2 errors, 3 skipped in 1s ==='):
        assert goalrun._zero_tests_matched(text) is None, text


def test_run_check_flags_a_runner_that_ran_no_test_even_when_it_exits_nonzero():
    # pytest exits 5 when its filter matched nothing: red, but no test went red
    ok, note, _ = goalrun.run_check("echo 'no tests ran in 0.01s'; exit 5; pytest -q -k nothing")
    assert not ok and note.startswith(goalrun.RAN_NOTHING), note


def test_crash_pattern_reads_the_exception_line_not_an_assertion_message():
    for crash in ("NameError: name 'x' is not defined", "E   NameError: name 'x' is not defined",
                  "ImportError while importing test module '/t/test_a.py'",
                  "E   ModuleNotFoundError: No module named 'app'",
                  "_____ ERROR collecting test_a.py _____", "ReferenceError: foo is not defined"):
        assert goalrun.CRASH_RE.search(crash), crash
    for crash in ("AttributeError: module 'app' has no attribute 'rounded'",
                  "src/a.ts(1,5): error TS2304: Cannot find name 'x'",
                  "A.java:3: error: cannot find symbol", "error[E0425]: cannot find value `x`",
                  "Cannot find module './app' from 'test.js'"):
        assert goalrun.CRASH_RE.search(crash), crash
    for fine in ('AssertionError: 2 != 1 : NameError is a string, not an exception',
                 "E   assert 'ImportError' == 'ok'",
                 "AssertionError: 'Cannot find module' != 'ok'",
                 "expected the log to mention error TS2304, got nothing"):
        assert not goalrun.CRASH_RE.search(fine), fine


# ---- lint: checks that cannot fail, or whose failure is swallowed -------------------

def test_lint_flags_a_runner_whose_exit_is_swallowed_by_a_pipe():
    for check in ('pytest -q | grep -q passed', 'npm test | tee log.txt', 'pytest || true',
                  'make test; true', 'pytest -q ; echo done', 'pytest -q & wait',
                  'pytest -q 2>&1 | tee log', 'pytest -q; rc=$?; cleanup; exit $ret',
                  'set -o pipefail; pytest || true'):
        problems = ' '.join(goalrun.lint([goalrun.Row('A', 'x', check, '', 'f :: a :: b')]))
        assert 'rows A hand the exit code' in problems, (check, problems)
    for check in ('set -o pipefail; pytest -q | tee log.txt', 'pytest -q -k "a|b"',
                  'pytest -q; exit $?', 'pytest -q; rc=$?; rm -rf tmp; exit $rc',
                  "dotnet test --filter 'A|B'", 'cd app; pytest -q', 'pytest -q && echo ok',
                  'pytest -q 2>&1', 'pytest -q >log 2>&1', 'pytest -q &>log'):
        ok = goalrun.lint([goalrun.Row('A', 'x', check, '', 'f :: a :: b')])
        assert not any('exit code' in p for p in ok), (check, ok)


def test_lint_flags_a_check_that_cannot_fail():
    rows = [goalrun.Row(i, 'x', c, '', 'f :: a :: b')
            for i, c in (('T', 'true'), ('C', ':'), ('E', 'exit 0'), ('S', 'echo all good'))]
    problems = ' '.join(goalrun.lint(rows))
    assert 'rows T, C, E, S cannot fail' in problems, problems


def test_lint_lets_a_waived_hygiene_row_search_text():
    """The searches-text message offers a waiver; the waiver has to be honoured."""
    rows = [goalrun.Row('H', 'changelog mentions 2.0', 'grep -q 2.0 CHANGELOG.md', '', '')]
    waived = {'verify-ok': {'H': 'hygiene, not a requirement'}, 'no-row-ok': {}}
    assert not any('search text' in p for p in goalrun.lint(rows, waived=waived)), \
        goalrun.lint(rows, waived=waived)


def test_runner_list_covers_common_runners_and_their_zero_tests_spellings():
    for cmd in ('bun test', 'deno test', 'npx playwright test', 'npx cypress run', 'ctest',
                'swift test', 'flutter test', 'mix test', 'sbt test', 'bazel test //...',
                'tox -e py', 'nox', 'make test'):
        assert goalrun.RUNNER_RE.search(cmd), cmd
    for text in ('No tests found, exiting with code 0', 'No tests were found!!!',
                 'No test files found'):
        assert goalrun._zero_tests_matched(text), text


# ---- a MANUAL signature can cover code, not just wording ---------------------------

def test_manual_signature_with_a_scope_goes_stale_when_the_scope_changes():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'src', 'theme'))
        css = os.path.join(tmp, 'src', 'theme', 'a.css')
        open(css, 'w').write('body{}\n')
        row = goalrun.Row('UI', 'theme looks right', 'MANUAL:tuananh @ src/theme', '', '')
        assert goalrun.owner_of(row) == 'tuananh'
        p = os.path.join(tmp, 'signoff.tsv')
        here = os.getcwd()
        os.chdir(tmp)
        try:
            goalrun.sign([row], 'UI', 'tuananh', 'viewed', path=p)
            status, note = goalrun.decide(row, goalrun.load_signatures(p))
            assert status == 'PASS', note
            open(css, 'w').write('body{color:red}\n')
            status, note = goalrun.decide(row, goalrun.load_signatures(p))
            assert status == 'WAIT' and 'older src/theme' in note, (status, note)
            # a signature written before scopes existed covers no code: re-sign
            open(p, 'w').write(f'UI\ttuananh\t2026-01-01\t{goalrun.what_hash(row.what)}\tok\n')
            status, note = goalrun.decide(row, goalrun.load_signatures(p))
            assert status == 'WAIT', (status, note)
            # an unscoped row is untouched by any of this
            status, _ = goalrun.decide(UX, {'UX': {'who': 'tuananh', 'date': 'd',
                                                   'what_hash': goalrun.what_hash(UX.what),
                                                   'note': '', 'scope_hash': ''}})
            assert status == 'PASS'
        finally:
            os.chdir(here)


def test_crash_note_does_not_carry_the_writer_token():
    import types
    fd = os.open('.', os.O_RDONLY)
    goalrun.SESSION = types.SimpleNamespace(token='tok-secret', workspace_fd=fd,
                                            record_check=lambda *a, **k: None)
    try:
        detail = {}
        goalrun.run_check("echo 'NameError: name x (--token tok-secret)'; exit 1", detail=detail)
        assert 'tok-secret' not in detail['text'], detail['text']
    finally:
        goalrun.SESSION = None
        os.close(fd)


def test_manual_scope_hashes_build_folders_it_names():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'review', 'build'))
        f = os.path.join(tmp, 'review', 'build', 'page.html')
        open(f, 'w').write('a')
        before = goalrun.scope_hash(['review'], tmp)
        open(f, 'w').write('b')
        assert goalrun.scope_hash(['review'], tmp) != before


def test_manual_scope_over_the_root_ignores_goalrun_state_and_pipes():
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, 'page.html'), 'w').write('a')
        os.makedirs(os.path.join(tmp, '.testcases', 'goalrun'))
        before = goalrun.scope_hash(['.'], tmp)
        # signing writes signoff.tsv under the scope: that must not stale the signature
        open(os.path.join(tmp, '.testcases', 'goalrun', 'signoff.tsv'), 'w').write('x')
        assert goalrun.scope_hash(['.'], tmp) == before
        os.mkfifo(os.path.join(tmp, 'pipe'))
        goalrun.scope_hash(['.'], tmp)          # returns: a FIFO is not opened


def test_waiver_evidence_reads_junit_failure_totals():
    for text in ('Tests run: 1, Failures: 1, Errors: 0', 'testFoo(AppTest)  Time elapsed: 0.1 s  <<< FAILURE!'):
        assert goalrun.TEST_FAILED_RE.search(text), text
    assert not goalrun.TEST_FAILED_RE.search('Tests run: 3, Failures: 0, Errors: 0')


def test_manual_scope_hash_binds_the_declared_roots_modes_and_quoted_paths():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'dir'))
        f = os.path.join(tmp, 'dir', 'x')
        open(f, 'w').write('a')
        assert goalrun.scope_hash(['dir'], tmp) != goalrun.scope_hash(['dir/x'], tmp), \
            'narrowing the scope is a new thing to sign'
        before = goalrun.scope_hash(['dir'], tmp)
        os.chmod(f, 0o755)
        assert goalrun.scope_hash(['dir'], tmp) != before, 'a mode change is a change'
    row = goalrun.Row('UI', 'x', 'MANUAL:ann @ "docs/Dark Mode.png" src', '', '')
    assert goalrun.scope_of(row) == ['docs/Dark Mode.png', 'src']
    assert goalrun.owner_of(row) == 'ann'


def test_runner_and_crash_spellings_hold_at_their_edges():
    for cmd in ('pytest-3 -q', './pytest-wrapper -q', 'python3 -m pytest -q'):
        assert goalrun.RUNNER_RE.search(cmd), cmd
    for cmd in ('cat tox.ini', 'ls pytest.ini'):
        assert not goalrun.RUNNER_RE.search(cmd), cmd
    # captured application output is not the crash; the traceback's last line is
    assert not goalrun.CRASH_RE.search('NameError handled normally\nE   assert 2 == 1')
    assert goalrun.CRASH_RE.search("ImportError while importing test module '/t/test_a.py'")


def test_manual_scope_rejects_an_empty_marker_unreadable_files_and_takes_any_name():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)             # /var is a symlink on macOS
        for check in ('MANUAL:ann @ ', 'MANUAL:ann @'):
            row = goalrun.Row('UI', 'x', check, '', '')
            assert goalrun.owner_of(row) == 'ann', check
            assert goalrun.scope_problem(goalrun.scope_of(row), tmp), check
        os.makedirs(os.path.join(tmp, 'd'))
        secret = os.path.join(tmp, 'd', 'secret')
        open(secret, 'w').write('a')
        os.chmod(secret, 0)
        try:
            if not os.access(secret, os.R_OK):      # root reads anything; nothing to prove there
                assert 'cannot be read' in (goalrun.scope_problem(['d'], tmp) or '')
        finally:
            os.chmod(secret, 0o644)
        try:                                    # APFS refuses a name that is not UTF-8
            open(os.path.join(os.fsencode(tmp), b'd', b'caf\xe9'), 'wb').write(b'x')
        except OSError:
            return
        goalrun.scope_hash(['d'], tmp)          # a name that is not UTF-8 hashes, not crashes


def test_verify_needs_a_test_failure_from_a_runner_not_any_red():
    """A runner that dies before any test ran (a compile error in any spelling) has caught
    nothing: under a break, a runner's red counts only when it reports a failing test."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        open(os.path.join(tmp, 'mvn'), 'w').write(
            '#!/bin/sh\ngrep -q new old.txt && { echo "[ERROR] Foo.java:[7,21] incompatible types"; '
            'echo "BUILD FAILURE"; exit 1; }\necho "Tests run: 1, Failures: 0"\n')
        os.chmod(os.path.join(tmp, 'mvn'), 0o755)
        ledger(tmp, 'A\tx\t./mvn test\t—\told.txt :: old :: new\n')
        out = run_cli(tmp, '--verify')
        assert out.returncode == 1 and 'CRASHED A' in out.stdout, out.stdout


def test_manual_scope_over_the_root_signs_past_symlinks_in_git_and_goalrun_state():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        open(os.path.join(tmp, 'page.html'), 'w').write('a')
        os.makedirs(os.path.join(tmp, '.git', 'hooks'))
        os.symlink('../../page.html', os.path.join(tmp, '.git', 'hooks', 'pre-push'))
        assert goalrun.scope_problem(['.'], tmp) is None


def test_manual_scope_hashes_a_nested_testcases_folder_that_is_work():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'assets', '.testcases'))
        f = os.path.join(tmp, 'assets', '.testcases', 'payload.json')
        open(f, 'w').write('a')
        before = goalrun.scope_hash(['assets'], tmp)
        open(f, 'w').write('b')
        assert goalrun.scope_hash(['assets'], tmp) != before


def test_manual_scope_must_stay_inside_the_tree_and_off_symlinks():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'docs'))
        open(os.path.join(tmp, 'docs', 'a.md'), 'w').write('a\n')
        os.symlink('docs/a.md', os.path.join(tmp, 'link.md'))
        os.symlink('docs', os.path.join(tmp, 'docs', 'loop'))
        p = os.path.join(tmp, 'signoff.tsv')
        here = os.getcwd()
        os.chdir(tmp)
        try:
            os.symlink('docs', os.path.join(tmp, 'alias'))
            for scope in ('../outside', '/etc', 'link.md', 'docs', 'alias/a.md', 'missing.md'):
                row = goalrun.Row('UI', 'x', f'MANUAL:tuananh @ {scope}', '', '')
                try:
                    goalrun.sign([row], 'UI', 'tuananh', 'viewed', path=p)
                except goalrun.Misuse as e:
                    assert any(w in str(e) for w in ('outside the tree', 'symlink', 'does not exist')), e
                else:
                    raise AssertionError(f'signed a scope of {scope}')
                sig = {'UI': {'who': 'tuananh', 'date': 'd', 'what_hash': goalrun.what_hash('x'),
                              'note': '', 'scope_hash': 'whatever'}}
                assert goalrun.decide(row, sig)[0] == 'WAIT', scope
        finally:
            os.chdir(here)


if __name__ == '__main__':
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn):
            # several tests exercise exit-2 paths that write to stderr on purpose;
            # hold that output and only show it when the test actually fails.
            real, sys.stderr = sys.stderr, io.StringIO()
            try:
                fn()
                noise = sys.stderr.getvalue()
                sys.stderr = real
                print(f'PASS {name}')
            except BaseException as e:
                noise = sys.stderr.getvalue()
                sys.stderr = real
                if isinstance(e, KeyboardInterrupt):
                    raise
                failures += 1
                print(f'FAIL {name}: {e}')
                for line in noise.splitlines():
                    print(f'    {line}')
    print()
    print(f'{failures} failure(s)' if failures else 'all green')
    sys.exit(1 if failures else 0)
