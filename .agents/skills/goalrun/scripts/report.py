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
import shutil
import subprocess
import sys
import tempfile
import time

from run_store import RunError, Store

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
        'verdict': 'Verdict', 'done': 'DONE', 'not_done': 'NOT DONE',
        'before_after': 'Before and after', 'every_run': 'Every run', 'by_area': 'By area',
        'attention': 'Needs attention', 'all_rows': 'All requirements', 'metric': 'Metric',
        'time': 'Time', 'commit': 'Commit', 'why': 'Why', 'requirement': 'Requirement',
        'evidence_col': 'Evidence', 'before': 'before', 'after': 'after',
        'fixed': 'fixed', 'regressed': 'regressed', 'new_rows': 'new',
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
    },
    'vi': {
        'title': 'Báo cáo', 'run': 'Lần chạy', 'runs_of': '/', 'generated': 'tạo lúc',
        'verdict': 'Kết luận', 'done': 'XONG', 'not_done': 'CHƯA XONG',
        'before_after': 'Trước và sau', 'every_run': 'Mọi lần chạy', 'by_area': 'Theo nhóm',
        'attention': 'Cần xử lý', 'all_rows': 'Tất cả requirement', 'metric': 'Chỉ số',
        'time': 'Thời gian', 'commit': 'Commit', 'why': 'Lý do', 'requirement': 'Requirement',
        'evidence_col': 'Bằng chứng', 'before': 'trước', 'after': 'sau',
        'fixed': 'đã sửa', 'regressed': 'hỏng lại', 'new_rows': 'mới',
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
    },
}


# --- reading the run's inputs ---------------------------------------------------------------
def _cells(line):
    return [c.strip() for c in line.strip().strip('|').split('|')]


def read_cases(path):
    """{TC id: {'req', 'evidence': [kinds]}} from every table with ID and Req columns."""
    cases = {}
    try:
        lines = Path(path).read_text(encoding='utf-8-sig').splitlines()
    except OSError:
        return cases
    header = None
    for i, line in enumerate(lines):
        if not line.strip().startswith('|'):
            header = None
            continue
        cells = _cells(line)
        if header is None:
            low = [c.lower() for c in cells]
            if 'id' in low and 'req' in low and i + 1 < len(lines) and \
                    set(lines[i + 1].replace('|', '').strip()) <= set('-: '):
                header = low
            continue
        if set(line.replace('|', '').strip()) <= set('-: '):
            continue
        row = dict(zip(header, cells))
        tc = row.get('id', '')
        if not tc or 'OBSOLETE' in tc.upper() or 'OBSOLETE' in row.get('test case', '').upper():
            continue
        kinds = [k.strip().upper() for k in re.split(r'[,;/+]', row.get('evidence', ''))]
        cases[tc] = {'req': row.get('req', ''), 'evidence': [k for k in kinds if k.lower() not in NO_EVIDENCE]}
    return cases


def read_ledger(path):
    rows = []
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except OSError:
        return rows
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        cells = line.split('\t')
        manual = len(cells) > 2 and cells[2].strip().startswith('MANUAL:')
        rows.append([cells[0].strip(), cells[1].strip() if len(cells) > 1 else '', manual])
    return rows


def read_lines(path):
    try:
        return [l.strip() for l in Path(path).read_text(encoding='utf-8-sig').splitlines()
                if l.strip() and not l.lstrip().startswith('#')]
    except OSError:
        return []


def artifacts_dir(run_dir):
    return os.path.join(run_dir, 'artifacts')


def _tc_of(rel):
    first = rel.split('/')[0]
    return first if '/' in rel else first.split('.')[0]


