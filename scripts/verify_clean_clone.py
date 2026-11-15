#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Verify that a Git ref can run on its own in a fresh clone.

This is the guard against "local machine works, repository does not".
It clones the repository into a temp directory, checks out ``--ref``, then:

1. detects tracked source files that import modules which are not committed;
2. checks that every local import inside the ref resolves;
3. runs ``pytest --collect-only`` to catch import-time breakage;
4. runs the Python/JS static gates that need no node_modules;
5. optionally runs ``scripts/run_quality_gates.py`` (fast/release tier).

It never modifies the source checkout.

Examples:
    python scripts/verify_clean_clone.py --level static
    python scripts/verify_clean_clone.py --level fast --install-deps
    python scripts/verify_clean_clone.py --ref HEAD --keep --out reports/clean-clone
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

DEPLOYMENT_PRIVATE_KEYS = (
    'DATABASE_URL', 'TMALL_PORT', 'TMALL_SMOKE_BASE', 'BASE', 'TMALL_CDP_PORT',
    'TMALL_CHROME', 'TMALL_CHROME_PATH', 'PW_CHROMIUM', 'NODE_OPTIONS',
    'TMALL_SHOP_ID', 'TMALL_LEGACY_SHOP_ID', 'TMALL_CATEGORY_LABEL',
    'TMALL_CAPABILITY_ONLY', 'TMALL_SMOKE_PAGE',
    'TMALL_GATE_SERVER_MODE', 'TMALL_GATE_PORT', 'TMALL_GATE_READY',
    'TMALL_GATE_BROWSER_SCOPE', 'TMALL_GATE_PYTEST_PHASE',
)
LOCAL_PACKAGES = ('api', 'services', 'repos', 'utils', 'collectors', 'scripts')
IMPORT_ERROR_NAMES = {'ImportError', 'ModuleNotFoundError'}


def run(cmd, cwd, env=None, timeout=1800):
    started = time.time()
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd), env=env, text=True, encoding='utf-8',
            errors='replace', capture_output=True, timeout=timeout,
        )
        return {
            'cmd': cmd, 'exit': proc.returncode, 'stdout': proc.stdout,
            'stderr': proc.stderr, 'seconds': round(time.time() - started, 2),
        }
    except FileNotFoundError as exc:
        return {'cmd': cmd, 'exit': 127, 'stdout': '', 'stderr': str(exc),
                'seconds': round(time.time() - started, 2)}
    except subprocess.TimeoutExpired as exc:
        return {'cmd': cmd, 'exit': 124, 'stdout': exc.stdout or '',
                'stderr': f'timeout after {timeout}s', 'seconds': round(time.time() - started, 2)}


def git(root, *args):
    result = run(['git', *args], root, timeout=300)
    if result['exit'] != 0:
        raise SystemExit(f'git {" ".join(args)} failed:\n{result["stderr"].strip()}')
    return result['stdout']


def _handler_is_import_error(handler):
    typ = handler.type
    if typ is None:
        return True
    names = []
    if isinstance(typ, ast.Name):
        names = [typ.id]
    elif isinstance(typ, ast.Tuple):
        names = [e.id for e in typ.elts if isinstance(e, ast.Name)]
    return any(name in IMPORT_ERROR_NAMES for name in names)


class ImportCollector(ast.NodeVisitor):
    """Collect local imports with function/guard context."""

    def __init__(self):
        self.guard_depth = 0
        self.func_depth = 0
        self.items = []

    def visit_Try(self, node):
        guarded = any(_handler_is_import_error(h) for h in node.handlers)
        if guarded:
            self.guard_depth += 1
        for child in node.body:
            self.visit(child)
        if guarded:
            self.guard_depth -= 1
        for handler in node.handlers:
            self.visit(handler)
        for child in node.orelse + node.finalbody:
            self.visit(child)

    def visit_FunctionDef(self, node):
        self.func_depth += 1
        self.generic_visit(node)
        self.func_depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef

    def _add(self, stem, node):
        self.items.append({
            'stem': stem,
            'line': getattr(node, 'lineno', 0),
            'guarded': self.guard_depth > 0,
            'runtime': self.func_depth > 0,
        })

    def visit_ImportFrom(self, node):
        if node.module:
            root = node.module.split('.')[0]
            if root in LOCAL_PACKAGES:
                self._add(node.module, node)
        self.generic_visit(node)

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split('.')[0]
            if root in LOCAL_PACKAGES:
                self._add(alias.name, node)
        self.generic_visit(node)


