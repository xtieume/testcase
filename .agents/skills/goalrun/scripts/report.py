"""Run history, evidence and the goalrun report — built from data, no model involved.

Every named command (`--run ID ...`) appends one numbered run (R1, R2, ...) to
`.testcases/runs/<id>/history.jsonl`: the row statuses it measured, the test cases and the
evidence kinds `testcases.md` declares for them, and the files the checks left in
`$GOALRUN_ARTIFACTS`. Only the two latest runs keep their files.

`report` turns that history into one HTML page (or Markdown) and `evidence` lists what each
test case has and lacks. A language other than English reads `translations.<lang>.json`; the
strings nobody has translated yet are written there empty, and shown in English meanwhile.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import goalrun
from run_store import Store

KEEP_RUNS = 2
MEASURED = ('PASS', 'FAIL', 'WAIT')
VERDICT = {'VERIFIED': 'VER', 'HOLLOW': 'HOL', 'SKIPPED': 'UNV'}
# a declared kind is satisfied by a file with one of these extensions; any other kind
# (PDF, CSV, HAR...) by a file whose extension is the kind itself; FILE by any file
KIND_EXT = {'IMG': {'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'avif'},
            'VID': {'mp4', 'webm', 'mov', 'mkv'},
            'LOG': {'log', 'txt', 'out'},
            'API': {'http', 'har', 'json'}}
TEXT_EXT = {'log', 'txt', 'out', 'http', 'har', 'json', 'csv', 'tsv', 'xml', 'yaml', 'yml', 'md'}
NO_EVIDENCE = {'', '-', '—', 'none', 'n/a', 'na'}
TEMPLATE = Path(__file__).resolve().parent.parent / 'assets' / 'report.html'

LABELS = {
    'en': {
        'title': 'Report', 'run': 'Run', 'runs_of': 'of', 'generated': 'generated',
        'theme_dark': 'Dark mode', 'theme_light': 'Light mode',
        'verdict': 'Verdict', 'done': 'DONE', 'not_done': 'NOT DONE',
        'before_after': 'Before and after', 'every_run': 'Every run', 'by_area': 'By area',
        'attention': 'Needs attention', 'all_rows': 'All requirements', 'metric': 'Metric',
        'time': 'Time', 'commit': 'Commit', 'why': 'Why', 'requirement': 'Requirement',
        'evidence_col': 'Evidence', 'before': 'before', 'after': 'after',
        'fixed': 'fixed', 'regressed': 'regressed', 'new_rows': 'new', 'removed_rows': 'removed',
        'removed_since': 'Removed since',
        'all': 'All', 'changed': 'Changed', 'missing_filter': 'Evidence missing',
        'search': 'Search ID or text', 'missing': 'missing', 'none_yet': 'Not in this run',
        'pin_hint': 'click to pin', 'pinned': 'pinned · Esc or click outside to close',
        'w_fail': 'check fails', 'w_hol': 'check stays green when the code is broken on purpose',
        'w_wait': 'waits for a person to sign', 'w_unv': 'pass, not verified by a break yet',
        'w_missing': 'miss evidence', 'w_regressed': 'passed in the previous run',
        'demo': 'can be demoed now', 'reached': 'pass',
        'legend': {'REQ': 'requirement (ledger row)', 'TC': 'test case',
                   'PASS': 'check passes', 'FAIL': 'check fails',
                   'VER': 'verified: breaking the code turns the check red',
                   'HOL': 'hollow: breaking the code leaves the check green',
                   'UNV': 'passes, not verified yet', 'WAIT': 'waits for a person',
                   'MAN': 'manual row', 'R': 'run (R5 = run 5)'},
        'why_regressed': 'Regressed since', 'why_fail': 'Check fails',
        'why_hol': 'Check stays green under its break', 'why_wait': 'Needs a person',
        'why_missing': 'evidence missing',
        'b_filtered': 'filtered view (--only) — not the whole ledger',
        'b_subset': 'latest run measured a subset or no rows — run the whole ledger',
        'b_exit_nonzero': 'latest command exited nonzero',
        'b_stale': 'workspace, inputs or owner changed after the latest run — rerun checks',
        'b_history_gap': 'latest command was not recorded in history — rerun checks',
        'b_empty': 'no requirements in ledger',
        'b_proof_missing': 'no whole-ledger --verify has passed yet — run --verify',
        'b_proof_invalidated': 'a run after the last --verify failed or changed inputs — rerun --verify',
        'b_proof_ownership': 'the run was taken over by another owner after the last --verify — rerun --verify',
        'b_proof_format': 'the last --verify was recorded in an older format — rerun --verify',
        'b_proof_runtime': 'checker or environment changed since the last --verify — rerun --verify',
        'b_proof_source': 'workspace source changed since the last --verify — rerun --verify',
        'b_proof_run-inputs': 'ledger, requirements, signoffs, waivers or test cases changed since the last --verify — rerun --verify',
        'b_proof_spec': 'spec changed since the last --verify — rerun --verify',
    },
    'vi': {
        'title': 'Báo cáo', 'run': 'Lần chạy', 'runs_of': '/', 'generated': 'tạo lúc',
        'theme_dark': 'Chế độ tối', 'theme_light': 'Chế độ sáng',
        'verdict': 'Kết luận', 'done': 'XONG', 'not_done': 'CHƯA XONG',
        'before_after': 'Trước và sau', 'every_run': 'Mọi lần chạy', 'by_area': 'Theo nhóm',
        'attention': 'Cần xử lý', 'all_rows': 'Tất cả requirement', 'metric': 'Chỉ số',
        'time': 'Thời gian', 'commit': 'Commit', 'why': 'Lý do', 'requirement': 'Requirement',
        'evidence_col': 'Bằng chứng', 'before': 'trước', 'after': 'sau',
        'fixed': 'đã sửa', 'regressed': 'hỏng lại', 'new_rows': 'mới', 'removed_rows': 'đã xóa',
        'removed_since': 'Đã xóa so với',
        'all': 'Tất cả', 'changed': 'Thay đổi', 'missing_filter': 'Thiếu bằng chứng',
        'search': 'Tìm theo ID hoặc nội dung', 'missing': 'thiếu', 'none_yet': 'Chưa có ở lần chạy này',
        'pin_hint': 'bấm để ghim', 'pinned': 'đã ghim · Esc hoặc bấm ra ngoài để đóng',
        'w_fail': 'check không đạt', 'w_hol': 'phá code mà check vẫn xanh',
        'w_wait': 'chờ người duyệt', 'w_unv': 'PASS nhưng chưa kiểm chứng',
        'w_missing': 'thiếu bằng chứng', 'w_regressed': 'đã đạt ở lần chạy trước',
        'demo': 'demo được ngay', 'reached': 'đạt',
        'legend': {'REQ': 'requirement (dòng ledger)', 'TC': 'test case',
                   'PASS': 'check đạt', 'FAIL': 'check không đạt',
                   'VER': 'đã kiểm chứng: phá code thì check đỏ',
                   'HOL': 'rỗng: phá code mà check vẫn xanh',
                   'UNV': 'đạt nhưng chưa kiểm chứng', 'WAIT': 'cần người duyệt',
                   'MAN': 'dòng kiểm tay', 'R': 'lần chạy (R5 = lần 5)'},
        'why_regressed': 'Hỏng lại so với', 'why_fail': 'Check không đạt',
        'why_hol': 'Phá code mà check vẫn xanh', 'why_wait': 'Cần người duyệt',
        'why_missing': 'thiếu bằng chứng',
        'b_filtered': 'chỉ xem một phần (--only) — chưa đủ toàn bộ ledger',
        'b_subset': 'lần chạy gần nhất chỉ đo một phần hoặc chưa đo dòng nào — cần chạy toàn bộ ledger',
        'b_exit_nonzero': 'lệnh gần nhất thoát khác 0',
        'b_stale': 'code, đầu vào hoặc người phụ trách đã thay đổi sau lần chạy gần nhất — cần chạy lại',
        'b_history_gap': 'lệnh gần nhất chưa được ghi vào history — cần chạy lại',
        'b_empty': 'ledger chưa có requirement nào',
        'b_proof_missing': 'chưa có lần --verify toàn bộ ledger nào đạt — cần chạy --verify',
        'b_proof_invalidated': 'một lần chạy sau --verify gần nhất bị lỗi hoặc đổi đầu vào — cần chạy lại --verify',
        'b_proof_ownership': 'lần chạy đã được chủ khác tiếp quản sau --verify gần nhất — cần chạy lại --verify',
        'b_proof_format': '--verify gần nhất được ghi theo định dạng cũ — cần chạy lại --verify',
        'b_proof_runtime': 'công cụ kiểm tra hoặc môi trường đã đổi sau --verify gần nhất — cần chạy lại --verify',
        'b_proof_source': 'mã nguồn đã đổi sau --verify gần nhất — cần chạy lại --verify',
        'b_proof_run-inputs': 'ledger, requirement, chữ ký duyệt, miễn trừ hoặc test case đã đổi sau --verify gần nhất — cần chạy lại --verify',
        'b_proof_spec': 'spec đã đổi sau --verify gần nhất — cần chạy lại --verify',
    },
}


# --- reading the run's inputs ---------------------------------------------------------------
def _cells(line):
    return [c.strip() for c in line.strip().strip('|').split('|')]


def read_cases(path):
    """{TC id: {'req', 'evidence': [kinds]}}, read the way testcase's summarize.py reads tables:
    every table with a Priority column, else the biggest table with ID and Req columns. An
    auxiliary ID/Req table (a coverage map) never replaces the cases; a live ID twice is an error."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return {}
    separator = lambda line: set(line.replace('|', '').strip()) <= set('-: ')
    tables, block = [], []
    for line in text.splitlines() + ['']:
        if line.strip().startswith('|'):
            block.append(line)
            continue
        if len(block) > 2 and separator(block[1]):
            header = [c.lower() for c in _cells(block[0])]
            if 'id' in header and 'req' in header:
                tables.append((header, [dict(zip(header, _cells(l))) for l in block[2:] if not separator(l)]))
        block = []
    chosen = [t for t in tables if 'priority' in t[0]] or sorted(tables, key=lambda t: -len(t[1]))[:1]
    cases = {}
    for _, rows in chosen:
        for row in rows:
            tc = row.get('id', '')
            if not tc or 'OBSOLETE' in tc.upper() or 'OBSOLETE' in row.get('test case', '').upper():
                continue
            if tc in cases:
                raise ValueError(f'{path}: duplicate test case ID {tc} — every live case needs its own ID')
            kinds = [k.strip().upper() for k in re.split(r'[,;/+]', row.get('evidence', ''))]
            cases[tc] = {'req': row.get('req', ''), 'evidence': [k for k in kinds if k.lower() not in NO_EVIDENCE]}
    return cases