def _commit(root):
    try:
        out = subprocess.run(['git', '-C', root, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ''
    except (OSError, subprocess.SubprocessError):
        return ''


# --- recording one run ----------------------------------------------------------------------
def load_history(run_dir, safe=None):
    safe = safe or Store(run_dir)._safe
    path = safe(os.path.join(run_dir, 'history.jsonl'))
    try:
        return [json.loads(l) for l in Path(path).read_text(encoding='utf-8').splitlines() if l.strip()]
    except FileNotFoundError:
        return []
    except ValueError as e:
        raise ValueError(f'{path}: {e}') from e


def _atomic_text(path, text, safe):
    """Readers see the old complete file or the new complete file, never a torn write."""
    path = safe(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=os.path.dirname(path),
                                         delete=False) as stream:
            temporary = stream.name
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        safe(path)
        os.replace(temporary, path)
        temporary = None
        Store._sync_dir(os.path.dirname(path))
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def record(view, result, root, safe=None):
    """Append this command's outcome as the next numbered run and file its artifacts."""
    paths = view['paths']
    run_dir = paths['run_dir']
    safe = safe or Store(root)._safe
    history = load_history(run_dir, safe)
    n = len(history) + 1
    store = safe(artifacts_dir(run_dir))
    current, target = safe(os.path.join(store, 'current')), safe(os.path.join(store, f'R{n}'))
    files = {}
    if os.path.exists(target):
        raise ValueError(f'artifact target already exists: {target}; reconcile the orphan before recording')
    has_captures = os.path.isdir(current) and bool(os.listdir(current))
    if has_captures:
        # Validate every capture before moving: a rejected symlink must not strand R<n>.
        for base, dirs, names in os.walk(current):
            for name in dirs:
                safe(os.path.join(base, name))
            for name in sorted(names):
                rel = os.path.relpath(safe(os.path.join(base, name)), current).replace(os.sep, '/')
                files.setdefault(_tc_of(rel), []).append(rel)
    argv = result.get('argv') or []
    has_flag = lambda flag: any(a == flag or a.startswith(flag + '=') for a in argv)
    entry = {'n': n, 'at': result.get('at') or time.time(), 'commit': _commit(root),
             'mode': 'verify' if has_flag('--verify') else 'only' if has_flag('--only') else 'all',
             'subset': has_flag('--only') or (has_flag('--verify') and not result.get('whole_ledger_verified')),
             'exit_code': result.get('exit_code'),
             'fingerprint': result.get('fingerprint'), 'inputs_changed': result.get('inputs_changed', False),
             'rows': {k: v.get('status') for k, v in (result.get('rows') or {}).items()},
             'goal': view.get('manifest', {}).get('goal') or view.get('goal') or '',
             'ledger': read_ledger(os.path.join(paths['goalrun_dir'], 'ledger.tsv')),
             'reqs': read_lines(os.path.join(paths['goalrun_dir'], 'reqs.txt')),
             'cases': read_cases(paths['testcases']),
             'artifacts': {k: sorted(v) for k, v in sorted(files.items())}}
    text = ''.join(json.dumps(item, ensure_ascii=False, sort_keys=True) + '\n' for item in history + [entry])
    filed = False
    try:
        if has_captures:
            os.rename(current, target)
            filed = True
        os.makedirs(current, exist_ok=True)
        _atomic_text(os.path.join(run_dir, 'history.jsonl'), text, safe)
    except (OSError, ValueError, RunError):
        # A failure before publication leaves the old history and fresh captures retryable.
        # If directory fsync failed after replace, the entry is already visible: keep its files.
        if filed and load_history(run_dir, safe) == history:
            if os.path.exists(current):
                os.rmdir(safe(current))
            os.rename(safe(target), current)
        raise
    for name in os.listdir(store):
        if re.fullmatch(r'R\d+', name) and int(name[1:]) < n - KEEP_RUNS + 1:
            shutil.rmtree(safe(os.path.join(store, name)), ignore_errors=True)
    return entry


# --- the model the page and the Markdown are drawn from -------------------------------------
def kind_matches(kind, rel):
    ext = rel.rsplit('.', 1)[-1].lower() if '.' in rel.split('/')[-1] else ''
    if kind == 'FILE':
        return True
    return ext in KIND_EXT.get(kind, {kind.lower()})


def _reqs_of(row_id, what, reqs):
    found = [r for r in reqs if re.search(rf'(?<![\w.-]){re.escape(r)}(?![\w.-])',
                                        f'{row_id} {what}', re.IGNORECASE)]
    return found or [row_id]


def _evidence(run, tcs, kinds_of, run_dir=None, safe=None):
    """[(tc, kind, file or None)] for one run: one entry per declared kind of each test case."""
    out = []
    files = run.get('artifacts', {}) if run else {}
    for tc in tcs:
        for kind in kinds_of.get(tc, []):
            match = None
            for rel in files.get(tc, []):
                candidate = f"artifacts/R{run['n']}/{rel}"
                full = safe(os.path.join(run_dir, candidate)) if run_dir is not None else None
                if kind_matches(kind, rel) and (full is None or os.path.isfile(full)):
                    match = candidate
                    break
            out.append({'tc': tc, 'kind': kind, 'file': match})
    return out


def build(runs, evidence=False, only=None, run_dir=None, safe=None):
    safe = safe or (Store(run_dir)._safe if run_dir is not None else None)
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
                if status == 'VERIFIED':
                    cur['status'] = 'PASS'
        states.append(state)
    last = runs[-1] if runs else {'ledger': [], 'reqs': [], 'cases': {}}
    wanted = set(only or [])
    unknown = wanted - {e[0] for e in last.get('ledger') or []}
    if unknown:
        raise ValueError('--only: unknown row ID(s): ' + ', '.join(sorted(unknown)))
    rows, summaries = [], []

    def row_view(entry, run_index, validate_files=True):
        row_id, what = entry[0], entry[1]
        manual = len(entry) > 2 and entry[2]
        run = runs[run_index]
        reqs = {r.casefold() for r in _reqs_of(row_id, what, run.get('reqs') or [])}
        cases = run.get('cases') or {}
        tcs = sorted(tc for tc, c in cases.items() if c.get('req', '').casefold() in reqs)
        kinds = {tc: cases[tc].get('evidence', []) for tc in tcs}
        st = dict(states[run_index].get(row_id, {'status': '—', 'verify': ''}))
        if st['status'] == 'PASS' and not st['verify']:
            st['verify'] = 'MAN' if manual else 'UNV'
        if st['status'] == 'WAIT' or manual:
            st['verify'] = st['verify'] if st['verify'] in ('VER',) else 'MAN'
        ev = _evidence(run, tcs, kinds, run_dir if validate_files else None, safe)
        return {'status': st['status'], 'verify': st['verify'], 'tcs': tcs, 'ev': ev,
                'have': sum(1 for e in ev if e['file']), 'need': len(ev)}

    for i, run in enumerate(runs):
        # Retention intentionally removes older files; their recorded counts remain history.
        retained = run['n'] >= last.get('n', 0) - KEEP_RUNS + 1
        views = [row_view(e, i, validate_files=retained) for e in run.get('ledger') or []
                 if not wanted or e[0] in wanted]
        count = lambda f: sum(1 for v in views if f(v))
        summaries.append({
            'n': run['n'], 'at': run.get('at'), 'time': _time(run.get('at')), 'commit': run.get('commit', ''), 'mode': run.get('mode', ''),
            'req': len(views), 'tc': len({tc for v in views for tc in v['tcs']}),
            'pass': count(lambda v: v['status'] == 'PASS'), 'fail': count(lambda v: v['status'] == 'FAIL'),
            'wait': count(lambda v: v['status'] == 'WAIT'), 'ver': count(lambda v: v['verify'] == 'VER'),
            'hol': count(lambda v: v['verify'] == 'HOL'), 'unv': count(lambda v: v['verify'] == 'UNV'),
            'have': sum(v['have'] for v in views), 'need': sum(v['need'] for v in views),
            'missing': count(lambda v: v['have'] < v['need'])})
    prev_index = len(runs) - 2
    prev_entries = {e[0]: e for e in runs[prev_index].get('ledger', [])} if prev_index >= 0 else {}
    for entry in last.get('ledger') or []:
        if wanted and entry[0] not in wanted:
            continue
        now = row_view(entry, len(runs) - 1)
        prev = row_view(prev_entries[entry[0]], prev_index) if entry[0] in prev_entries else None
        row = {'id': entry[0], 'what': entry[1], 'area': entry[0].split('-')[0] if '-' in entry[0] else '',
               'tc': len(now['tcs']), 'have': now['have'], 'need': now['need'],
               'now': {'status': now['status'], 'verify': now['verify']},
               'prev': {'status': prev['status'], 'verify': prev['verify']} if prev else None}
        if evidence:
            row['ev_now'], row['ev_prev'] = now['ev'], prev['ev'] if prev else []
        rows.append(row)
    cur = summaries[-1] if summaries else {}
    done = (not wanted and not last.get('subset') and last.get('mode') != 'only'
            and last.get('exit_code', 0) == 0 and bool(rows)
            and all(r['now']['status'] == 'PASS' and r['now']['verify'] in ('VER', 'MAN') for r in rows)
            and (not evidence or not cur.get('missing')))
    return {'runs': summaries, 'rows': rows, 'evidence': evidence, 'done': done,
            'goal': last.get('goal', ''), 'n': cur.get('n'), 'prev_n': summaries[-2]['n'] if len(summaries) > 1 else None}


# --- language ---------------------------------------------------------------------------------
def _flatten(labels, prefix=''):
    for k, v in labels.items():
        if isinstance(v, dict):
            yield from _flatten(v, f'{prefix}{k}.')
        else:
            yield f'{prefix}{k}', v


def translate(model, lang, run_dir, safe=None):
    """Labels: built in for en/vi, else from the cache. Content (requirement text, goal): the cache.
    Returns (labels, untranslated count, cache path or None)."""
    labels = json.loads(json.dumps(LABELS.get(lang, LABELS['en'])))
    if lang == 'en':
        return labels, 0, None
    safe = safe or Store(run_dir)._safe
    path = safe(os.path.join(run_dir, f'translations.{lang}.json'))
    try:
        cache = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        cache = {}
    except ValueError as e:
        raise ValueError(f'{path}: invalid translation cache: {e}') from e
    if not isinstance(cache, dict):
        raise ValueError(f'{path}: translation cache must be an object')
    sources = [r['what'] for r in model['rows']] + ([model['goal']] if model['goal'] else [])
    if lang not in LABELS:
        sources += [v for _, v in _flatten(LABELS['en'])]
    changed = False
    for s in sources:
        if s and s not in cache:
            cache[s] = ''
            changed = True
    if changed:
        _atomic_text(path, json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + '\n', safe)
    tr = lambda s: cache.get(s) or s
    for r in model['rows']:
        r['what'] = tr(r['what'])
    model['goal'] = tr(model['goal'])
    if lang not in LABELS:
        def walk(d):
            return {k: walk(v) if isinstance(v, dict) else tr(v) for k, v in d.items()}
        labels = walk(labels)
    return labels, sum(1 for s in set(sources) if s and not cache.get(s)), path


# --- output -----------------------------------------------------------------------------------
def _attach_text(model, run_dir, rel_base, safe):
    """Point evidence at the page's folder and inline short text evidence for the preview."""
    for row in model['rows']:
        for key in ('ev_now', 'ev_prev'):
            for e in row.get(key, []):
                if not e['file']:
                    continue
                full = safe(os.path.join(run_dir, e['file']))
                if not os.path.exists(full):
                    e['file'] = None
                    continue
                ext = e['file'].rsplit('.', 1)[-1].lower()
                if ext in TEXT_EXT:
                    with open(full, encoding='utf-8', errors='replace') as f:
                        e['text'] = f.read(8000)
                e['src'] = os.path.relpath(full, rel_base).replace(os.sep, '/')


def _time(ts):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts)) if ts else ''


