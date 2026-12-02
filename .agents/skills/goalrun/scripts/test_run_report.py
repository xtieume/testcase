"""Run history, evidence and the HTML/Markdown report built from them (no AI involved)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('goalrun.py')
sys.path.insert(0, str(Path(__file__).parent))

CASES = '''| ID | Req | Category | Test Case | Preconditions | Steps | Expected Result | Distinguishes from | Priority | Automatable | Evidence |
|---|---|---|---|---|---|---|---|---|---|---|
| TC-CART-001 | REQ-CART | Positive | keeps items | none | reload | 2 items | empty cart | P0 | Y | IMG |
| TC-CART-002 | REQ-CART | Negative | guest reload | none | reload | 2 items | empty cart | P1 | Y | IMG, VID |
| TC-PRICE-001 | REQ-PRICE | Boundary | cap | none | 60% | 50% | 60% | P0 | Y | — |
| TC-PRICE-002 | REQ-PRICE | Positive | vat | none | 100 | 110 | 100 | P1 | Y | PDF |
'''


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))
        (self.root / 'feature.txt').write_text('old\n')
        self.cli('init', 'shop', '--goal', 'Shop v2')
        self.token = json.loads(self.cli('resume', 'shop', '--owner', 'agent').stdout)['token']
        run = self.folder()
        (run / 'goalrun/reqs.txt').write_text('REQ-CART\nREQ-PRICE\n')
        (run / 'testcase').mkdir(exist_ok=True)
        (run / 'testcase/testcases.md').write_text(CASES)
        self.ledger(cart='true', price='false')

    def cli(self, *args, code=0, env=None):
        out = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root, text=True,
                             capture_output=True, timeout=30, env={**os.environ, **(env or {})})
        self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        return out

    def folder(self):
        return self.root / '.testcases/runs/shop'

    def ledger(self, cart, price):
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            f'REQ-CART\tCart keeps items after reload\t{cart}\t-\t\n'
            f'REQ-PRICE\tDiscount caps at 50%\t{price}\t-\t\n')

    def run_checks(self, code):
        return self.cli('--run', 'shop', '--token', self.token, '--only', 'REQ-CART,REQ-PRICE', code=code)

    def history(self):
        path = self.folder() / 'history.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_capture_references_are_confined_to_their_numbered_directory(self):
        import report
        from run_store import RunError
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'VERIFIED'},
               'cases': {'TC-1': {'req': 'A', 'evidence': ['FILE']}},
               'artifacts': {'TC-1': ['../../goalrun/ledger.tsv']}}
        with self.assertRaises(RunError):
            report.build([run], evidence=True, run_dir=str(self.folder()))

    def test_evidence_totals_and_rows_share_one_filesystem_snapshot(self):
        import report
        from unittest.mock import patch
        capture = self.folder() / 'artifacts/R1/TC-1/proof.log'
        capture.parent.mkdir(parents=True)
        capture.write_text('PASS one test\n')
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'VERIFIED'},
               'cases': {'TC-1': {'req': 'A', 'evidence': ['LOG']}},
               'artifacts': {'TC-1': ['TC-1/proof.log']}}
        original = report.os.path.isfile
        def disappear_after_first_probe(path):
            exists = original(path)
            if os.fspath(path) == str(capture) and exists:
                capture.unlink()
            return exists
        with patch.object(report.os.path, 'isfile', side_effect=disappear_after_first_probe):
            model = report.build([run], evidence=True, run_dir=str(self.folder()))
        have = sum(r['have'] for r in model['rows'])
        self.assertEqual(model['runs'][-1]['have'], have)
        self.assertEqual(have, sum(bool(e['file']) for r in model['rows'] for e in r['ev_now']))
        self.assertEqual(model['done'], have == model['runs'][-1]['need'])

    def test_report_snapshots_wait_for_history_and_artifact_publication(self):
        import report
        import io
        import threading
        from contextlib import redirect_stdout
        from run_store import Store
        from unittest.mock import patch
        self.run_checks(1)
        current = self.folder() / 'artifacts/current'
        (current / 'TC-CART-001.png').write_text('fresh')
        store = Store(self.root)
        publishing, release, read_done = threading.Event(), threading.Event(), threading.Event()
        errors = []
        replace = report.os.replace
        def paused_replace(source, target):
            if os.fspath(target).endswith('history.jsonl'):
                publishing.set()
                if not release.wait(10):
                    raise TimeoutError('publication was never released')
            return replace(source, target)
        def execute(action, completed=None):
            try:
                action()
            except BaseException as error:
                errors.append(error)
            finally:
                if completed:
                    completed.set()
        writer = threading.Thread(target=execute, args=(
            lambda: report.record(store.inspect('shop'), {}, str(self.root)),))
        reader = threading.Thread(target=execute, args=(
            lambda: report.command(store, 'shop', 'report'), read_done))
        with patch.object(report.os, 'replace', side_effect=paused_replace), redirect_stdout(io.StringIO()):
            writer.start()
            try:
                self.assertTrue(publishing.wait(10))
                reader.start()
                self.assertFalse(read_done.wait(.2), 'reader crossed an unfinished storage transaction')
            finally:
                release.set()
                writer.join(10)
                if reader.ident is not None:
                    reader.join(10)
        self.assertFalse(writer.is_alive())
        self.assertFalse(reader.is_alive())
        self.assertEqual(errors, [])

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_every_renderer_field_is_text_at_the_html_boundary(self):
        import report
        from html.parser import HTMLParser
        payload = '\"><probe-unsafe data-x="injected">'
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'},
               'cases': {'TC-1': {'req': 'A', 'evidence': ['IMG']}},
               'artifacts': {'TC-1': ['TC-1/a.png']}}
        model = report.build([run], evidence=True)
        model.update(goal=payload, n=payload)
        model['runs'][0].update({k: payload for k in model['runs'][0] if k not in ('at', 'mode')})
        row = model['rows'][0]
        row.update(id=payload, what=payload, area=payload, tc=payload)
        row['now'] = {'status': payload, 'verify': payload}
        row['ev_now'][0].update(tc=payload, src=payload + '.png', text=payload)
        def poison(value):
            return {k: poison(v) for k, v in value.items()} if isinstance(value, dict) else payload
        page = report.render_html(model, poison(report.LABELS['en']), 'en', payload)
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        harness = '''
const data=JSON.parse(process.argv[1]);
const elements={app:{},pv:{style:{},classList:{toggle(){}}}};
let thumb;
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:elements[id]},
 querySelector(){return {}},querySelectorAll(selector){if(selector==='tr[data-id] .th'){
 thumb={closest(){return {dataset:{id:data.rows[0].id}}}};return [thumb]}return []},addEventListener(){}};
global.innerWidth=1200;global.innerHeight=800;
'''
        harness += script + '\nthumb.onmouseenter({clientX:0,clientY:0});\nconsole.log(JSON.stringify([elements.app.innerHTML,elements.pv.innerHTML]));'
        out = subprocess.run(['node', '-e', harness, data], capture_output=True, text=True, check=True)
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags = []
            def handle_starttag(self, tag, attrs):
                self.tags.append(tag)
        for rendered in json.loads(out.stdout):
            parser = Tags()
            parser.feed(rendered)
            self.assertNotIn('probe-unsafe', parser.tags)
            self.assertIn('&lt;probe-unsafe', rendered)

    def test_unverified_passes_never_claim_done(self):
        import report
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'}}
        self.assertFalse(report.build([run])['done'])

    def test_failed_verification_and_nonzero_exit_never_claim_done(self):
        import report
        base = {'ledger': [['A', 'a']], 'fingerprint': {'source': 'same'}}
        for status in ('BREAK FAILED', 'CRASHED', 'FLAKY', 'STUCK', 'BLAST', 'UNSWEPT', 'UNKNOWN'):
            with self.subTest(status=status):
                runs = [dict(base, n=1, rows={'A': 'PASS'}),
                        dict(base, n=2, rows={'A': status}, exit_code=1)]
                self.assertFalse(report.build(runs)['done'])
                runs[-1]['exit_code'] = 0
                self.assertFalse(report.build(runs)['done'])
        runs = [dict(base, n=1, rows={'A': 'VERIFIED'}),
                dict(base, n=2, rows={}, exit_code=2)]
        self.assertFalse(report.build(runs)['done'])

    def test_verified_result_promotes_a_previous_failure_or_wait_to_pass(self):
        import report
        for status in ('FAIL', 'WAIT'):
            with self.subTest(status=status):
                base = {'ledger': [['A', 'a', status == 'WAIT']], 'fingerprint': {'source': 'same'}}
                runs = [dict(base, n=1, rows={'A': status}),
                        dict(base, n=2, rows={'A': 'VERIFIED'}, exit_code=0)]
                model = report.build(runs)
                # a manual row is signed, never proven by a break: MAN, not VER
                self.assertEqual(model['rows'][0]['now'],
                                 {'status': 'PASS', 'verify': 'MAN' if status == 'WAIT' else 'VER'})
                self.assertTrue(model['done'])

    def test_pruned_history_keeps_counts_but_retained_runs_check_disk(self):
        import report
        base = {'ledger': [['A', 'a']], 'rows': {'A': 'VERIFIED'},
                'cases': {'TC-1': {'req': 'A', 'evidence': ['IMG']}},
                'artifacts': {'TC-1': ['TC-1.png']}}
        runs = [dict(base, n=n) for n in range(1, 4)]
        model = report.build(runs, evidence=True, run_dir=str(self.folder()))
        self.assertEqual([r['have'] for r in model['runs']], [1, 0, 0])
        self.assertEqual(model['rows'][0]['have'], 0)
        self.assertIsNone(model['rows'][0]['ev_prev'][0]['file'])

    def test_requirement_case_matching_keeps_declared_evidence(self):
        import report
        run = {'n': 1, 'ledger': [['A', 'req-cart works']], 'reqs': ['REQ-CART'],
               'rows': {'A': 'VERIFIED'}, 'cases': {'TC-1': {'req': 'req-CART', 'evidence': ['IMG']}}}
        model = report.build([run], evidence=True)
        self.assertEqual(model['runs'][0]['tc'], 1)
        self.assertEqual(model['runs'][0]['missing'], 1)
        self.assertFalse(model['done'])
        self.run_checks(1)
        cases = self.folder() / 'testcase/testcases.md'
        cases.write_text(CASES.replace(' | REQ-CART |', ' | req-cart |'))
        self.run_checks(1)
        out = self.cli('evidence', 'shop', '--only', 'REQ-CART', code=1)
        self.assertIn('0/3 present', out.stdout)

    def test_artifact_validation_failure_leaves_recording_retryable(self):
        import report
        from run_store import RunError, Store
        current = self.folder() / 'artifacts/current'
        current.mkdir(parents=True)
        outside = self.root / 'outside.png'
        outside.write_text('outside')
        link = current / 'TC-1.png'
        link.symlink_to(outside)
        store = Store(self.root)
        with self.assertRaises(RunError):
            report.record(store.inspect('shop'), {}, str(self.root))
        self.assertTrue(link.is_symlink())
        self.assertFalse((self.folder() / 'artifacts/R1').exists())
        link.unlink()
        (current / 'TC-1.png').write_text('fresh')
        report.record(store.inspect('shop'), {}, str(self.root))
        self.assertEqual(len(self.history()), 1)

    def test_failure_recreating_current_rolls_back_artifact_move(self):
        import report
        from run_store import Store
        from unittest.mock import patch
        current = self.folder() / 'artifacts/current'
        current.mkdir(parents=True)
        (current / 'TC-1.png').write_text('fresh')
        store = Store(self.root)
        real_makedirs = os.makedirs
        def fail_current(path, *args, **kwargs):
            if os.path.realpath(path) == str(current):
                raise OSError('disk full')
            return real_makedirs(path, *args, **kwargs)
        with patch.object(report.os, 'makedirs', side_effect=fail_current):
            with self.assertRaisesRegex(OSError, 'disk full'):
                report.record(store.inspect('shop'), {}, str(self.root))
        self.assertTrue((current / 'TC-1.png').is_file())
        self.assertFalse((self.folder() / 'artifacts/R1').exists())
        self.assertEqual(self.history(), [])

    def test_published_page_is_readable_while_state_stays_private(self):
        self.run_checks(1)
        self.cli('report', 'shop', '--lang', 'vi')
        page_mode = (self.folder() / 'report.vi.html').stat().st_mode & 0o777
        history_mode = (self.folder() / 'history.jsonl').stat().st_mode & 0o777
        cache_mode = (self.folder() / 'translations.vi.json').stat().st_mode & 0o777
        self.assertEqual(page_mode, 0o644)
        self.assertEqual(history_mode, 0o600)
        self.assertEqual(cache_mode, 0o600)

    def test_report_out_refuses_to_overwrite_run_store_state(self):
        self.run_checks(1)
        self.cli('report', 'shop', '--lang', 'vi')
        history_before = (self.folder() / 'history.jsonl').read_bytes()
        for rel in ('history.jsonl', 'manifest.json', 'checkpoint.json', '.report.lock',
                    'translations.vi.json', 'goalrun/ledger.tsv', 'artifacts/R1/x.html'):
            with self.subTest(rel=rel):
                out = self.cli('report', 'shop', '--out', str(self.folder() / rel), code=2)
                self.assertIn('store state', out.stderr)
        out = self.cli('report', 'shop', '--out', str(self.folder().parent / 'shop.lock'), code=2)
        self.assertIn('store state', out.stderr)
        self.assertEqual((self.folder() / 'history.jsonl').read_bytes(), history_before)

    def test_malformed_history_entry_names_file_and_exits_two(self):
        self.run_checks(1)
        for bad in ('{"rows": {"REQ-CART": "PASS"}}\n',
                    '{"n": 1, "rows": "bad", "ledger": []}\n',
                    '{"n": 1, "rows": {"REQ-CART": {"x": 1}}, "ledger": [["REQ-CART", "a"]]}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "cases": {"TC-1": "bad"}}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "at": "not-a-number"}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "at": 1e300}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "goal": ["bad"]}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "subset": "yes"}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]], "exit_code": "0"}\n',
                    '{"n": 1, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a", "MANUAL:x"]]}\n',
                    '{"n": 2, "rows": {"REQ-CART": "PASS"}, "ledger": [["REQ-CART", "a"]]}\n',
                    '{"n": 1, "rows": {}, "ledger": "bad"}\n'):
            with self.subTest(bad=bad.strip()):
                (self.folder() / 'history.jsonl').write_text(bad)
                out = self.cli('report', 'shop', code=2)
                self.assertIn('history.jsonl', out.stderr)
                self.assertNotIn('Traceback', out.stderr)

    def test_unrecorded_latest_command_blocks_done_with_history_gap(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items\tpython3 -c "assert open(\'feature.txt\').read() == \'old\\n\'"\t-\t'
            'feature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        self.assertIn('**DONE**', self.cli('report', 'shop', '--format', 'md').stdout)
        # A check leaving a symlink in GOALRUN_ARTIFACTS causes record() to refuse while checkpoint advances.
        check = ('python3 -c "import os, pathlib; '
                 'p = pathlib.Path(os.environ[\'GOALRUN_ARTIFACTS\']) / \'TC-CART-001.png\'; '
                 'p.symlink_to(\'feature.txt\'); '
                 'assert pathlib.Path(\'feature.txt\').read_text() == \'old\\n\'"')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            f'REQ-CART\tCart keeps items\t{check}\t-\tfeature.txt :: old :: broken\n')
        out = self.cli('--run', 'shop', '--token', self.token, '--verify')
        self.assertIn('run history not recorded', out.stderr)
        page = self.cli('report', 'shop', '--format', 'md')
        self.assertIn('**NOT DONE**', page.stdout)
        self.assertIn('not recorded in history', page.stdout)
        ev = self.cli('evidence', 'shop', code=1)
        self.assertIn('not recorded in history', ev.stderr)
        rep_ev = self.cli('report', 'shop', '--format', 'md', '--evidence', code=1)
        self.assertIn('not recorded in history', rep_ev.stderr)

    def test_manual_row_evidence_is_copied_from_artifacts_manual_on_sign_and_verify(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-MANUAL\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text('REQ-MANUAL\tVisual check\tMANUAL:alice\t-\t\n')
        (self.folder() / 'testcase/testcases.md').write_text(
            '| ID | Req | Test case | Automatable | Evidence |\n'
            '|---|---|---|---|---|\n'
            '| TC-MAN-001 | REQ-MANUAL | Human signoff | N | IMG |\n')
        manual_file = self.folder() / 'artifacts/manual/TC-MAN-001/proof.png'
        manual_file.parent.mkdir(parents=True)
        manual_file.write_text('png')
        self.cli('--run', 'shop', '--token', self.token, '--sign', 'REQ-MANUAL', '--who', 'alice')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        ev = self.cli('evidence', 'shop', code=0)
        self.assertIn('1/1 present, 0 missing', ev.stdout)
        rep = self.cli('report', 'shop', '--format', 'md', '--evidence', code=0)
        self.assertIn('**DONE**', rep.stdout)
        self.assertIn('| REQ-MANUAL | — | PASS | MAN |', rep.stdout)
        self.assertIn(f"[{self.folder() / 'artifacts/R2/TC-MAN-001/proof.png'}]", rep.stdout)
        with tempfile.TemporaryDirectory() as outside:
            md = Path(outside) / 'report.md'
            self.cli('report', 'shop', '--format', 'md', '--evidence', '--out', str(md))
            link = md.read_text().split('](<', 1)[1].split('>)', 1)[0]
            self.assertTrue((md.parent / link).resolve().is_file(), link)
        page = self.cli('report', 'shop', '--evidence', '--out', '-', code=2)
        self.assertIn('--out a file path', page.stderr)

    def test_archived_orphan_directories_are_pruned_by_retention(self):
        self.run_checks(1)
        orphan = self.folder() / 'artifacts/R2'
        orphan.mkdir(parents=True)
        (orphan / 'leftover.png').write_text('stale')
        for _ in range(3):
            self.run_checks(1)
        orphans = [p for p in (self.folder() / 'artifacts').iterdir() if p.name.startswith('orphan-')]
        self.assertEqual(orphans, [])

    def test_unreadable_testcases_file_raises_instead_of_clearing_evidence(self):
        import report
        tc = self.folder() / 'testcase/testcases.md'
        tc.unlink()
        tc.mkdir()
        with self.assertRaises(OSError):
            report.read_cases(tc)

    def test_removed_requirements_appear_in_model_markdown_and_html(self):
        import report
        runs = [
            {'n': 1, 'at': 1, 'ledger': [['REQ-A', 'Keep A'], ['REQ-B', 'Drop B']],
             'reqs': ['REQ-A', 'REQ-B'], 'rows': {'REQ-A': 'VERIFIED', 'REQ-B': 'PASS'},
             'fingerprint': {'source': '1'}},
            {'n': 2, 'at': 2, 'ledger': [['REQ-A', 'Keep A']],
             'reqs': ['REQ-A'], 'rows': {'REQ-A': 'VERIFIED'},
             'fingerprint': {'source': '2'}},
        ]
        model = report.build(runs)
        self.assertEqual([r['id'] for r in model['removed']], ['REQ-B'])
        md = report.render_md(model, report.LABELS['en'], 'shop')
        self.assertIn('| REQ-B | PASS | REMOVED |', md)
        if shutil.which('node'):
            page = report.render_html(model, report.LABELS['en'], 'en', 'shop')
            data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
            script = page.split('<script>')[1].split('</script>')[0]
            harness = '''
const data=JSON.parse(process.argv[1]);
const app={};
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:app},
 querySelector(){return {}},querySelectorAll(){return []},addEventListener(){}};
'''
            out = subprocess.run(['node', '-e', harness + script + '\nconsole.log(app.innerHTML);', data],
                                 capture_output=True, text=True, check=True)
            self.assertIn('REQ-B', out.stdout)
            self.assertIn('Removed since R1', out.stdout)

    def test_check_replacing_artifacts_current_with_file_does_not_wedge_run(self):
        self.ledger(cart='rm -rf "$GOALRUN_ARTIFACTS" && echo oops > "$GOALRUN_ARTIFACTS"', price='true')
        self.run_checks(0)
        self.assertEqual(len(self.history()), 1)
        self.ledger(cart='true', price='true')
        self.run_checks(0)
        self.assertEqual(len(self.history()), 2)

    def test_evidence_fails_when_testcases_change_after_latest_run(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items\techo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"\t-\t\n')
        (self.folder() / 'testcase/testcases.md').write_text(
            '| ID | Req | Test case | Automatable | Evidence |\n'
            '|---|---|---|---|---|\n'
            '| TC-CART-001 | REQ-CART | Reload cart | Y | IMG |\n')
        self.cli('--run', 'shop', '--token', self.token, '--only', 'REQ-CART')
        self.cli('evidence', 'shop', code=0)
        (self.folder() / 'testcase/testcases.md').write_text(
            '| ID | Req | Test case | Automatable | Evidence |\n'
            '|---|---|---|---|---|\n'
            '| TC-CART-001 | REQ-CART | Reload cart | Y | IMG, VID |\n')
        stale = self.cli('evidence', 'shop', code=1)
        self.assertIn('changed after the latest run', stale.stderr)

    def test_staged_manual_artifacts_are_not_copied_for_automated_rows(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text('REQ-CART\tCart keeps items\ttrue\t-\t\n')
        (self.folder() / 'testcase/testcases.md').write_text(
            '| ID | Req | Test case | Automatable | Evidence |\n'
            '|---|---|---|---|---|\n'
            '| TC-CART-001 | REQ-CART | Reload cart | Y | IMG |\n')
        manual_file = self.folder() / 'artifacts/manual/TC-CART-001/stale.png'
        manual_file.parent.mkdir(parents=True)
        manual_file.write_text('png')
        self.cli('--run', 'shop', '--token', self.token, '--only', 'REQ-CART')
        out = self.cli('evidence', 'shop', code=1)
        self.assertIn('0/1 present, 1 missing', out.stdout)

    def test_non_regular_manual_artifact_fifo_is_rejected(self):
        import report
        from run_store import RunError, Store
        fifo = self.folder() / 'artifacts/manual/TC-1/pipe.png'
        fifo.parent.mkdir(parents=True)
        os.mkfifo(fifo)
        self.addCleanup(lambda: fifo.unlink(missing_ok=True))
        with self.assertRaisesRegex(RunError, 'regular file'):
            report.record(Store(self.root).inspect('shop'), {}, str(self.root))

    def test_removed_requirement_text_is_included_in_translation_cache(self):
        import report
        runs = [
            {'n': 1, 'at': 1, 'ledger': [['REQ-A', 'Keep A'], ['REQ-B', 'Drop B']],
             'reqs': ['REQ-A', 'REQ-B'], 'rows': {'REQ-A': 'VERIFIED', 'REQ-B': 'PASS'},
             'fingerprint': {'source': '1'}},
            {'n': 2, 'at': 2, 'ledger': [['REQ-A', 'Keep A']],
             'reqs': ['REQ-A'], 'rows': {'REQ-A': 'VERIFIED'},
             'fingerprint': {'source': '2'}},
        ]
        model = report.build(runs)
        _, untranslated, cache_path = report.translate(model, 'vi', str(self.folder()))
        cache = json.loads(Path(cache_path).read_text())
        self.assertIn('Drop B', cache)
        self.assertGreaterEqual(untranslated, 2)
        cache['Drop B'] = 'Bỏ B'
        Path(cache_path).write_text(json.dumps(cache, ensure_ascii=False))
        model2 = report.build(runs)
        report.translate(model2, 'vi', str(self.folder()))
        self.assertEqual(model2['removed'][0]['what'], 'Bỏ B')

    def test_start_session_archives_orphan_artifact_dir_from_killed_record(self):
        self.run_checks(1)
        orphan = self.folder() / 'artifacts/R2'
        orphan.mkdir(parents=True)
        (orphan / 'leftover.png').write_text('stale')
        self.run_checks(1)
        self.assertEqual([r['n'] for r in self.history()], [1, 2])
        archived = [p for p in (self.folder() / 'artifacts').iterdir() if p.name.startswith('orphan-R2-')]
        self.assertEqual(len(archived), 1)
        self.assertTrue((archived[0] / 'leftover.png').is_file())

    def test_keyboard_interrupt_during_record_rolls_back_artifact_move(self):
        import report
        from run_store import Store
        from unittest.mock import patch
        current = self.folder() / 'artifacts/current'
        current.mkdir(parents=True)
        (current / 'TC-1.png').write_text('fresh')
        store = Store(self.root)
        with patch.object(report.os, 'replace', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                report.record(store.inspect('shop'), {}, str(self.root))
        self.assertTrue((current / 'TC-1.png').is_file())
        self.assertFalse((self.folder() / 'artifacts/R1').exists())
        self.assertEqual(self.history(), [])

    def test_regional_vietnamese_tag_uses_builtin_labels(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--lang', 'vi-VN', '--format', 'md')
        self.assertIn('# Báo cáo: shop', out.stdout)

    def test_multi_req_case_attaches_to_each_matching_row(self):
        import report
        run = {'n': 1, 'ledger': [['REQ-A', 'A'], ['REQ-B', 'B']], 'reqs': ['REQ-A', 'REQ-B'],
               'rows': {'REQ-A': 'PASS', 'REQ-B': 'PASS'},
               'cases': {'TC-SHARED': {'req': 'REQ-A, REQ-B', 'evidence': ['IMG']}},
               'artifacts': {}}
        model = report.build([run], evidence=True)
        for row in model['rows']:
            self.assertEqual((row['tc'], row['need'], row['have']), (1, 1, 0))
        self.assertEqual(model['evidence_result']['missing'], 2)

    def test_empty_out_argument_is_rejected(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--out', '', code=2)
        self.assertIn('--out', out.stderr)

    def test_report_blocks_done_when_workspace_changes_after_verification(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items after reload\t'
            'python3 -c "assert open(\'feature.txt\').read() == \'old\\n\'"\t-\t'
            'feature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        fresh = self.cli('report', 'shop', '--format', 'md')
        self.assertIn('**DONE**', fresh.stdout)
        (self.root / 'feature.txt').write_text('edited\n')
        stale = self.cli('report', 'shop', '--format', 'md')
        self.assertIn('**NOT DONE**', stale.stdout)
        self.assertIn('changed after the latest run', stale.stdout)

    def test_reqs_with_descriptions_attach_evidence_cases(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART: Cart keeps items after reload\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'CHECK-CART\tCovers REQ-CART end to end\ttrue\t-\t\n')
        self.cli('--run', 'shop', '--token', self.token, '--only', 'CHECK-CART')
        out = self.cli('evidence', 'shop', code=1)
        self.assertIn('TC-CART-001', out.stdout)
        self.assertIn('missing', out.stdout)

    def test_verify_mutations_do_not_overwrite_passing_artifacts(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        check = ('python3 -c "import os, pathlib; '
                 'text = pathlib.Path(\'feature.txt\').read_text().strip(); '
                 'p = pathlib.Path(os.environ[\'GOALRUN_ARTIFACTS\']) / \'TC-CART-001\'; '
                 'p.mkdir(parents=True, exist_ok=True); '
                 '(p / \'proof.log\').write_text(text); '
                 'assert text == \'old\'"')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            f'REQ-CART\tCart keeps items\t{check}\t-\tfeature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        saved = self.folder() / 'artifacts/R1/TC-CART-001/proof.log'
        self.assertEqual(saved.read_text(), 'old')

    def test_run_level_blockers_are_rendered_in_not_done_reports(self):
        import report
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'VERIFIED'},
               'fingerprint': {'source': 'same'}}
        filtered = report.build([run], only='A')
        self.assertEqual(filtered['blockers'], ['filtered'])
        md = report.render_md(filtered, report.LABELS['en'], 'shop')
        self.assertIn('filtered view (--only)', md)
        if shutil.which('node'):
            page = report.render_html(filtered, report.LABELS['en'], 'en', 'shop')
            data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
            script = page.split('<script>')[1].split('</script>')[0]
            harness = '''
const data=JSON.parse(process.argv[1]);
const app={};
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:app},
 querySelector(){return {}},querySelectorAll(){return []},addEventListener(){}};
'''
            out = subprocess.run(['node', '-e', harness + script + '\nconsole.log(app.innerHTML);', data],
                                 capture_output=True, text=True, check=True)
            self.assertIn('filtered view (--only)', out.stdout)

    def test_artifact_src_url_encodes_reserved_characters(self):
        import report
        capture = self.folder() / 'artifacts/R1/TC-1/shot #1?v=2.png'
        capture.parent.mkdir(parents=True)
        capture.write_text('png')
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'},
               'cases': {'TC-1': {'req': 'A', 'evidence': ['IMG']}},
               'artifacts': {'TC-1': ['TC-1/shot #1?v=2.png']}}
        model = report.build([run], evidence=True, run_dir=str(self.folder()))
        item = model['rows'][0]['ev_now'][0]
        self.assertEqual(item['file'], 'artifacts/R1/TC-1/shot #1?v=2.png')
        self.assertEqual(item['src'], 'artifacts/R1/TC-1/shot%20%231%3Fv%3D2.png')

    def test_failed_whole_ledger_verify_is_not_labeled_as_subset(self):
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items\tpython3 -c "assert open(\'feature.txt\').read() == \'old\\n\'"\t-\tfeature.txt :: old :: broken\n'
            'REQ-PRICE\tPrice shows discount\tfalse\t-\tfeature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify', code=1)
        runs = self.history()
        self.assertEqual(runs[-1]['rows'], {'REQ-CART': 'VERIFIED', 'REQ-PRICE': 'FAIL'})
        self.assertFalse(runs[-1]['subset'])
        out = self.cli('report', 'shop', '--format', 'md')
        self.assertIn('**NOT DONE**', out.stdout)
        self.assertIn('exited nonzero', out.stdout)
        self.assertNotIn('measured a subset', out.stdout)

    def test_publish_refuses_store_overwrite_through_external_symlink_parent(self):
        self.run_checks(1)
        history_before = (self.folder() / 'history.jsonl').read_bytes()
        with tempfile.TemporaryDirectory() as outside:
            link = Path(outside) / 'run-link'
            link.symlink_to(self.folder())
            out = self.cli('report', 'shop', '--out', str(link / 'history.jsonl'), code=2)
            self.assertIn('store state', out.stderr)
        self.assertEqual((self.folder() / 'history.jsonl').read_bytes(), history_before)

    def test_report_and_evidence_reject_lifecycle_flags(self):
        self.run_checks(1)
        for action, extra in (('report', ('--token', 'bogus')), ('report', ('--phase', 'build')),
                              ('evidence', ('--failure', 'X'))):
            with self.subTest(action=action, extra=extra):
                out = self.cli(action, 'shop', *extra, code=2)
                self.assertIn('not supported', out.stderr)

    def test_non_verified_verify_verdict_updates_passing_status_from_earlier_fail(self):
        import report
        base = {'ledger': [['A', 'a']], 'reqs': ['A'], 'cases': {}, 'artifacts': {}, 'commit': '',
                'fingerprint': {'source': 'same'}}
        runs = [dict(base, n=1, at=1, rows={'A': 'FAIL'}),
                dict(base, n=2, at=2, rows={'A': 'HOLLOW'}, mode='verify', exit_code=1)]
        model = report.build(runs)
        row = model['rows'][0]
        self.assertEqual(row['prev']['status'], 'FAIL')
        self.assertEqual(row['now'], {'status': 'PASS', 'verify': 'HOL'})
        self.assertEqual(model['runs'][1]['pass'], 1)
        self.assertEqual(model['runs'][1]['hol'], 1)
        self.assertFalse(model['done'])

    def test_abbreviated_report_flags_are_rejected(self):
        for action, option in (('inspect', '--form=md'), ('evidence', '--evi'), ('report', '--lan=vi')):
            with self.subTest(action=action, option=option):
                out = self.cli(action, 'shop', option, code=2)
                self.assertIn('unrecognized arguments', out.stderr)

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_unverified_passes_appear_in_attention_with_a_reason(self):
        import report
        model = report.build([{'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'}}])
        page = report.render_html(model, report.LABELS['en'], 'en', 'shop')
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        harness = '''
const data=JSON.parse(process.argv[1]);
const app={};
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:app},
 querySelector(){return {}},querySelectorAll(){return []}};
'''
        out = subprocess.run(['node', '-e', harness + script + '\nconsole.log(app.innerHTML);', data],
                             capture_output=True, text=True, check=True)
        self.assertIn('Needs attention', out.stdout)
        self.assertIn(report.LABELS['en']['w_unv'], out.stdout.split('Needs attention')[1])

    def test_subset_scopes_counts_and_evidence_but_never_claims_done(self):
        import report
        base = {'ledger': [['A', 'a'], ['B', 'b']], 'fingerprint': {'source': 'x'},
                'cases': {'TC-B': {'req': 'B', 'evidence': ['IMG']}}}
        runs = [dict(base, n=1, rows={'A': 'VERIFIED', 'B': 'FAIL'})]
        model = report.build(runs, evidence=True, only=['A'])
        self.assertEqual(model['runs'][-1]['fail'], 0)
        self.assertEqual(model['runs'][-1]['need'], 0)
        self.assertEqual(model['runs'][-1]['tc'], 0)
        self.assertFalse(model['done'])

    def test_changed_inputs_invalidate_ver_even_for_unselected_rows(self):
        import report
        base = {'ledger': [['A', 'a'], ['B', 'b']]}
        for fp in ({'source': 'new'}, None):
            with self.subTest(fp=fp):
                runs = [dict(base, n=1, rows={'A': 'VERIFIED'}, fingerprint={'source': 'old'}),
                        dict(base, n=2, rows={'B': 'PASS'}, fingerprint=fp)]
                self.assertEqual(report.build(runs)['rows'][0]['now']['verify'], 'UNV')

    def test_history_records_input_fingerprint(self):
        self.run_checks(1)
        self.assertIsInstance(self.history()[0].get('fingerprint'), dict)

    def test_unknown_only_is_rejected_by_both_commands(self):
        self.run_checks(1)
        for command in ('report', 'evidence'):
            with self.subTest(command=command):
                out = self.cli(command, 'shop', '--only', 'UNKNOWN', code=2)
                self.assertIn('UNKNOWN', out.stderr)

    def test_empty_only_is_rejected_by_both_commands(self):
        self.run_checks(1)
        for command in ('report', 'evidence'):
            for value in ('', ' , '):
                with self.subTest(command=command, value=value):
                    out = self.cli(command, 'shop', '--only', value, code=2)
                    self.assertIn('--only', out.stderr)
                    self.assertIn('at least one row ID', out.stderr)

    def test_empty_runs_still_expire_old_artifacts(self):
        self.ledger(cart='echo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"', price='true')
        self.run_checks(0)
        self.ledger(cart='true', price='true')
        self.run_checks(0)
        self.run_checks(0)
        self.assertFalse((self.folder() / 'artifacts/R1').exists())

    def test_deleted_evidence_is_missing_in_both_commands(self):
        self.ledger(cart='echo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"', price='true')
        self.run_checks(0)
        (self.folder() / 'artifacts/R1/TC-CART-001.png').unlink()
        out = self.cli('evidence', 'shop', '--only', 'REQ-CART', code=1)
        self.assertIn('0/3 present', out.stdout)
        out = self.cli('report', 'shop', '--format', 'md', '--evidence', '--only', 'REQ-CART', code=1)
        self.assertIn('0/3', out.stdout)

    def test_previous_view_uses_previous_manual_flag_and_req_mapping(self):
        import report
        old = {'n': 1, 'ledger': [['A', 'R1 old', False]], 'reqs': ['R1'],
               'rows': {'A': 'PASS'}, 'cases': {'TC-1': {'req': 'R1', 'evidence': ['IMG']}}}
        new = dict(old, n=2, ledger=[['A', 'R2 new', True]], reqs=['R1', 'R2'])
        model = report.build([old, new], evidence=True)
        self.assertEqual(model['rows'][0]['prev']['verify'], 'UNV')
        self.assertEqual(len(model['rows'][0]['ev_prev']), 1)

    def test_embedded_json_escapes_all_html_script_tokens(self):
        import report
        page = report.render_html({'goal': '<!-- <ScRiPt> </script>'}, {}, 'en', 'shop')
        payload = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        self.assertNotIn('<', payload)
        self.assertEqual(json.loads(payload)['goal'], '<!-- <ScRiPt> </script>')

    def test_record_rejects_an_orphan_target_without_nesting_current(self):
        import report
        self.run_checks(1)
        orphan = self.folder() / 'artifacts/R2'
        orphan.mkdir()
        current = self.folder() / 'artifacts/current'
        (current / 'TC-1.png').write_text('fresh')
        view = {'paths': {'run_dir': str(self.folder()), 'goalrun_dir': str(self.folder() / 'goalrun'),
                          'testcases': str(self.folder() / 'testcase/testcases.md')}}
        with self.assertRaisesRegex(ValueError, 'R2'):
            report.record(view, {}, str(self.root))
        self.assertTrue((current / 'TC-1.png').is_file())
        self.assertFalse((orphan / 'current').exists())

    def test_session_discards_artifacts_from_a_killed_run(self):
        current = self.folder() / 'artifacts/current'
        current.mkdir(parents=True)
        (current / 'TC-CART-001.png').write_text('stale')
        self.run_checks(1)
        self.assertEqual(self.history()[0]['artifacts'], {})

    def test_corrupt_translation_cache_is_preserved_and_named(self):
        self.run_checks(1)
        path = self.folder() / 'translations.vi.json'
        path.write_text('{corrupt')
        out = self.cli('report', 'shop', '--lang', 'vi', code=2)
        self.assertIn(path.name, out.stderr)
        self.assertEqual(path.read_text(), '{corrupt')

    def test_translation_cache_write_failure_preserves_previous_bytes(self):
        import report
        from unittest.mock import patch
        path = self.folder() / 'translations.vi.json'
        path.write_text('{"existing": "kept"}')
        with patch.object(report.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                report.translate({'rows': [{'what': 'new'}], 'goal': ''}, 'vi', str(self.folder()))
        self.assertEqual(path.read_text(), '{"existing": "kept"}')

    def test_bad_history_json_names_the_file(self):
        import report
        (self.folder() / 'history.jsonl').write_text('{truncated')
        with self.assertRaisesRegex(ValueError, 'history.jsonl'):
            report.load_history(str(self.folder()))

    def test_testcase_lint_requires_explicit_evidence_in_every_table(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('case_summary', SCRIPT.parents[2] / 'testcase/scripts/summarize.py')
        summary = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(summary)
        headers, rows = summary.parse_table(CASES)
        idx = headers.index('Evidence')
        self.assertEqual(summary.lint(headers, rows), [])
        self.assertIn('missing column: Evidence', summary.lint(headers[:idx], [r[:idx] for r in rows]))
        rows[0][idx] = ''
        self.assertIn('TC-CART-001: empty Evidence (use — for none)', summary.lint(headers, rows))
        # A later section without the column must not disappear behind the first header.
        headers, rows = summary.parse_table(CASES + CASES.replace(' | Evidence |', ' |').replace(' | IMG |', ' |'))
        self.assertTrue(any('empty Evidence' in p for p in summary.lint(headers, rows)))

    def test_latest_subset_run_cannot_claim_done_without_report_filter(self):
        import report
        run = {'n': 1, 'mode': 'only', 'ledger': [['A', 'a']], 'rows': {'A': 'VERIFIED'},
               'fingerprint': {'source': 'same'}}
        self.assertFalse(report.build([run])['done'])

    def test_unchanged_fingerprint_carries_ver_but_legacy_history_does_not(self):
        import report
        base = {'ledger': [['A', 'a']], 'fingerprint': {'source': 'same'}}
        runs = [dict(base, n=1, rows={'A': 'VERIFIED'}), dict(base, n=2, rows={'A': 'PASS'})]
        self.assertTrue(report.build(runs)['done'])
        for run in runs:
            run.pop('fingerprint')
        self.assertFalse(report.build(runs)['done'])

    def test_selected_evidence_does_not_fail_for_excluded_missing_files(self):
        self.run_checks(1)
        out = self.cli('evidence', 'shop', '--only', 'REQ-PRICE', code=1)
        self.assertNotIn('TC-CART', out.stdout)
        # The one declared PDF is present; all cart captures are still missing.
        path = self.folder() / 'artifacts/R1/TC-PRICE-002'
        path.mkdir(parents=True)
        (path / 'invoice.pdf').write_text('pdf')
        runs = self.history()
        runs[0]['artifacts']['TC-PRICE-002'] = ['TC-PRICE-002/invoice.pdf']
        (self.folder() / 'history.jsonl').write_text(json.dumps(runs[0]) + '\n')
        self.cli('evidence', 'shop', '--only', 'REQ-PRICE')
        out = self.cli('report', 'shop', '--format', 'md', '--evidence', '--only', 'REQ-PRICE')
        self.assertIn('1/1', out.stdout)
        self.assertIn('NOT DONE', out.stdout)

    def test_equals_form_only_is_recorded_as_a_subset(self):
        self.cli('--run', 'shop', '--token', self.token, '--only=REQ-CART')
        self.assertEqual(self.history()[-1]['mode'], 'only')

    def test_subset_verification_also_blocks_done(self):
        import report
        run = {'n': 1, 'mode': 'verify', 'subset': True, 'ledger': [['A', 'a']],
               'rows': {'A': 'VERIFIED'}, 'fingerprint': {'source': 'same'}}
        self.assertFalse(report.build([run])['done'])

    def test_lint_without_measurements_never_claims_done(self):
        import report
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items after reload\t'
            'python3 -c "assert open(\'feature.txt\').read() == \'old\\n\'"\t-\t'
            'feature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        self.assertTrue(report.build(self.history())['done'])
        self.cli('--run', 'shop', '--token', self.token, '--lint-ledger')
        runs = self.history()
        self.assertEqual(runs[-1]['rows'], {})
        self.assertFalse(report.build(runs)['done'])
        self.assertTrue(runs[-1]['subset'])
        # Old records written before this guard still must not claim completion.
        runs[-1]['subset'] = False
        self.assertFalse(report.build(runs)['done'])

    def test_sign_without_measurements_is_recorded_as_a_subset(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart accepted\tMANUAL:alice\t-\t\n')
        self.cli('--run', 'shop', '--token', self.token, '--sign', 'REQ-CART', '--who', 'alice')
        run = self.history()[-1]
        self.assertEqual(run['rows'], {})
        self.assertTrue(run['subset'])

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_mkv_evidence_uses_a_video_thumbnail(self):
        import report
        run = {'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'},
               'cases': {'TC-1': {'req': 'A', 'evidence': ['VID']}},
               'artifacts': {'TC-1': ['TC-1/capture.MKV']}}
        model = report.build([run], evidence=True)
        model['rows'][0]['ev_now'][0]['src'] = 'artifacts/R1/TC-1/capture.MKV'
        page = report.render_html(model, report.LABELS['en'], 'en', 'shop')
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        harness = '''
const data=JSON.parse(process.argv[1]);
const app={};
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:app},
 querySelector(){return {}},querySelectorAll(){return []},addEventListener(){}};
'''
        out = subprocess.run(['node', '-e', harness + script + '\nconsole.log(app.innerHTML);', data],
                             capture_output=True, text=True, check=True)
        self.assertIn('class="th vid good"', out.stdout)
        self.assertIn('<video src="artifacts/R1/TC-1/capture.MKV#t=0.1"', out.stdout)

    # --- history -----------------------------------------------------------------------
    def test_nonreport_actions_reject_report_flags_even_at_default_values(self):
        for option in ('--format=html', '--lang=en', '--out=-', '--evidence', '--only=A'):
            with self.subTest(option=option):
                out = self.cli('inspect', 'shop', option, code=2)
                self.assertIn('not supported', out.stderr)

    def test_evidence_rejects_report_only_formatting_flags(self):
        self.run_checks(1)
        for option in ('--format=html', '--lang=en', '--out=-', '--evidence'):
            with self.subTest(option=option):
                out = self.cli('evidence', 'shop', option, code=2)
                self.assertIn('not supported', out.stderr)

    def test_interrupted_history_publish_preserves_history_and_current_artifacts(self):
        import report
        from run_store import Store
        from unittest.mock import patch
        self.run_checks(1)
        history = self.folder() / 'history.jsonl'
        before = history.read_bytes()
        current = self.folder() / 'artifacts/current'
        (current / 'TC-1.png').write_text('fresh')
        store = Store(self.root)
        with patch.object(report.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                report.record(store.inspect('shop'), {}, str(self.root))
        self.assertEqual(history.read_bytes(), before)
        self.assertTrue((current / 'TC-1.png').is_file())
        self.assertFalse((self.folder() / 'artifacts/R2').exists())

    def test_history_read_error_cannot_be_treated_as_an_empty_history(self):
        import report
        from unittest.mock import patch
        with patch.object(report.Path, 'read_text', side_effect=PermissionError('history denied')):
            with self.assertRaisesRegex(OSError, 'history denied'):
                report.load_history(str(self.folder()))

    def test_interrupted_page_publish_preserves_previous_page(self):
        import report
        from run_store import Store
        from unittest.mock import patch
        self.run_checks(1)
        page = self.folder() / 'report.html'
        page.write_text('previous complete page')
        with patch.object(report.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                report.command(Store(self.root), 'shop', 'report')
        self.assertEqual(page.read_text(), 'previous complete page')

    def test_report_outputs_and_translation_cache_refuse_symlinks(self):
        self.run_checks(1)
        for name, args in [('report.html', ()), ('translations.vi.json', ('--lang', 'vi')),
                           ('chosen.html', ('--out', str(self.folder() / 'chosen.html')))]:
            with self.subTest(name=name):
                outside = self.root / ('outside-' + name)
                original = '{}' if name.endswith('.json') else 'do not overwrite'
                outside.write_text(original)
                link = self.folder() / name
                link.symlink_to(outside)
                self.addCleanup(lambda p=link: p.unlink(missing_ok=True))
                out = self.cli('report', 'shop', *args, code=2)
                self.assertIn('symlink', out.stderr)
                self.assertEqual(outside.read_text(), original)
                link.unlink()

    def test_history_symlink_is_refused_for_reads_and_writes(self):
        import report
        from run_store import RunError, Store
        self.run_checks(1)
        history = self.folder() / 'history.jsonl'
        outside = self.root / 'outside-history.jsonl'
        before = history.read_bytes()
        history.rename(outside)
        history.symlink_to(outside)
        for action in ('report', 'evidence'):
            with self.subTest(action=action):
                self.cli(action, 'shop', code=2)
        with self.assertRaises(RunError):
            report.record(Store(self.root).inspect('shop'), {}, str(self.root))
        self.assertEqual(outside.read_bytes(), before)

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_renderer_escapes_status_attributes_and_preview_translation(self):
        import report
        from html.parser import HTMLParser
        payload = '\"><img src=x onerror=alert(1)>'
        model = report.build([{'n': 1, 'ledger': [['A', 'a']], 'rows': {'A': payload}}], evidence=True)
        labels = dict(report.LABELS['en'], after=payload)
        page = report.render_html(model, labels, 'en', 'shop')
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        # Exercise the real template, with a minimal DOM and an evidence hover.
        harness = '''
const data=JSON.parse(process.argv[1]);
const elements={app:{},pv:{style:{},classList:{toggle(){}}}};
let thumb;
global.document={
 getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:elements[id]},
 querySelector(){return {}},
 querySelectorAll(selector){if(selector==='tr[data-id] .th'){
   thumb={closest(){return {dataset:{id:'A'}}}};return [thumb]}
   return []}, addEventListener(){}
};
global.innerWidth=1200;global.innerHeight=800;
'''
        harness += script + "\nthumb.onmouseenter({clientX:0,clientY:0});\nconsole.log(JSON.stringify([elements.app.innerHTML,elements.pv.innerHTML]));"
        out = subprocess.run(['node', '-e', harness, data], capture_output=True, text=True, check=True)
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags = []
            def handle_starttag(self, tag, attrs):
                self.tags.append(tag)
        for surface, rendered in zip(('table', 'preview'), json.loads(out.stdout)):
            with self.subTest(surface=surface):
                parser = Tags()
                parser.feed(rendered)
                self.assertNotIn('img', parser.tags)
                self.assertIn('&lt;img', rendered)

    def test_every_named_command_appends_one_numbered_run_with_its_statuses(self):
        self.run_checks(1)
        self.ledger(cart='true', price='true')
        self.run_checks(0)
        runs = self.history()
        self.assertEqual([r['n'] for r in runs], [1, 2])
        self.assertEqual(runs[0]['rows'], {'REQ-CART': 'PASS', 'REQ-PRICE': 'FAIL'})
        self.assertEqual(runs[1]['rows'], {'REQ-CART': 'PASS', 'REQ-PRICE': 'PASS'})
        self.assertIn('at', runs[1])

    def test_run_records_test_cases_and_declared_evidence_from_testcases_md(self):
        self.run_checks(1)
        cases = self.history()[0]['cases']
        self.assertEqual(cases['TC-CART-002'], {'req': 'REQ-CART', 'evidence': ['IMG', 'VID']})
        self.assertEqual(cases['TC-PRICE-001'], {'req': 'REQ-PRICE', 'evidence': []})
        self.assertEqual(cases['TC-PRICE-002']['evidence'], ['PDF'])

    def test_checks_get_an_artifacts_folder_and_each_run_keeps_its_own_copy(self):
        self.ledger(cart='mkdir -p "$GOALRUN_ARTIFACTS/TC-CART-001" && '
                         'echo png > "$GOALRUN_ARTIFACTS/TC-CART-001/reload.png"', price='true')
        self.run_checks(0)
        files = self.history()[0]['artifacts']
        self.assertEqual(files, {'TC-CART-001': ['TC-CART-001/reload.png']})
        self.assertTrue((self.folder() / 'artifacts/R1/TC-CART-001/reload.png').is_file())
        self.assertFalse(any((self.folder() / 'artifacts/current').iterdir()))

    def test_only_the_two_latest_runs_keep_their_artifacts(self):
        self.ledger(cart='echo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"', price='true')
        for _ in range(3):
            self.run_checks(0)
        kept = sorted(p.name for p in (self.folder() / 'artifacts').iterdir() if p.name != 'current')
        self.assertEqual(kept, ['R2', 'R3'])
        self.assertEqual(len(self.history()), 3)

    # --- model -------------------------------------------------------------------------
    def test_model_counts_any_declared_evidence_kind_per_test_case(self):
        import report
        runs = [{'n': 1, 'at': 1, 'commit': 'a', 'rows': {'REQ-CART': 'PASS', 'REQ-PRICE': 'FAIL'},
                 'ledger': [['REQ-CART', 'Cart'], ['REQ-PRICE', 'Price']], 'reqs': ['REQ-CART', 'REQ-PRICE'],
                 'cases': {'TC-CART-001': {'req': 'REQ-CART', 'evidence': ['IMG']},
                           'TC-CART-002': {'req': 'REQ-CART', 'evidence': ['IMG', 'VID']},
                           'TC-PRICE-002': {'req': 'REQ-PRICE', 'evidence': ['PDF']}},
                 'artifacts': {'TC-CART-001': ['TC-CART-001/a.png'], 'TC-CART-002': ['TC-CART-002/b.webm'],
                               'TC-PRICE-002': ['TC-PRICE-002/invoice.pdf']}}]
        model = report.build(runs, evidence=True)
        cart = next(r for r in model['rows'] if r['id'] == 'REQ-CART')
        self.assertEqual(cart['tc'], 2)
        self.assertEqual(cart['need'], 3)
        self.assertEqual(cart['have'], 2)          # TC-CART-002 has the video but not an image
        price = next(r for r in model['rows'] if r['id'] == 'REQ-PRICE')
        self.assertEqual((price['have'], price['need']), (1, 1))  # a kind nobody listed still counts
        self.assertEqual(model['runs'][-1]['missing'], 1)

    def test_model_carries_verify_verdicts_forward_and_compares_with_the_previous_run(self):
        import report
        base = {'ledger': [['A', 'a'], ['B', 'b']], 'reqs': [], 'cases': {}, 'artifacts': {}, 'commit': ''}
        runs = [dict(base, n=1, at=1, rows={'A': 'FAIL', 'B': 'PASS'}),
                dict(base, n=2, at=2, rows={'A': 'PASS', 'B': 'PASS'}),
                dict(base, n=3, at=3, rows={'A': 'VERIFIED', 'B': 'HOLLOW'})]
        model = report.build(runs)
        a = next(r for r in model['rows'] if r['id'] == 'A')
        b = next(r for r in model['rows'] if r['id'] == 'B')
        self.assertEqual((a['now']['status'], a['now']['verify']), ('PASS', 'VER'))
        self.assertEqual((b['now']['status'], b['now']['verify']), ('PASS', 'HOL'))
        self.assertEqual(a['prev']['status'], 'PASS')
        self.assertEqual(model['runs'][0]['fail'], 1)
        self.assertEqual(model['runs'][2]['ver'], 1)

    def test_a_verify_verdict_is_dropped_once_the_row_measures_differently(self):
        import report
        base = {'ledger': [['A', 'a']], 'reqs': [], 'cases': {}, 'artifacts': {}, 'commit': ''}
        runs = [dict(base, n=1, at=1, rows={'A': 'PASS'}), dict(base, n=2, at=2, rows={'A': 'VERIFIED'}),
                dict(base, n=3, at=3, rows={'A': 'FAIL'}), dict(base, n=4, at=4, rows={'A': 'PASS'})]
        model = report.build(runs)
        self.assertEqual(model['runs'][1]['ver'], 1)
        self.assertEqual(model['runs'][2]['ver'], 0)
        self.assertEqual(model['rows'][0]['now'], {'status': 'PASS', 'verify': 'UNV'})

    # --- report command ----------------------------------------------------------------
    def test_report_defaults_to_english_html_without_evidence(self):
        self.run_checks(1)
        out = self.cli('report', 'shop')
        page = self.folder() / 'report.html'
        self.assertIn(str(page), out.stdout)
        html = page.read_text()
        self.assertIn('<html lang="en">', html)
        data = json.loads(html.split('<script type="application/json" id="report-data">')[1].split('</script>')[0])
        self.assertFalse(data['evidence'])
        self.assertEqual(data['labels']['verdict'], 'Verdict')
        self.assertEqual({r['id'] for r in data['rows']}, {'REQ-CART', 'REQ-PRICE'})

    def test_report_page_never_names_the_tool_and_shows_times_to_the_second(self):
        self.run_checks(1)
        self.cli('report', 'shop')
        html = (self.folder() / 'report.html').read_text()
        self.assertNotIn('goalrun', html.lower())
        data = json.loads(html.split('<script type="application/json" id="report-data">')[1].split('</script>')[0])
        self.assertRegex(data['runs'][0]['time'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')
        self.assertRegex(data['generated_time'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')

    def test_report_markdown_goes_to_stdout_and_only_filters_rows(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--format', 'md', '--only', 'REQ-PRICE')
        self.assertIn('| REQ-PRICE |', out.stdout)
        self.assertNotIn('| REQ-CART |', out.stdout)
        self.assertIn('NOT DONE', out.stdout)

    def test_report_with_evidence_fails_when_a_declared_file_is_missing(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--format', 'md', '--evidence', code=1)
        self.assertIn('missing', out.stdout + out.stderr)

    def test_report_in_another_language_uses_the_cache_and_lists_what_is_untranslated(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--lang', 'vi')
        cache = json.loads((self.folder() / 'translations.vi.json').read_text())
        self.assertIn('Cart keeps items after reload', cache)
        self.assertEqual(cache['Cart keeps items after reload'], '')
        self.assertIn('untranslated', out.stderr)
        cache['Cart keeps items after reload'] = 'Giỏ hàng giữ sản phẩm sau khi tải lại'
        (self.folder() / 'translations.vi.json').write_text(json.dumps(cache, ensure_ascii=False))
        self.cli('report', 'shop', '--lang', 'vi')
        html = (self.folder() / 'report.vi.html').read_text()
        self.assertIn('<html lang="vi">', html)
        self.assertIn('Giỏ hàng giữ sản phẩm sau khi tải lại', html)
        self.assertIn('Kết luận', html)   # built-in Vietnamese labels need no translation

    def test_report_refuses_a_language_that_is_not_a_language_tag(self):
        self.run_checks(1)
        out = self.cli('report', 'shop', '--lang', '../../x', code=2)
        self.assertIn('language', out.stderr)
        self.assertFalse((self.root / '.testcases/x.json').exists())

    def verified_cart(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-CART\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-CART\tCart keeps items after reload\t'
            'python3 -c "assert open(\'feature.txt\').read() == \'old\\n\'"\t-\t'
            'feature.txt :: old :: broken\n')
        self.cli('--run', 'shop', '--token', self.token, '--verify')
        self.assertIn('**DONE**', self.cli('report', 'shop', '--format', 'md').stdout)

    def test_ownership_takeover_blocks_done_like_inspect(self):
        self.verified_cart()
        self.cli('release', 'shop', '--token', self.token, '--note', 'handoff')
        self.cli('resume', 'shop', '--owner', 'other')
        inspect = json.loads(self.cli('inspect', 'shop').stdout)
        self.assertTrue(inspect['proof_stale'])
        self.assertIn('ownership', inspect['proof_stale_because'])
        page = self.cli('report', 'shop', '--format', 'md')
        self.assertIn('**NOT DONE**', page.stdout)
        self.assertIn('another owner', page.stdout)
        vi = self.cli('report', 'shop', '--format', 'md', '--lang', 'vi')
        self.assertIn('CHƯA XONG', vi.stdout)
        self.assertIn('chủ khác', vi.stdout)
        html = self.cli('report', 'shop', '--out', '-').stdout
        self.assertIn('"proof_ownership"', html)
        self.assertIn('proof_ownership:', (Path(SCRIPT).parent.parent / 'assets/report.html').read_text())
        ev = self.cli('evidence', 'shop', code=1)
        self.assertIn('rerun checks', ev.stderr)

    def test_report_out_stays_out_of_the_workspace_outside_its_run_directory(self):
        self.run_checks(1)
        inside = self.root / 'docs/report.html'
        inside.parent.mkdir()
        out = self.cli('report', 'shop', '--out', str(inside), code=2)
        self.assertIn('workspace', out.stderr)
        self.assertFalse(inside.exists())
        tracked = self.root / 'feature.txt'
        self.cli('report', 'shop', '--out', str(tracked), code=2)
        self.assertEqual(tracked.read_text(), 'old\n')
        self.cli('report', 'shop', '--out', str(self.folder().parent / 'other.html'), code=2)
        with tempfile.TemporaryDirectory() as outside:
            link = Path(outside) / 'ws'
            link.symlink_to(self.root)
            self.cli('report', 'shop', '--out', str(link / 'docs/via-link.html'), code=2)
            self.assertFalse((self.root / 'docs/via-link.html').exists())
            target = Path(outside) / 'report.html'
            self.cli('report', 'shop', '--out', str(target))
            self.assertTrue(target.exists())
        self.cli('report', 'shop', '--out', str(self.folder() / 'chosen.html'))
        self.assertTrue((self.folder() / 'chosen.html').exists())
        self.assertIn('<html', self.cli('report', 'shop', '--out', '-').stdout)

    def test_duplicate_live_case_ids_are_rejected(self):
        import report
        path = self.folder() / 'testcase/testcases.md'
        path.write_text(CASES + '| TC-CART-001 | REQ-CART | Positive | again | none | x | y | z | P1 | Y | VID |\n')
        with self.assertRaisesRegex(ValueError, 'TC-CART-001'):
            report.read_cases(path)

    def test_auxiliary_id_req_table_does_not_overwrite_case_evidence(self):
        import report
        path = self.folder() / 'testcase/testcases.md'
        path.write_text(CASES + '\n## Coverage\n\n| ID | Req |\n|---|---|\n| TC-CART-002 | REQ-CART |\n')
        cases = report.read_cases(path)
        self.assertEqual(cases['TC-CART-002']['evidence'], ['IMG', 'VID'])

    def test_manual_capture_is_not_shared_with_an_automated_row(self):
        (self.folder() / 'goalrun/reqs.txt').write_text('REQ-MANUAL\nREQ-AUTO\n')
        (self.folder() / 'goalrun/ledger.tsv').write_text(
            'REQ-MANUAL\tVisual check\tMANUAL:alice\t-\t\nREQ-AUTO\tAuto check\ttrue\t-\t\n')
        (self.folder() / 'testcase/testcases.md').write_text(
            '| ID | Req | Test case | Automatable | Evidence |\n'
            '|---|---|---|---|---|\n'
            '| TC-MIX-001 | REQ-MANUAL, REQ-AUTO | Shared | N | IMG |\n')
        staged = self.folder() / 'artifacts/manual/TC-MIX-001/proof.png'
        staged.parent.mkdir(parents=True)
        staged.write_text('png')
        self.cli('--run', 'shop', '--token', self.token, '--sign', 'REQ-MANUAL', '--who', 'alice')
        self.cli('--run', 'shop', '--token', self.token, '--only', 'REQ-MANUAL,REQ-AUTO')
        self.assertTrue(self.history())
        for run in self.history():
            self.assertNotIn('TC-MIX-001', run.get('artifacts', {}))

    # --- evidence command --------------------------------------------------------------
    def test_evidence_lists_have_and_missing_and_exits_one_when_anything_is_missing(self):
        self.ledger(cart='echo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"', price='true')
        self.run_checks(0)
        out = self.cli('evidence', 'shop', code=1)
        self.assertIn('TC-CART-001', out.stdout)
        self.assertIn('IMG', out.stdout)
        self.assertIn('missing', out.stdout)
        self.assertIn('TC-CART-002', out.stdout)

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_chart_stacks_run_labels_and_expands_viewbox_for_many_runs(self):
        import re
        import report
        runs = [{'n': i, 'at': 1700000000 + i * 60, 'ledger': [['A', 'a']],
                 'rows': {'A': 'PASS'}, 'cases': {}} for i in range(1, 13)]
        model = report.build(runs)
        page = report.render_html(model, report.LABELS['en'], 'en', 'shop')
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        harness = '''
const data=JSON.parse(process.argv[1]);
const elements={app:{},pv:{style:{},classList:{toggle(){}}}};
global.document={getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:elements[id]},
 querySelector(){return {}},querySelectorAll(){return []},addEventListener(){}};
''' + script + '\nconsole.log(elements.app.innerHTML);'
        rendered = subprocess.run(['node', '-e', harness, data], capture_output=True, text=True, check=True).stdout
        self.assertIn('<div class="chart-wrap">', rendered)
        vb = re.search(r'viewBox="0 0 (\d+(?:\.\d+)?) (\d+(?:\.\d+)?)" class="chart"', rendered)
        self.assertIsNotNone(vb)
        self.assertGreaterEqual(float(vb.group(1)), 44 + 20 + 12 * 80)
        xs = [float(x) for x in re.findall(r'<text x="([^"]+)"[^>]*class="rn"', rendered)]
        self.assertEqual(len(xs), 12)
        for a, b in zip(xs, xs[1:]):
            self.assertGreaterEqual(b - a, 80.0 - 1e-6)
        self.assertEqual(len(re.findall(r'class="tm"', rendered)), 12)
        self.assertEqual(len(re.findall(r'class="tc"', rendered)), 12)

    @unittest.skipUnless(shutil.which('node'), 'optional JavaScript renderer check needs Node')
    def test_dark_mode_css_and_theme_toggle_are_wired(self):
        import report
        run = {'n': 1, 'at': 1700000000, 'ledger': [['A', 'a']], 'rows': {'A': 'PASS'}, 'cases': {}}
        page = report.render_html(report.build([run]), report.LABELS['vi'], 'vi', 'shop')
        self.assertIn(':root[data-theme="dark"]', page)
        self.assertIn('@media (prefers-color-scheme:dark)', page)
        self.assertNotIn('goalrun', page.lower())
        data = page.split('<script type="application/json" id="report-data">')[1].split('</script>')[0]
        script = page.split('<script>')[1].split('</script>')[0]
        harness = '''
const data=JSON.parse(process.argv[1]);
const attrs={},store={};
const btn={attrs:{},setAttribute(k,v){this.attrs[k]=v}};
const root={setAttribute(k,v){attrs[k]=v},getAttribute(k){return attrs[k]||null},removeAttribute(k){delete attrs[k]}};
const elements={app:{},pv:{style:{},classList:{toggle(){}}},'theme-toggle':btn};
global.localStorage={getItem(k){return store[k]||null},setItem(k,v){store[k]=v}};
global.matchMedia=()=>({matches:false,addEventListener(){}});
global.document={documentElement:root,getElementById(id){return id==='report-data'?{textContent:JSON.stringify(data)}:elements[id]},
 querySelector(){return {}},querySelectorAll(){return []},addEventListener(){}};
''' + script + '''
const before={theme:attrs['data-theme']||null,text:btn.attrs['aria-label'],pressed:btn.attrs['aria-pressed']};
btn.onclick();
const afterDark={theme:attrs['data-theme']||null,text:btn.attrs['aria-label'],pressed:btn.attrs['aria-pressed'],saved:store['report-theme']};
btn.onclick();
const afterLight={theme:attrs['data-theme']||null,text:btn.attrs['aria-label'],pressed:btn.attrs['aria-pressed'],saved:store['report-theme']};
console.log(JSON.stringify({before,afterDark,afterLight}));
'''
        res = json.loads(subprocess.run(['node', '-e', harness, data], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(res['before'], {'theme': None, 'text': 'Chế độ tối', 'pressed': 'false'})
        self.assertEqual(res['afterDark'], {'theme': 'dark', 'text': 'Chế độ sáng', 'pressed': 'true', 'saved': 'dark'})
        self.assertEqual(res['afterLight'], {'theme': 'light', 'text': 'Chế độ tối', 'pressed': 'false', 'saved': 'light'})


if __name__ == '__main__':
    unittest.main()
