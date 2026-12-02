"""Persistent, fenced goal runs using only the Python standard library.

Mutations do not acquire locks internally. Hold ``store.lock(run_id)`` around
ownership checks, state mutations, and any engine work authorized by a token.
Checkpoint and handoff share one atomic JSON record so a crash cannot split them.
Ownership never expires; takeover requires the observed generation explicitly.
"""
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from urllib.parse import quote
import uuid


class RunError(Exception):
    """Invalid run, unsafe storage, stale ownership or an unavailable lock."""


def _fingerprint_shape(value):
    """A digest per input group; older evidence stored a single digest string."""
    return isinstance(value, str) or (isinstance(value, dict) and
                                      all(isinstance(v, str) for v in value.values()))


class Store:
    VERSION = 1

    def __init__(self, root='.'):
        self.root = os.path.realpath(os.fspath(root))
        self.runs = os.path.join(self.root, '.testcases', 'runs')

    def _id(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}', run_id):
            raise RunError('run id must be 1–80 letters, digits, underscores or hyphens, starting with a letter or digit')
        return run_id

    def _safe(self, path):
        """Check existing symlink ancestors as well as the final path."""
        full = os.path.abspath(os.fspath(path))
        try:
            if os.path.commonpath((self.root, full)) != self.root or \
                    os.path.commonpath((self.root, os.path.realpath(full))) != self.root:
                raise RunError(f'run path leaves workspace: {full}')
        except ValueError as exc:
            raise RunError(f'run path leaves workspace: {full}') from exc
        if os.path.realpath(full) != full:
            raise RunError(f'run storage path is symlinked: {full}')
        return full

    def _paths(self, run_id):
        run = os.path.join(self.runs, self._id(run_id))
        paths = {
            'run_dir': run,
            'manifest': os.path.join(run, 'manifest.json'),
            'checkpoint': os.path.join(run, 'checkpoint.json'),
            'handoff': os.path.join(run, 'checkpoint.json'),
            'goalrun_dir': os.path.join(run, 'goalrun'),
            'docs_review_dir': os.path.join(run, 'docs-review'),
            'testcase_dir': os.path.join(run, 'testcase'),
            'testcases': os.path.join(run, 'testcase', 'testcases.md'),
        }
        for path in paths.values():
            self._safe(path)
        return paths

    @contextmanager
    def lock(self, run_id):
        self._id(run_id)
        path = self._safe(os.path.join(self.runs, run_id + '.lock'))
        with self._file_lock(path, f'run {run_id!r}'):
            yield

    @contextmanager
    def _file_lock(self, path, label, blocking=False):
        """The same fenced lock primitive for engine ownership and short storage transactions."""
        try:
            os.makedirs(self._safe(os.path.dirname(path)), exist_ok=True)
            path = self._safe(path)
            flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            raise RunError(f'cannot open {label} lock: {exc}') from exc
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except OSError as exc:
                raise RunError(f'{label} is locked by another process') from exc
            yield
        finally:
            os.close(fd)

    def _read(self, path):
        self._safe(path)
        try:
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            if not isinstance(data, dict):
                raise ValueError('expected an object')
            return data
        except (OSError, ValueError) as exc:
            raise RunError(f'cannot read run state at {path}: {exc}') from exc

    def _atomic(self, path, value):
        try:
            self.atomic_text(path, json.dumps(value, indent=2, sort_keys=True) + '\n')
        except (OSError, TypeError, ValueError) as exc:
            raise RunError(f'cannot persist run state: {exc}') from exc

    def atomic_text(self, path, text, external=False, mode=None):
        """One publication path for state, history, translations and rendered output."""
        def destination():
            full = os.path.abspath(os.fspath(path))
            try:
                in_root = os.path.commonpath((self.root, full)) == self.root
            except ValueError:
                in_root = False
            if in_root:
                return self._safe(full)
            if not external:
                raise RunError(f'run path leaves workspace: {full}')
            if os.path.islink(full):
                raise RunError(f'output path is symlinked: {full}')
            return os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        target = destination()
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(suffix='.tmp', dir=os.path.dirname(target))
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            if mode is not None:
                os.chmod(temporary, mode)
            if destination() != target:
                raise RunError(f'output path changed before publication: {path}')
            os.replace(temporary, target)
            temporary = None
            self._sync_dir(os.path.dirname(target))
        finally:
            if temporary is not None:
                os.unlink(temporary)

    def reports(self, run_dir, safe=None):
        return ReportFiles(self, run_dir, safe)

    @staticmethod
    def _sync_dir(directory):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def create(self, run_id, goal, spec='', populate=None):
        """Publish atomically after populate(staged_paths) prepares any required payload."""
        paths = self._paths(run_id)
        if not isinstance(goal, str) or not goal.strip():
            raise RunError('a run needs a nonempty goal')
        if not isinstance(spec, str):
            raise RunError('spec must be a path or description string')
        self._safe(self.runs)
        os.makedirs(self.runs, exist_ok=True)
        if os.path.lexists(paths['run_dir']):
            raise RunError(f'run {run_id!r} already exists')
        manifest = {'version': self.VERSION, 'run_id': run_id, 'workspace': self.root,
                    'goal': goal, 'spec': spec, 'paths': paths}
        checkpoint = {'version': self.VERSION, 'phase': 'plan',
                      'next_action': 'Define requirements and executable ledger',
                      'failures': {}, 'generation': 0, 'ownership_epoch': 0, 'owner': None, 'token': None,
                      'handoff': ''}
        staging = tempfile.mkdtemp(prefix='.' + run_id + '-', dir=self.runs)
        try:
            for name in ('goalrun', 'docs-review', 'testcase'):
                os.mkdir(os.path.join(staging, name))
            self._atomic(os.path.join(staging, 'manifest.json'), manifest)
            self._atomic(os.path.join(staging, 'checkpoint.json'), checkpoint)
            if populate is not None:
                staged_paths = {key: os.path.join(staging, os.path.relpath(path, paths['run_dir']))
                                for key, path in paths.items()}
                populate(staged_paths)
            # Cooperating creators hold the same lock; refuse rather than replace
            # any existing target, including an incomplete or symlinked run.
            if os.path.lexists(paths['run_dir']):
                raise RunError(f'run {run_id!r} already exists')
            os.rename(staging, paths['run_dir'])
            staging = None
            self._sync_dir(self.runs)
        except OSError as exc:
            raise RunError(f'cannot create run {run_id!r}: {exc}') from exc
        finally:
            if staging is not None:
                shutil.rmtree(staging)
        return manifest

    def inspect(self, run_id):
        paths = self._paths(run_id)
        manifest = self._read(paths['manifest'])
        checkpoint = self._read(paths['checkpoint'])
        if type(manifest.get('version')) is not int or manifest['version'] != self.VERSION or \
                type(checkpoint.get('version')) is not int or checkpoint['version'] != self.VERSION:
            raise RunError('unsupported run schema version; migrate explicitly')
        if manifest.get('workspace') != self.root:
            raise RunError('run belongs to a different workspace')
        if manifest.get('run_id') != run_id or manifest.get('paths') != paths:
            raise RunError('run manifest has inconsistent paths or identity')
        if not isinstance(manifest.get('goal'), str) or not manifest['goal'].strip() or not isinstance(manifest.get('spec'), str):
            raise RunError('invalid run goal or spec')
        for key in ('last_evidence', 'last_proof'):
            evidence = checkpoint.get(key)
            if evidence is not None and (not isinstance(evidence, dict) or
                                        not _fingerprint_shape(evidence.get('fingerprint')) or
                                        type(evidence.get('whole_ledger_verified')) is not bool or
                                        not isinstance(evidence.get('rows'), dict) or
                                        (key == 'last_proof' and not evidence['whole_ledger_verified'])):
                raise RunError('invalid run evidence')
        epoch = checkpoint.get('ownership_epoch')
        if type(epoch) is not int or epoch < 0:
            raise RunError('invalid ownership epoch')
        generation = checkpoint.get('generation')
        failures = checkpoint.get('failures')
        owner, token = checkpoint.get('owner'), checkpoint.get('token')
        if type(generation) is not int or generation < 0 or not isinstance(failures, dict) or \
                any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in failures.items()) or \
                any(not isinstance(checkpoint.get(key), str) for key in ('phase', 'next_action', 'handoff')) or \
                ((owner is None) != (token is None)) or \
                (owner is not None and (not isinstance(owner, str) or not owner.strip() or
                                       not isinstance(token, str) or not token)):
            raise RunError('invalid run checkpoint')
        return {'manifest': manifest, 'checkpoint': checkpoint,
                'handoff': checkpoint['handoff'], 'paths': paths}

    def list(self):
        self._safe(self.runs)
        if not os.path.exists(self.runs):
            return []
        summaries = []
        for run_id in sorted(os.listdir(self.runs)):
            if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}', run_id) and \
                    os.path.isdir(os.path.join(self.runs, run_id)):
                try:
                    view = self.inspect(run_id)
                except RunError as e:
                    # one damaged run must not hide the others; callers that touch source refuse it
                    summaries.append({'run_id': run_id, 'error': str(e)})
                    continue
                checkpoint = view['checkpoint']
                summaries.append({'run_id': run_id, 'goal': view['manifest']['goal'],
                                  'phase': checkpoint['phase'], 'next_action': checkpoint['next_action'],
                                  'owner': checkpoint['owner'], 'generation': checkpoint['generation']})
        return summaries

    def _save(self, view, checkpoint):
        self._atomic(view['paths']['checkpoint'], checkpoint)
        return self.inspect(view['manifest']['run_id'])

    def resume(self, run_id, owner, expected_generation=None):
        if not isinstance(owner, str) or not owner.strip():
            raise RunError('resume needs a nonempty owner')
        view = self.inspect(run_id)
        checkpoint = view['checkpoint']
        if expected_generation is not None and (type(expected_generation) is not int or
                                                expected_generation != checkpoint['generation']):
            raise RunError('stale generation; inspect the run before taking ownership')
        if checkpoint['owner'] is not None and expected_generation is None:
            raise RunError(f'run is owned by {checkpoint["owner"]!r}; explicit generation required for takeover')
        checkpoint.update(owner=owner.strip(), token=str(uuid.uuid4()),
                          ownership_epoch=checkpoint['ownership_epoch'] + 1,
                          generation=checkpoint['generation'] + 1)
        return self._save(view, checkpoint)

    def require(self, run_id, token):
        view = self.inspect(run_id)
        if not isinstance(token, str) or not token or view['checkpoint']['token'] != token:
            raise RunError('ownership token is missing or stale; resume the run')
        return view

    def release(self, run_id, token, note=''):
        if not isinstance(note, str):
            raise RunError('handoff note must be a string')
        view = self.require(run_id, token)
        checkpoint = view['checkpoint']
        checkpoint.update(owner=None, token=None, handoff=note,
                          generation=checkpoint['generation'] + 1)
        return self._save(view, checkpoint)

    def checkpoint(self, run_id, token, phase, next_action, note='', failure=None):
        if not isinstance(phase, str) or not phase.strip() or \
                not isinstance(next_action, str) or not next_action.strip() or not isinstance(note, str):
            raise RunError('checkpoint needs a phase, next action and string handoff note')
        if failure is not None and (not isinstance(failure, str) or not failure.strip()):
            raise RunError('failure must be a nonempty identifier')
        view = self.require(run_id, token)
        checkpoint = view['checkpoint']
        checkpoint.update(phase=phase, next_action=next_action, handoff=note,
                          generation=checkpoint['generation'] + 1)
        if failure is not None:
            checkpoint['failures'][failure] = checkpoint['failures'].get(failure, 0) + 1
        return self._save(view, checkpoint)


