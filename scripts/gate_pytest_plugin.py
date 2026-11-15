"""Explicit tier split; unknown tests stay selected, any skip fails the gate."""
import json
import os
import shutil
import sys
from pathlib import Path
import pytest

_skips = []
_allowed_skips = []


def allowed_existing_skip(nodeid, reason):
    # 显式 utf-8：中文 Windows 的 locale 编码是 GBK，清单含非 ASCII 会解码失败。
    manifest = json.loads(Path(__file__).with_name('quality_gates.json').read_text(encoding='utf-8'))
    for entry in manifest.get('existing_skip_allowlist', []):
        prefix = entry.get('nodeid_prefix')
        if entry.get('nodeid') != nodeid and not (prefix and nodeid.startswith(prefix)):
            continue
        if entry['reason'] != reason:
            continue
        if entry['condition'] == 'non_windows_or_missing_powershell':
            return sys.platform != 'win32' or shutil.which('powershell.exe') is None
        if entry['condition'] == 'private_importer_missing':
            # 私有部署脚本不随公开仓库分发：清单由部署私有的
            # data/private_edition.json 提供，公开 checkout 无清单即视为缺失。
            root = Path(__file__).resolve().parents[1]
            try:
                manifest = json.loads((root / 'data' / 'private_edition.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return True
            required = manifest.get('private_python_modules') or []
            # 任一私有模块缺失即视为「公开 checkout 环境」，允许该 skip。
            return any(not (root / item).is_file() for item in required)
        if entry['condition'] == 'private_collectors_missing':
            root = Path(__file__).resolve().parents[1]
            return not (root / 'collectors').is_dir()
        if entry['condition'] == 'external_sycm_source_missing':
            return not Path(os.environ.get(
                'TMALL_SYCM_ITEM_FLOW_COLLECTOR',
                str(Path(__file__).resolve().parents[1] / 'collectors' / 'collect_sycm_item_flow_v6.py'),
            )).is_file()
    return False


def record_skip(report):
    # pytest's concrete skip representation is (file, line, "Skipped: reason").
    reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
    if reason.startswith('Skipped: '):
        reason = reason[len('Skipped: '):]
    entry = {'nodeid': report.nodeid, 'reason': reason}
    (_allowed_skips if allowed_existing_skip(report.nodeid, reason) else _skips).append(entry)


def pytest_collection_modifyitems(config, items):
    manifest = json.loads(Path(__file__).with_name('quality_gates.json').read_text(encoding='utf-8'))
    browser = set(manifest['browser_pytest_nodes'])
    if os.environ.get('TMALL_GATE_PYTEST_PHASE') == 'browser':
        if {item.nodeid for item in items} != browser:
            raise pytest.UsageError('browser pytest selection does not match manifest')
        return
    excluded = [item for item in items if item.nodeid in browser]
    if {item.nodeid for item in excluded} != browser:
        raise pytest.UsageError('browser test node is missing or renamed; update gate manifest')
    items[:] = [item for item in items if item.nodeid not in browser]
    config.hook.pytest_deselected(items=excluded)


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    """Close sqlite handles left behind by a test before the next one runs.

    The gate runs with ``-W error::ResourceWarning``. sqlite3 connections that
    a test forgets to close are finalized by the GC at an arbitrary later
    moment — often while an unrelated test is running — and pytest turns that
    finalizer warning into a failure attributed to the wrong test. Draining
    them at the teardown boundary keeps the attribution honest and prevents
    cross-test contamination.
    """
    import gc
    import sqlite3
    try:
        leaked = [obj for obj in gc.get_objects() if isinstance(obj, sqlite3.Connection)]
    except MemoryError:
        # gc.get_objects() 会物化全部存活对象；内存吃紧时（如刚跑完大分区分
        #  acceptance 用例）可能直接 MemoryError。清理是 best-effort，宁可跳过
        #  本轮 drain 也不能把清理逻辑变成门禁失败点（2026-11-12 实测）。
        return
    if not leaked:
        return  # 没有泄漏时完全不干预 GC/文件句柄，避免影响其它测试
    for obj in leaked:
        try:
            obj.close()
        except sqlite3.ProgrammingError:
            pass
    gc.collect()


def pytest_runtest_logreport(report):
    if report.skipped:
        record_skip(report)


def pytest_collectreport(report):
    if report.skipped:
        record_skip(report)


def pytest_sessionfinish(session, exitstatus):
    reporter = session.config.pluginmanager.get_plugin('terminalreporter')
    if _allowed_skips and reporter:
        reporter.write_line('EXISTING_PLATFORM_EXTERNAL_NOT_VERIFIED: ' + json.dumps(_allowed_skips, ensure_ascii=False))
    if _skips:
        if reporter:
            reporter.write_line('GATE_SKIP_FORBIDDEN: ' + json.dumps(_skips, ensure_ascii=False), red=True)
        session.exitstatus = 1