def render_html(model, labels, lang, run_id):
    data = dict(model, labels=labels, lang=lang, run_id=run_id, generated_time=_time(time.time()))
    payload = json.dumps(data, ensure_ascii=False).replace('<', '\\u003c')
    page = TEMPLATE.read_text(encoding='utf-8')
    return page.replace('__LANG__', lang).replace('/*__REPORT_DATA__*/null', payload)


def render_md(model, labels, run_id):
    L = labels
    out = [f"# {L['title']}: {run_id}", '',
           f"**{L['done'] if model['done'] else L['not_done']}** · R{model['n']}"
           + (f" · {L['before_after']}: R{model['prev_n']} → R{model['n']}" if model['prev_n'] else ''), '']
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
    for r in model['rows']:
        cells = [r['id']] + ([(r['prev'] or {}).get('status', '—')] if model['prev_n'] else [])
        cells += [r['now']['status'], r['now']['verify'] or '—', str(r['tc'])]
        if model['evidence']:
            cells.append(f"{r['have']}/{r['need']}" + (f" {L['missing']} {r['need'] - r['have']}" if r['have'] < r['need'] else ''))
        cells.append(r['what'].replace('|', '\\|'))
        out.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(out) + '\n'


def evidence_lines(model):
    lines, missing = [], 0
    for r in model['rows']:
        for e in r.get('ev_now', []):
            ok = bool(e['file'])
            missing += not ok
            lines.append(f"{r['id']}\t{e['tc']}\t{e['kind']}\t{'ok' if ok else 'missing'}\t{e['file'] or '-'}")
    return lines, missing