def parse_local_imports(path: Path):
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
        tree = ast.parse(text, filename=str(path))
    except (OSError, SyntaxError):
        return []
    collector = ImportCollector()
    collector.visit(tree)
    return collector.items


def module_stem(module: str):
    """Return a file/module stem such as api/landing_api for api.landing_api."""
    parts = module.split('.')
    if len(parts) < 2:
        return None
    return '/'.join(parts[:2])


def module_exists(root: Path, stem: str):
    return (root / f'{stem}.py').exists() or (root / stem / '__init__.py').exists()


def tracked_dependency_audit(source: Path):
    tracked = set(p.replace('\\', '/') for p in git(source, 'ls-files').splitlines() if p)
    issues = []
    for rel in sorted(tracked):
        if not rel.endswith('.py'):
            continue
        for item in parse_local_imports(source / rel):
            stem = module_stem(item['stem'])
            if not stem or not module_exists(source, stem):
                continue
            if f'{stem}.py' in tracked or f'{stem}/__init__.py' in tracked:
                continue
            issues.append({
                'importer': rel, 'missing_from_git': f'{stem}.py',
                'line': item['line'], 'guarded': item['guarded'],
                'runtime': item['runtime'],
                'kind': 'optional' if item['guarded'] else ('runtime' if item['runtime'] else 'hard'),
            })
    return issues


def ref_import_audit(clone: Path):
    tracked = [p.replace('\\', '/') for p in git(clone, 'ls-files').splitlines() if p]
    issues = []
    for rel in sorted(tracked):
        if not rel.endswith('.py'):
            continue
        for item in parse_local_imports(clone / rel):
            stem = module_stem(item['stem'])
            if not stem or module_exists(clone, stem):
                continue
            issues.append({
                'importer': rel, 'unresolved': f'{stem}.py', 'line': item['line'],
                'guarded': item['guarded'], 'runtime': item['runtime'],
            })
    return issues


def write_log(out: Path, name: str, result: dict):
    log_dir = out / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', name)[:80]
    (log_dir / f'{safe}.stdout.txt').write_text(result.get('stdout', ''), encoding='utf-8')
    (log_dir / f'{safe}.stderr.txt').write_text(result.get('stderr', ''), encoding='utf-8')


def record(records: list, out: Path, name: str, result: dict, required=True):
    write_log(out, name, result)
    records.append({
        'name': name, 'cmd': result['cmd'], 'exit': result['exit'],
        'seconds': result['seconds'], 'required': required,
    })
    print(f"[{ 'PASS' if result['exit'] == 0 else 'FAIL' }] {name} ({result['seconds']}s)")
    if result['exit'] != 0:
        tail = (result.get('stderr') or result.get('stdout') or '').strip().splitlines()[-8:]
        for line in tail:
            print('    ' + line)
    return result['exit'] == 0