def _engine_read(read, path):
    """The engine's own parser, so history reads the ledger and requirements exactly as the
    checks and linters do. Only an absent file is empty; anything malformed is an error."""
    if not os.path.lexists(path):
        return []
    try:
        return read(path)
    except goalrun.Misuse as e:
        raise ValueError(str(e)) from e


def read_ledger(path):
    return [[r.id, r.what, r.check.startswith('MANUAL:')] for r in _engine_read(goalrun.load, path)]


def read_reqs(path):
    return _engine_read(goalrun.read_requirements, path)


def _req_id(line):
    return line.partition(':')[0].strip()


def _commit(root):
    try:
        out = subprocess.run(['git', '-C', root, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ''
    except (OSError, subprocess.SubprocessError):
        return ''


# --- recording one run ----------------------------------------------------------------------
def load_history(run_dir, safe=None):
    return Store(run_dir).reports(run_dir, safe).history()


def record(view, result, root, safe=None):
    """Append this command's outcome as the next numbered run and file its artifacts."""
    paths = view['paths']
    run_dir = paths['run_dir']
    argv = result.get('argv') or []
    has_flag = lambda flag: any(a == flag or a.startswith(flag + '=') for a in argv)
    is_verify = result['verify_scope'] is not None if 'verify_scope' in result else has_flag('--verify')
    is_only = result['only_scope'] is not None if 'only_scope' in result else has_flag('--only')
    subset_verify = (bool(result['verify_scope']) if 'verify_scope' in result
                     else has_flag('--verify') and not result.get('whole_ledger_verified'))
    ledger = read_ledger(os.path.join(paths['goalrun_dir'], 'ledger.tsv'))
    reqs = read_reqs(os.path.join(paths['goalrun_dir'], 'reqs.txt'))
    cases = read_cases(paths['testcases'])
    covered = {False: set(), True: set()}
    for row_entry in ledger:
        covered[bool(row_entry[2])].update(r.casefold() for r in _reqs_of(row_entry[0], row_entry[1], reqs))
    # staged manual captures belong only to cases every covered row of which is manual: a case
    # shared with an automated row must get its capture from that row's check
    manual_tcs = {tc for tc, c in cases.items()
                  if _case_reqs(c.get('req', '')) & covered[True] and not _case_reqs(c.get('req', '')) & covered[False]}
    entry = {'at': result.get('at') or time.time(), 'commit': _commit(root),
             'evidence_id': result.get('id'),
             'mode': 'verify' if is_verify else 'only' if is_only else 'all',
             'subset': is_only or subset_verify or not result.get('rows'),
             'exit_code': result.get('exit_code'),
             'fingerprint': result.get('fingerprint'), 'inputs_changed': result.get('inputs_changed', False),
             'rows': {k: v.get('status') for k, v in (result.get('rows') or {}).items()},
             'goal': view.get('manifest', {}).get('goal') or view.get('goal') or '',
             'ledger': ledger, 'reqs': reqs, 'cases': cases}
    return Store(root).reports(run_dir, safe).record(entry, KEEP_RUNS, manual_tcs=manual_tcs)


# --- the model the page and the Markdown are drawn from -------------------------------------
def kind_matches(kind, rel):
    ext = rel.rsplit('.', 1)[-1].lower() if '.' in rel.split('/')[-1] else ''
    if kind == 'FILE':
        return True
    return ext in KIND_EXT.get(kind, {kind.lower()})


def _case_reqs(req_cell):
    return {part.strip().casefold() for part in re.split(r'[,;/+]', req_cell or '') if part.strip()}


def _reqs_of(row_id, what, reqs):
    ids = [_req_id(r) for r in reqs if _req_id(r)]
    found = [r for r in ids if re.search(rf'(?<![\w.-]){re.escape(r)}(?![\w.-])',
                                         f'{row_id} {what}', re.IGNORECASE)]
    return found or [row_id]


def _evidence(run, tcs, kinds_of, capture=None):
    """[(tc, kind, file or None)] for one run: one entry per declared kind of each test case."""
    out = []
    files = run.get('artifacts', {}) if run else {}
    for tc in tcs:
        for kind in kinds_of.get(tc, []):
            match = {'file': None}
            for rel in files.get(tc, []):
                if kind_matches(kind, rel):
                    found = capture(run['n'], rel) if capture else {'file': f"artifacts/R{run['n']}/{rel}"}
                    if found:
                        match = found
                        break
            out.append(dict(match, tc=tc, kind=kind))
    return out


def build(runs, evidence=False, only=None, run_dir=None, safe=None, files=None, rel_base=None, run_state=None):
    """run_state is what `inspect` reports (run_cli.evidence_view): with it, the verdict honours the
    same evidence and proof staleness, so the page can never say DONE while inspect says stale."""
    if run_dir is not None and files is None:
        files = Store(run_dir).reports(run_dir, safe)
        with files.lock():
            return build(runs, evidence, only, run_dir, safe, files, rel_base, run_state)
    captures = {}
    def capture(n, rel):
        key = n, rel
        if key not in captures:
            captures[key] = files.capture(n, rel, rel_base or run_dir,
                                          include_text=evidence and rel.rsplit('.', 1)[-1].lower() in TEXT_EXT)
        return captures[key]
    state, states = {}, []
    previous_fingerprint = None
    for run in runs:
        state = {k: dict(v) for k, v in state.items()}
        fingerprint = run.get('fingerprint')
        if not fingerprint or fingerprint != previous_fingerprint or run.get('inputs_changed'):
            for cur in state.values():
                cur['verify'] = ''
        previous_fingerprint = fingerprint
        for row_id, status in (run.get('rows') or {}).items():
            cur = state.setdefault(row_id, {'status': '—', 'verify': ''})
            if status in MEASURED:
                if cur['status'] not in ('—', status):
                    cur['verify'] = ''  # proven against other behaviour: verify again
                cur['status'] = status
            elif status:
                cur['verify'] = '' if run.get('inputs_changed') else VERDICT.get(status, status)
                cur['status'] = 'PASS'
        states.append(state)
    last = runs[-1] if runs else {'ledger': [], 'reqs': [], 'cases': {}}
    selected = only is not None
    ids = only.split(',') if isinstance(only, str) else (only or [])
    wanted = {s.strip() for s in ids if s.strip()}
    if selected and not wanted:
        raise ValueError('--only: select at least one row ID')
    unknown = wanted - {e[0] for e in last.get('ledger') or []}
    if unknown:
        raise ValueError('--only: unknown row ID(s): ' + ', '.join(sorted(unknown)))
    rows, summaries, views_by_run = [], [], []

    def row_view(entry, run_index, validate_files=True):
        row_id, what = entry[0], entry[1]
        manual = len(entry) > 2 and entry[2]
        run = runs[run_index]
        reqs = {r.casefold() for r in _reqs_of(row_id, what, run.get('reqs') or [])}
        cases = run.get('cases') or {}
        tcs = sorted(tc for tc, c in cases.items() if _case_reqs(c.get('req', '')) & reqs)
        kinds = {tc: cases[tc].get('evidence', []) for tc in tcs}
        st = dict(states[run_index].get(row_id, {'status': '—', 'verify': ''}))
        if st['status'] == 'PASS' and not st['verify']:
            st['verify'] = 'MAN' if manual else 'UNV'
        if st['status'] == 'WAIT' or manual:
            st['verify'] = 'MAN'  # signed by a person, never proven by a planted break
        ev = _evidence(run, tcs, kinds, capture if files is not None and validate_files else None)
        return {'status': st['status'], 'verify': st['verify'], 'tcs': tcs, 'ev': ev,
                'have': sum(1 for e in ev if e['file']), 'need': len(ev)}

    for i, run in enumerate(runs):
        # Retention intentionally removes older files; their recorded counts remain history.
        retained = run['n'] >= last.get('n', 0) - KEEP_RUNS + 1
        view_by_id = {e[0]: row_view(e, i, validate_files=retained) for e in run.get('ledger') or []
                      if not selected or e[0] in wanted}
        views_by_run.append(view_by_id)
        views = list(view_by_id.values())
        count = lambda f: sum(1 for v in views if f(v))
        summaries.append({
            'n': run['n'], 'at': run.get('at'), 'time': _time(run.get('at')), 'commit': run.get('commit', ''), 'mode': run.get('mode', ''),
            'req': len(views), 'tc': len({tc for v in views for tc in v['tcs']}),
            'pass': count(lambda v: v['status'] == 'PASS'), 'fail': count(lambda v: v['status'] == 'FAIL'),
            'wait': count(lambda v: v['status'] == 'WAIT'), 'ver': count(lambda v: v['verify'] == 'VER'),
            'hol': count(lambda v: v['verify'] == 'HOL'), 'unv': count(lambda v: v['verify'] == 'UNV'),
            'have': sum(v['have'] for v in views), 'need': sum(v['need'] for v in views),
            'missing': count(lambda v: v['have'] < v['need'])})
    previous = views_by_run[-2] if len(views_by_run) > 1 else {}
    for entry in last.get('ledger') or []:
        if selected and entry[0] not in wanted:
            continue
        now = views_by_run[-1][entry[0]]
        prev = previous.get(entry[0])
        row = {'id': entry[0], 'what': entry[1], 'area': entry[0].split('-')[0] if '-' in entry[0] else '',
               'tc': len(now['tcs']), 'have': now['have'], 'need': now['need'],
               'now': {'status': now['status'], 'verify': now['verify']},
               'unproven': now['status'] == 'PASS' and now['verify'] not in ('VER', 'MAN'),
               'prev': {'status': prev['status'], 'verify': prev['verify']} if prev else None}
        if evidence:
            row['ev_now'], row['ev_prev'] = now['ev'], prev['ev'] if prev else []
        rows.append(row)
    removed = []
    if len(runs) > 1:
        current_ids = {e[0] for e in last.get('ledger') or []}
        for entry in runs[-2].get('ledger') or []:
            if entry[0] in current_ids or (selected and entry[0] not in wanted):
                continue
            prev = previous.get(entry[0])
            removed.append({'id': entry[0], 'what': entry[1],
                            'prev': {'status': prev['status'], 'verify': prev['verify']} if prev else None})
    cur = summaries[-1] if summaries else {}
    blockers = []
    if selected:
        blockers.append('filtered')
    if last.get('subset') or last.get('mode') == 'only' or not last.get('rows'):
        blockers.append('subset')
    if last.get('exit_code', 0) != 0:
        blockers.append('exit_nonzero')
    state_of = run_state or {}
    if state_of.get('evidence_stale'):
        blockers.append('stale')
    last_evidence = state_of.get('last_evidence')
    if last_evidence is not None:
        recorded_id, latest_id = last.get('evidence_id'), last_evidence.get('id')
        if recorded_id and latest_id:
            gap = recorded_id != latest_id
        else:
            gap = last_evidence.get('at') is not None and last.get('at') != last_evidence.get('at')
        if gap:
            blockers.append('history_gap')
    if not rows:
        blockers.append('empty')
    reasons = state_of.get('proof_stale_because') or (['missing'] if state_of.get('proof_stale') else [])
    blockers += ['proof_' + reason for reason in reasons]
    done = (not blockers
            and all(r['now']['status'] == 'PASS' and r['now']['verify'] in ('VER', 'MAN') for r in rows)
            and (not evidence or not cur.get('missing')))
    items = [dict(e, row=row_id) for row_id, view in (views_by_run[-1] if views_by_run else {}).items()
             for e in view['ev']]
    evidence_result = {'items': items, 'have': cur.get('have', 0), 'need': cur.get('need', 0),
                       'missing': cur.get('need', 0) - cur.get('have', 0)}
    return {'runs': summaries, 'rows': rows, 'removed': removed, 'evidence': evidence, 'done': done, 'blockers': blockers,
            'evidence_result': evidence_result,
            'goal': last.get('goal', ''), 'n': cur.get('n'), 'prev_n': summaries[-2]['n'] if len(summaries) > 1 else None}


# --- language ---------------------------------------------------------------------------------
def _flatten(labels, prefix=''):
    for k, v in labels.items():
        if isinstance(v, dict):
            yield from _flatten(v, f'{prefix}{k}.')
        else:
            yield f'{prefix}{k}', v


def translate(model, lang, run_dir, safe=None, files=None):
    """Labels: built in for en/vi, else from the cache. Content (requirement text, goal): the cache.
    Returns (labels, untranslated count, cache path or None)."""
    base_lang = (lang or 'en').split('-', 1)[0].lower()
    if lang != 'en' and files is None:
        files = Store(run_dir).reports(run_dir, safe)
        with files.lock():
            return translate(model, lang, run_dir, safe, files)
    labels = json.loads(json.dumps(LABELS.get(lang, LABELS.get(base_lang, LABELS['en']))))
    if lang == 'en':
        return labels, 0, None
    name = f'translations.{lang.lower()}.json'
    path = files.path(name)
    try:
        cache = json.loads(files.read_text(name))
    except FileNotFoundError:
        cache = {}
    except ValueError as e:
        raise ValueError(f'{path}: invalid translation cache: {e}') from e
    if not isinstance(cache, dict):
        raise ValueError(f'{path}: translation cache must be an object')
    sources = ([r['what'] for r in model['rows']]
               + [r['what'] for r in model.get('removed') or []]
               + ([model['goal']] if model['goal'] else []))
    builtin_labels = lang in LABELS or base_lang in LABELS
    if not builtin_labels:
        sources += [v for _, v in _flatten(LABELS['en'])]
    changed = False
    for s in sources:
        if s and s not in cache:
            cache[s] = ''
            changed = True
    if changed:
        files.write_text(name, json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    tr = lambda s: cache.get(s) or s
    for r in model['rows']:
        r['what'] = tr(r['what'])
    for r in model.get('removed') or []:
        r['what'] = tr(r['what'])
    model['goal'] = tr(model['goal'])
    if not builtin_labels:
        def walk(d):
            return {k: walk(v) if isinstance(v, dict) else tr(v) for k, v in d.items()}
        labels = walk(labels)
    return labels, sum(1 for s in set(sources) if s and not cache.get(s)), path


# --- output -----------------------------------------------------------------------------------
def _time(ts):
    if not ts:
        return ''
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return ''


def render_html(model, labels, lang, run_id):
    data = dict(model, labels=labels, lang=lang, run_id=run_id, generated_time=_time(time.time()))
    payload = json.dumps(data, ensure_ascii=False).replace('<', '\\u003c')
    page = TEMPLATE.read_text(encoding='utf-8')
    return page.replace('__LANG__', lang).replace('/*__REPORT_DATA__*/null', payload)


def render_md(model, labels, run_id, base=None):
    """base: the directory evidence paths are relative to when the Markdown has no file of its own."""
    L = labels
    out = [f"# {L['title']}: {run_id}", '',
           f"**{L['done'] if model['done'] else L['not_done']}** · R{model['n']}"
           + (f" · {L['before_after']}: R{model['prev_n']} → R{model['n']}" if model['prev_n'] else ''), '']
    if model.get('blockers'):
        out += ['> ' + ' · '.join(L.get('b_' + k, k) for k in model['blockers']), '']
    runs = model['runs']
    if runs:
        cur, prev = runs[-1], runs[-2] if len(runs) > 1 else None
        out += [f"| {L['metric']} | " + (f"R{prev['n']} | " if prev else '') + f"R{cur['n']} |",
                '|---|' + ('---|' if prev else '') + '---|']
        for key, name in (('req', 'REQ'), ('tc', 'TC'), ('pass', 'PASS'), ('fail', 'FAIL'), ('wait', 'WAIT'),
                          ('ver', 'VER'), ('hol', 'HOL'), ('unv', 'UNV')):
            out.append(f'| {name} | ' + (f'{prev[key]} | ' if prev else '') + f'{cur[key]} |')
        if model['evidence']:
            out.append('| ' + L['evidence_col'] + ' | ' + (f"{prev['have']}/{prev['need']} | " if prev else '')
                       + f"{cur['have']}/{cur['need']} |")
        out.append('')
    head = ['ID'] + ([f"R{model['prev_n']}"] if model['prev_n'] else []) + [f"R{model['n']}", 'VER', 'TC']
    head += [L['evidence_col']] if model['evidence'] else []
    head += [L['requirement']]
    out += ['| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)]
    md_cell = lambda text: ' '.join(str(text).split()).replace('|', '\\|')
    for r in model['rows']:
        cells = [md_cell(r['id'])] + ([(r['prev'] or {}).get('status', '—')] if model['prev_n'] else [])
        cells += [r['now']['status'], r['now']['verify'] or '—', str(r['tc'])]
        if model['evidence']:
            # src is relative to the output file; without one, point at the run directory
            found = [os.path.join(base, e['file']) if base else e.get('src', e['file'])
                     for e in r.get('ev_now') or [] if e['file']]
            cells.append(f"{r['have']}/{r['need']}" + (f" {L['missing']} {r['need'] - r['have']}" if r['have'] < r['need'] else '')
                         + ''.join(f' [{md_cell(e)}](<{md_cell(e)}>)' for e in dict.fromkeys(found)))
        cells.append(md_cell(r['what']))
        out.append('| ' + ' | '.join(cells) + ' |')
    for r in model.get('removed') or []:
        cells = [md_cell(r['id'])] + ([(r['prev'] or {}).get('status', '—')] if model['prev_n'] else [])
        cells += [L.get('removed_rows', 'removed').upper(), '—', '0']
        if model['evidence']:
            cells.append('—')
        cells.append(md_cell(r['what']))
        out.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(out) + '\n'


def evidence_lines(model):
    result = model['evidence_result']
    lines = [f"{e['row']}\t{e['tc']}\t{e['kind']}\t{'ok' if e['file'] else 'missing'}\t{e['file'] or '-'}"
             for e in result['items']]
    return lines, result['missing']


def command(store, run_id, action, fmt='html', lang='en', out=None, evidence=False, only=None,
            run_state=None):
    """`report` / `evidence` for one run. Returns the exit code. The CLI passes run_state, the
    run's `inspect` view; without it only the history gap is checked."""
    if not re.fullmatch(r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*', lang or ''):
        raise ValueError(f'--lang takes a language tag such as en, vi or pt-BR, not {lang!r}')
    if out is not None and not out.strip():
        raise ValueError('--out takes a file path or -')
    if evidence and fmt == 'html' and out == '-':
        raise ValueError('an evidence page links its captures relative to where it is saved: '
                         'give --out a file path, or use --format md')
    view = run_state or store.inspect(run_id)
    if run_state is None:
        run_state = {'last_evidence': view['checkpoint'].get('last_evidence')}
    files = store.reports(view['paths']['run_dir'])
    with files.lock():
        return _command(files, run_id, action, fmt, lang, out, evidence, only, run_state)


def _command(files, run_id, action, fmt, lang, out, evidence, only, run_state=None):
    run_dir = files.run_dir
    runs = files.history()
    if not runs:
        sys.stderr.write(f'no runs recorded for {run_id} yet: run its checks (--run {run_id} ...) first\n')
        return 1
    target = out or (None if fmt == 'md' else os.path.join(run_dir, 'report.html' if lang == 'en' else f'report.{lang}.html'))
    rel_base = os.path.realpath(os.path.dirname(os.path.abspath(target))) if target and target != '-' else run_dir
    model = build(runs, evidence=evidence or action == 'evidence', only=only,
                  run_dir=run_dir, files=files, rel_base=rel_base,
                  run_state=run_state)
    if action == 'evidence':
        lines, missing = evidence_lines(model)
        print('row\ttest case\tkind\tstate\tfile')
        print('\n'.join(lines) if lines else '(no test case declares evidence in testcases.md)')
        result = model['evidence_result']
        print(f"{result['have']}/{result['need']} present, {missing} missing")
        gap = 'history_gap' in model['blockers']
        stale = 'stale' in model['blockers']
        if gap:
            sys.stderr.write(f'latest command for {run_id} was not recorded in history — rerun checks\n')
        if stale:
            sys.stderr.write(f'workspace, inputs or owner changed after the latest run for {run_id} — rerun checks\n')
        return 1 if (missing or gap or stale) else 0
    labels, untranslated, cache = translate(model, lang, run_dir, files=files)
    if untranslated:
        sys.stderr.write(f'{untranslated} untranslated string(s) shown in English: fill them in {cache}, '
                         f'then run report again\n')
    text = (render_md(model, labels, run_id, base=None if target and target != '-' else run_dir)
            if fmt == 'md' else render_html(model, labels, lang, run_id))
    if target and target != '-':
        files.publish(target, text, external=out is not None)
        print(target)
    else:
        sys.stdout.write(text)
    missing = model['runs'][-1]['missing'] if evidence else 0
    gap = evidence and 'history_gap' in model['blockers']
    stale = evidence and 'stale' in model['blockers']
    if missing:
        sys.stderr.write(f'{missing} requirement(s) with evidence missing — see `evidence {run_id}`\n')
    if gap:
        sys.stderr.write(f'latest command for {run_id} was not recorded in history — rerun checks\n')
    if stale:
        sys.stderr.write(f'workspace, inputs or owner changed after the latest run for {run_id} — rerun checks\n')
    return 1 if (missing or gap or stale) else 0
