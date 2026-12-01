"""Run history, evidence and the HTML/Markdown report built from them (no AI involved)."""
import json
import os
from pathlib import Path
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
        self.root = Path(self.tmp.name)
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

    # --- history -----------------------------------------------------------------------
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

    # --- evidence command --------------------------------------------------------------
    def test_evidence_lists_have_and_missing_and_exits_one_when_anything_is_missing(self):
        self.ledger(cart='echo x > "$GOALRUN_ARTIFACTS/TC-CART-001.png"', price='true')
        self.run_checks(0)
        out = self.cli('evidence', 'shop', code=1)
        self.assertIn('TC-CART-001', out.stdout)
        self.assertIn('IMG', out.stdout)
        self.assertIn('missing', out.stdout)
        self.assertIn('TC-CART-002', out.stdout)


if __name__ == '__main__':
    unittest.main()