def static_gates(clone: Path, out: Path, records: list, python: str):
    ok = True
    for script in (
        'scripts/check_css_syntax.py',
        'scripts/check_design_system.py',
        'scripts/check_css_tokens.py',
        'scripts/check_event_binding.py',
    ):
        res = run([python, script, '--strict'], clone, timeout=300)
        ok &= record(records, out, Path(script).stem, res)

    node = shutil.which('node')
    if node:
        res = run([node, 'scripts/validate_ui_demos.cjs'], clone, timeout=300)
        ok &= record(records, out, 'validate_ui_demos', res)
        js_files = sorted(str(p.relative_to(clone)) for p in (clone / 'frontend' / 'ui_demo' / 'assets').rglob('*.js'))
        bad = []
        for rel in js_files:
            check = run([node, '--check', rel], clone, timeout=60)
            if check['exit'] != 0:
                bad.append(rel)
                write_log(out, 'js_syntax_' + rel, check)
        records.append({'name': 'js-syntax', 'cmd': ['node', '--check', '<assets>'],
                        'exit': 0 if not bad else 1, 'seconds': 0, 'required': True,
                        'failed_files': bad})
        print(f"[{ 'PASS' if not bad else 'FAIL' }] js-syntax ({len(js_files)} files)")
        ok &= not bad
    else:
        records.append({'name': 'node', 'cmd': ['node'], 'exit': 127, 'seconds': 0,
                        'required': False, 'note': 'node not found'})
        print('[SKIP] node not found; UI static checks skipped')
    return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Verify a Git ref in a fresh clone')
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--ref', default='HEAD')
    parser.add_argument('--level', choices=('static', 'fast', 'release'), default='static')
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--keep', action='store_true')
    parser.add_argument('--install-deps', action='store_true')
    parser.add_argument('--allow-worktree-drift', action='store_true',
                        help='do not fail when tracked files import uncommitted modules')
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args(argv)

    source = args.source.resolve()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    out = (args.out or source / 'reports' / f'clean-clone-{stamp}').resolve()
    out.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    for key in DEPLOYMENT_PRIVATE_KEYS:
        env.pop(key, None)
    env.update({'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8',
                'PYTHONDONTWRITEBYTECODE': '1'})

    report = {
        'source': str(source), 'ref': args.ref, 'level': args.level,
        'started_at': datetime.now(timezone.utc).isoformat(), 'checks': [],
        'issues': {}, 'clone': None, 'ok': False,
    }
    records = report['checks']
    temp_root = Path(tempfile.mkdtemp(prefix='tmall-clean-clone-'))
    clone = temp_root / 'repo'
    db_path = temp_root / 'verify.db'
    env['TMALL_DB_PATH'] = str(db_path)

    try:
        py = run([args.python, '-c', 'import flask, pandas, pytest; print("ok")'],
                 Path.cwd(), timeout=60)
        record(records, out, 'python_prereqs', py)
        if py['exit'] != 0:
            report['issues']['python_prereqs'] = py['stderr'].strip()
            return finish(report, out, temp_root, clone, args.keep, 2)

        print(f'Cloning {source} -> {clone} (ref={args.ref})')
        clone_res = run(['git', 'clone', '--quiet', '--no-local', '--no-hardlinks',
                         str(source), str(clone)], temp_root, timeout=600)
        record(records, out, 'git_clone', clone_res)
        if clone_res['exit'] != 0:
            report['issues']['clone'] = clone_res['stderr'].strip()
            return finish(report, out, temp_root, clone, args.keep, 2)

        checkout = run(['git', 'checkout', '--quiet', '--detach', args.ref], clone, timeout=300)
        record(records, out, 'git_checkout', checkout)
        if checkout['exit'] != 0:
            report['issues']['checkout'] = checkout['stderr'].strip()
            return finish(report, out, temp_root, clone, args.keep, 2)

        commit = git(clone, 'rev-parse', 'HEAD').strip()
        tracked_count = len([p for p in git(clone, 'ls-files').splitlines() if p])
        report['clone'] = {'commit': commit, 'tracked_files': tracked_count,
                           'path': str(clone)}

        missing = tracked_dependency_audit(source)
        unresolved = ref_import_audit(clone)
        hard_missing = [x for x in missing if x['kind'] in ('hard', 'runtime')]
        hard_unresolved = [x for x in unresolved if not x['guarded']]
        report['issues']['tracked_depends_on_untracked'] = missing
        report['issues']['ref_unresolved_imports'] = unresolved
        print(f"[{'FAIL' if hard_unresolved else 'PASS'}] ref import resolution "
              f"({len(hard_unresolved)} hard / {len(unresolved)} total)")
        print(f"[{'FAIL' if hard_missing else 'PASS'}] tracked files depending on untracked modules "
              f"({len(hard_missing)} hard / {len(missing)} total)")

        collect = run([args.python, '-m', 'pytest', 'tests', '-q', '--collect-only',
                       '-p', 'no:cacheprovider', '-o', 'addopts='], clone, env=env,
                      timeout=args.timeout)
        record(records, out, 'pytest_collect', collect)

        static_ok = static_gates(clone, out, records, args.python)

        gates_ok = True
        if args.level in ('fast', 'release'):
            node_modules = clone / 'desktop' / 'node_modules'
            if not node_modules.exists():
                if args.install_deps:
                    npm = shutil.which('npm')
                    if not npm:
                        report['issues']['npm'] = 'npm not found'
                        gates_ok = False
                    else:
                        install = run([npm, 'ci', '--prefix', 'desktop'], clone, timeout=1800)
                        record(records, out, 'npm_ci', install)
                        gates_ok &= install['exit'] == 0
                else:
                    report['issues']['node_modules'] = (
                        'desktop/node_modules missing in clone; re-run with --install-deps')
                    gates_ok = False
            if gates_ok:
                gate = run([args.python, 'scripts/run_quality_gates.py',
                            '--tier', args.level, '--log-dir', str(out / 'gate-logs')],
                           clone, env=env, timeout=args.timeout)
                record(records, out, f'quality_gates_{args.level}', gate)
                gates_ok &= gate['exit'] == 0

        parity_ok = args.allow_worktree_drift or not hard_missing
        if not parity_ok:
            print(f'[FAIL] worktree parity: {len(hard_missing)} tracked imports are uncommitted')

        report['ok'] = ((not hard_unresolved) and collect['exit'] == 0
                        and static_ok and gates_ok and parity_ok)
        if not report['ok']:
            report['issues']['summary'] = 'one or more required checks failed'
        return finish(report, out, temp_root, clone, args.keep, 0 if report['ok'] else 1)
    finally:
        if not args.keep:
            shutil.rmtree(temp_root, ignore_errors=True)