class ReportFiles:
    """Run-store ownership of report history, captures, caches and publication.

    A short lock protects artifact/history transitions and report snapshots. It never
    covers engine checks, so readers need neither a writer token nor a finished run.
    """

    def __init__(self, store, run_dir, safe=None):
        self.store = store
        self.safe = safe or store._safe
        self.run_dir = self.safe(os.path.abspath(run_dir))

    def path(self, name):
        full = self.safe(os.path.join(self.run_dir, name))
        if os.path.commonpath((self.run_dir, full)) != self.run_dir:
            raise RunError(f'report path leaves run directory: {name}')
        return full

    def lock(self):
        return self.store._file_lock(self.path('.report.lock'), 'report storage', blocking=True)

    def read_text(self, name):
        return Path(self.path(name)).read_text(encoding='utf-8')

    def write_text(self, name, text):
        self.store.atomic_text(self.path(name), text)

    RESERVED_FILES = frozenset({'manifest.json', 'checkpoint.json', 'history.jsonl', '.report.lock'})
    RESERVED_DIRS = frozenset({'goalrun', 'docs-review', 'testcase', 'artifacts', 'evidence'})

    def publish(self, path, text, external=False):
        """Report is read-only toward the workspace: inside it, a page may only be a
        non-reserved file directly in this run directory. Both the spelled and the resolved
        parent are checked, by file identity, so symlinks and case-insensitive spellings
        cannot reach a tracked file, another run or store state."""
        full = os.path.abspath(os.fspath(path))
        name = os.path.basename(full).casefold()
        reserved = name in {n.casefold() for n in self.RESERVED_FILES | self.RESERVED_DIRS} or \
            (name.startswith('translations.') and name.endswith('.json'))
        for parent in (os.path.dirname(full), os.path.realpath(os.path.dirname(full))):
            if self._within(parent, self.store.root) and (reserved or not self._same(parent, self.run_dir)):
                raise RunError(f'refusing to write a report into the workspace or over run store state: {path} '
                               f'— use the run directory, a path outside the workspace, or -')
        self.store.atomic_text(path, text, external=external, mode=0o644)

    @staticmethod
    def _same(a, b):
        try:
            return os.path.samefile(a, b)
        except OSError:
            return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))

    @classmethod
    def _within(cls, path, root):
        while True:
            if cls._same(path, root):
                return True
            parent = os.path.dirname(path)
            if parent == path:
                return False
            path = parent

    @staticmethod
    def _validate_history_entry(entry, line_no):
        if not isinstance(entry, dict):
            raise ValueError(f'line {line_no}: entry must be an object')
        if type(entry.get('n')) is not int or entry['n'] != line_no:
            raise ValueError(f'line {line_no}: n must equal {line_no}')
        rows = entry.get('rows')
        if not isinstance(rows, dict) or any(
                not isinstance(k, str) or (v is not None and not isinstance(v, str))
                for k, v in rows.items()):
            raise ValueError(f'line {line_no}: rows must map row IDs to status strings')
        ledger = entry.get('ledger')
        if not isinstance(ledger, list) or any(
                not isinstance(r, list) or len(r) not in (2, 3) or
                not isinstance(r[0], str) or not isinstance(r[1], str) or
                (len(r) == 3 and type(r[2]) is not bool)
                for r in ledger):
            raise ValueError(f'line {line_no}: ledger must be a list of [id, what] or [id, what, manual] rows')
        if 'reqs' in entry and (not isinstance(entry['reqs'], list) or
                                any(not isinstance(r, str) for r in entry['reqs'])):
            raise ValueError(f'line {line_no}: reqs must be a list of strings')
        if 'cases' in entry:
            cases = entry['cases']
            if not isinstance(cases, dict) or any(
                    not isinstance(k, str) or not isinstance(v, dict) or
                    ('req' in v and not isinstance(v['req'], str)) or
                    ('evidence' in v and (not isinstance(v['evidence'], list) or
                                          any(not isinstance(kind, str) for kind in v['evidence'])))
                    for k, v in cases.items()):
                raise ValueError(f'line {line_no}: cases must map test case IDs to {{req, evidence}} objects')
        if 'artifacts' in entry and (
                not isinstance(entry['artifacts'], dict) or
                any(not isinstance(k, str) or not isinstance(v, list) or
                    any(not isinstance(p, str) for p in v)
                    for k, v in entry['artifacts'].items())):
            raise ValueError(f'line {line_no}: artifacts must map test case IDs to path lists')
        if 'at' in entry and entry['at'] is not None and (
                isinstance(entry['at'], bool) or not isinstance(entry['at'], (int, float)) or
                not math.isfinite(entry['at']) or not (0 <= entry['at'] <= 253402300799)):
            raise ValueError(f'line {line_no}: at must be a valid timestamp')
        for key in ('goal', 'commit', 'mode', 'evidence_id'):
            if key in entry and entry[key] is not None and not isinstance(entry[key], str):
                raise ValueError(f'line {line_no}: {key} must be a string')
        for key in ('subset', 'inputs_changed'):
            if key in entry and type(entry[key]) is not bool:
                raise ValueError(f'line {line_no}: {key} must be a boolean')
        if 'exit_code' in entry and entry['exit_code'] is not None and type(entry['exit_code']) is not int:
            raise ValueError(f'line {line_no}: exit_code must be an integer')
        if 'fingerprint' in entry and entry['fingerprint'] is not None and not _fingerprint_shape(entry['fingerprint']):
            raise ValueError(f'line {line_no}: fingerprint has an invalid shape')

    def history(self):
        path = self.path('history.jsonl')
        try:
            entries = [json.loads(line) for line in self.read_text('history.jsonl').splitlines() if line.strip()]
            for line_no, entry in enumerate(entries, 1):
                self._validate_history_entry(entry, line_no)
            return entries
        except FileNotFoundError:
            return []
        except ValueError as exc:
            raise ValueError(f'{path}: {exc}') from exc

    def start_session(self):
        with self.lock():
            current = self.path('artifacts/current')
            if os.path.isdir(current):
                shutil.rmtree(current)
            elif os.path.lexists(current):
                os.unlink(current)
            os.makedirs(current, exist_ok=True)
            # Archive any orphan R<k> left by a killed record() so the next run is never wedged.
            try:
                recorded = len(self.history())
            except (OSError, ValueError, RunError):
                recorded = None
            if recorded is not None:
                artifacts_root = self.path('artifacts')
                for name in sorted(os.listdir(artifacts_root)):
                    if re.fullmatch(r'R\d+', name) and int(name[1:]) > recorded:
                        orphan = self.path('artifacts/' + name)
                        archived = self.path(f'artifacts/orphan-{name}-{uuid.uuid4().hex[:8]}')
                        os.rename(orphan, archived)
            return current

    def _scan_artifacts(self, root_dir, seen=None, allowed_tcs=None):
        """Validate every directory/file under root_dir (rejecting symlinks and non-regular files)."""
        rels, artifacts = [], {}
        if not os.path.isdir(root_dir):
            return rels, artifacts
        for base, dirs, names in os.walk(root_dir):
            for name in dirs:
                self.path(os.path.relpath(os.path.join(base, name), self.run_dir))
            for name in sorted(names):
                full = self.path(os.path.relpath(os.path.join(base, name), self.run_dir))
                if not stat.S_ISREG(os.lstat(full).st_mode):
                    raise RunError(f'artifact is not a regular file: {full}')
                rel = os.path.relpath(full, root_dir).replace(os.sep, '/')
                if seen is not None and rel in seen:
                    continue
                first = rel.split('/')[0]
                tc = first if '/' in rel else first.split('.')[0]
                if allowed_tcs is not None and tc not in allowed_tcs:
                    continue
                rels.append(rel)
                artifacts.setdefault(tc, []).append(rel)
        return rels, artifacts

    def record(self, entry, keep=2, manual_tcs=None):
        with self.lock():
            history = self.history()
            n = len(history) + 1
            current = self.path('artifacts/current')
            manual = self.path('artifacts/manual')
            target = self.path(f'artifacts/R{n}')
            if os.path.lexists(target):
                raise ValueError(f'artifact target already exists: {target}; reconcile the orphan before recording')
            current_rels, artifacts = self._scan_artifacts(current)
            manual_rels, manual_artifacts = self._scan_artifacts(
                manual, seen=set(current_rels), allowed_tcs=manual_tcs)
            for tc, paths in manual_artifacts.items():
                artifacts.setdefault(tc, []).extend(paths)
            has_current = bool(current_rels)
            has_manual = bool(manual_rels)
            entry = dict(entry, n=n, artifacts={k: sorted(v) for k, v in sorted(artifacts.items())})
            text = ''.join(json.dumps(item, ensure_ascii=False, sort_keys=True) + '\n'
                           for item in history + [entry])
            filed_current = False
            created_target = False
            try:
                if has_current:
                    os.rename(current, target)
                    filed_current = True
                elif has_manual:
                    os.makedirs(target, exist_ok=True)
                    created_target = True
                if has_manual:
                    for rel in manual_rels:
                        src = self.path(f'artifacts/manual/{rel}')
                        dst = self.path(f'artifacts/R{n}/{rel}')
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        shutil.copy2(src, dst)
                if not os.path.isdir(current) and os.path.lexists(current):
                    os.unlink(current)
                os.makedirs(current, exist_ok=True)
                self.write_text('history.jsonl', text)
            except BaseException:
                if (filed_current or created_target) and self.history() == history:
                    if filed_current:
                        if os.path.exists(current):
                            os.rmdir(self.path('artifacts/current'))
                        for rel in manual_rels:
                            copied = self.path(f'artifacts/R{n}/{rel}')
                            if os.path.exists(copied):
                                os.unlink(copied)
                        os.rename(self.path(f'artifacts/R{n}'), current)
                    elif created_target and os.path.isdir(target):
                        shutil.rmtree(target)
                raise
            artifacts_root = self.path('artifacts')
            orphans = []
            for name in sorted(os.listdir(artifacts_root)):
                if re.fullmatch(r'R\d+', name) and int(name[1:]) < n - keep + 1:
                    shutil.rmtree(self.path('artifacts/' + name))
                else:
                    match = re.fullmatch(r'orphan-R(\d+)-[0-9a-f]+', name)
                    if match:
                        if int(match.group(1)) < n - keep + 1:
                            shutil.rmtree(self.path('artifacts/' + name))
                        else:
                            orphans.append(name)
            for name in orphans[:-keep] if keep > 0 else orphans:
                shutil.rmtree(self.path('artifacts/' + name))
            return entry

    def capture(self, n, rel, rel_base, include_text=False):
        directory = self.path(f'artifacts/R{n}')
        full = self.path(f'artifacts/R{n}/{rel}')
        if os.path.commonpath((directory, full)) != directory:
            raise RunError(f'capture path leaves its numbered directory: {rel}')
        if not os.path.isfile(full):
            return None
        item = {'file': f'artifacts/R{n}/{rel}',
                'src': quote(os.path.relpath(full, rel_base).replace(os.sep, '/'), safe='/')}
        if include_text:
            try:
                with open(full, encoding='utf-8', errors='replace') as stream:
                    item['text'] = stream.read(8000)
            except FileNotFoundError:
                return None
        return item