def command(store, run_id, action, fmt='html', lang='en', out=None, evidence=False, only=None):
    """`report` / `evidence` for one run. Returns the exit code."""
    if not re.fullmatch(r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*', lang or ''):
        raise ValueError(f'--lang takes a language tag such as en, vi or pt-BR, not {lang!r}')
    view = store.inspect(run_id)
    run_dir = view['paths']['run_dir']
    runs = load_history(run_dir, store._safe)
    if not runs:
        sys.stderr.write(f'no runs recorded for {run_id} yet: run its checks (--run {run_id} ...) first\n')
        return 1
    if only is not None:
        only = [s.strip() for s in only.split(',') if s.strip()]
        if not only:
            raise ValueError('--only: select at least one row ID')
    model = build(runs, evidence=evidence or action == 'evidence', only=only, run_dir=run_dir, safe=store._safe)
    if action == 'evidence':
        lines, missing = evidence_lines(model)
        print('row\ttest case\tkind\tstate\tfile')
        print('\n'.join(lines) if lines else '(no test case declares evidence in testcases.md)')
        print(f"{len(lines) - missing}/{len(lines)} present, {missing} missing")
        return 1 if missing else 0
    labels, untranslated, cache = translate(model, lang, run_dir, store._safe)
    if untranslated:
        sys.stderr.write(f'{untranslated} untranslated string(s) shown in English: fill them in {cache}, '
                         f'then run report again\n')
    target = out or (None if fmt == 'md' else os.path.join(run_dir, 'report.html' if lang == 'en' else f'report.{lang}.html'))
    _attach_text(model, run_dir, os.path.dirname(os.path.abspath(target)) if target and target != '-' else run_dir,
                 store._safe)
    text = render_md(model, labels, run_id) if fmt == 'md' else render_html(model, labels, lang, run_id)
    if target and target != '-':
        full = os.path.abspath(target)
        if os.path.commonpath((store.root, full)) == store.root:
            output_safe = store._safe
        else:
            # An explicit --out may leave the workspace, but must not follow a leaf symlink.
            def output_safe(path):
                if os.path.islink(path):
                    raise ValueError(f'output path is symlinked: {path}')
                return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        _atomic_text(full, text, output_safe)
        print(target)
    else:
        sys.stdout.write(text)
    missing = model['runs'][-1]['missing'] if evidence else 0
    if missing:
        sys.stderr.write(f'{missing} requirement(s) with evidence missing — see `evidence {run_id}`\n')
        return 1
    return 0