def finish(report, out, temp_root, clone, keep, code):
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    report['temp_root'] = str(temp_root) if keep else None
    (out / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# Clean-clone verification', '']
    lines.append(f"- source: `{report['source']}`")
    lines.append(f"- ref: `{report['ref']}`")
    lines.append(f"- level: `{report['level']}`")
    if report.get('clone'):
        lines.append(f"- commit: `{report['clone']['commit']}`")
        lines.append(f"- tracked files: {report['clone']['tracked_files']}")
    lines.append(f"- result: **{'PASS' if report['ok'] else 'FAIL'}**")
    lines.append('')
    lines.append('| check | exit | seconds |')
    lines.append('|---|---:|---:|')
    for check in report['checks']:
        lines.append(f"| `{check['name']}` | {check['exit']} | {check.get('seconds', 0)} |")
    missing = report['issues'].get('tracked_depends_on_untracked') or []
    if missing:
        lines.append('')
        lines.append('## Tracked files importing uncommitted modules')
        for item in missing:
            lines.append(f"- `{item['importer']}:{item['line']}` -> `{item['missing_from_git']}` "
                         f"({item['kind']})")
    unresolved = report['issues'].get('ref_unresolved_imports') or []
    if unresolved:
        lines.append('')
        lines.append('## Unresolved imports inside the ref')
        for item in unresolved:
            lines.append(f"- `{item['importer']}:{item['line']}` -> `{item['unresolved']}` "
                         f"({'guarded' if item['guarded'] else 'hard'})")
    (out / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    print('')
    print(f"report: {out / 'report.json'}")
    print(f"summary: {out / 'summary.md'}")
    if keep:
        print(f"clone kept: {clone}")
    return code


if __name__ == '__main__':
    sys.exit(main())

