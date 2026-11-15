#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Read-only repository hygiene audit for tmall-dashboard.

Classifies every entry reported by ``git status --porcelain -uall`` into an
actionable commit group.  It never stages, deletes, or rewrites anything.

Usage:
    python scripts/repo_hygiene_audit.py
    python scripts/repo_hygiene_audit.py --out reports/repo-hygiene-20261115
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

GROUPS = {
    'A_PRODUCT': '产品代码/测试/文档，应进入快照提交',
    'B_FEATURE_WIP': '当前功能的已跟踪改动，应进入快照提交',
    'C_PRIVATE_KEEP': '本机私有资产，保留但绝不提交',
    'D_IGNORE_ADD': '生成物/临时产物，建议加入 .gitignore',
    'E_REVIEW': '含部署值/安全/业务信息，提交前人工确认',
    'F_ARCHIVE_LATER': '一次性探针脚本，先提交现状，后续归档',
}

PRIVATE_PREFIXES = (
    '.lifecycle-txn-fixture/',
    '.settings-center-transaction/',
    'tmall-gate-logs-',
    'standalone/',
)
PRIVATE_FILES = {
    '.review_diff.patch',
    '.git_review_diff_files.txt',
    '.review_files.txt',
    '_injection_scan.txt',
    '_lead_channel.py',
    'docs/collect-status.html',
}
REVIEW_FILES = {
    'config.yaml',
    'AGENTS.md',
    'docs/PRODUCTION_RUNBOOK.md',
    'docs/PROJECT_REMEDIATION_REPORT_20261011.md',
    'docs/BI_BENCHMARK_LEARNINGS_20261023.md',
}
ONE_OFF_SCRIPTS = {
    'scripts/verify_market_fixes.js',
}
ARCHIVE_PATTERNS = (
    'scripts/shot_',
    'scripts/verify_',
    'scripts/repro_',
)


def git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', *args], cwd=str(root), text=True, encoding='utf-8',
        errors='replace', capture_output=True,
    )
    if proc.returncode != 0:
        raise SystemExit(f'git {" ".join(args)} failed:\n{proc.stderr.strip()}')
    return proc.stdout


def parse_status(root: Path) -> list[dict]:
    raw = git(root, 'status', '--porcelain=v1', '-uall', '-z')
    fields = raw.split('\0')
    rows: list[dict] = []
    i = 0
    while i < len(fields):
        item = fields[i]
        i += 1
        if not item:
            continue
        x, y = item[0], item[1]
        path = item[3:].replace('\\', '/')
        if x in {'R', 'C'}:
            if i < len(fields):
                i += 1
        if x == '?':
            status = 'untracked'
        elif x == 'A':
            status = 'added'
        elif y == 'D' or x == 'D':
            status = 'deleted'
        elif x == 'M' or y == 'M':
            status = 'modified'
        else:
            status = f'{x}{y}'.strip() or 'changed'
        rows.append({'status': status, 'x': x, 'y': y, 'path': path})
    return rows


def classify(row: dict) -> tuple[str, str, str, str]:
    path = row['path']
    status = row['status']

    if path.startswith(PRIVATE_PREFIXES):
        if path.startswith('standalone/'):
            return ('C_PRIVATE_KEEP', 'no', 'do-not-commit',
                    'standalone 是可分发构建产物（约122MB，含数据快照），由发布流程生成')
        return ('D_IGNORE_ADD', 'no', 'gitignore-then-delete',
                '测试/事务夹具或门禁日志，可重新生成')

    if path in PRIVATE_FILES:
        if path == '_lead_channel.py':
            return ('C_PRIVATE_KEEP', 'no', 'do-not-commit',
                    '一次性渠道分析探针，含真实报表口径')
        return ('D_IGNORE_ADD', 'no', 'gitignore-then-delete',
                '本地审核/扫描中间产物')

    if path in ONE_OFF_SCRIPTS:
        return ('C_PRIVATE_KEEP', 'no', 'do-not-commit',
                '一次性验证脚本，不属于产品运行链路')

    if path in REVIEW_FILES:
        return ('E_REVIEW', 'review', 'review-before-commit',
                '含部署路径/阈值或安全、业务数据，需确认公开范围')

    if status == 'deleted':
        return ('A_PRODUCT', 'yes', 'stage-deletion',
                'scripts/utils.py -> scripts/import_cleaners.py 的既定重命名')

    if path in {'scripts/verify_mac_release.py', 'scripts/verify_clean_clone.py'}:
        return ('A_PRODUCT', 'yes', 'stage', 'macOS 发布签名门禁，release workflow 依赖')

    if path.startswith(ARCHIVE_PATTERNS):
        return ('F_ARCHIVE_LATER', 'yes', 'commit-then-archive',
                '一次性截图/验证探针；先保留当前字节，后续移到 scripts/archive/')

    if path.startswith(('api/', 'services/', 'repos/', 'tests/', 'frontend/',
                        'desktop/', 'utils/', '.github/')):
        return ('A_PRODUCT', 'yes', 'stage', '产品源码/测试/构建配置')

    if path.startswith('scripts/'):
        if path.endswith('.json'):
            return ('A_PRODUCT', 'yes', 'stage',
                    '采集批定义（唯一权威），脚本与文档引用')
        return ('A_PRODUCT', 'yes', 'stage', '运维/采集/发布脚本')

    if path.startswith('docs/'):
        return ('A_PRODUCT', 'yes', 'stage', '项目文档')

    if path.startswith('release/'):
        return ('A_PRODUCT', 'yes', 'stage', '发布清单/构建配置')

    if path in {'app.py', 'db_migrations.py', 'README.md', '.gitignore', 'VERSION'}:
        return ('A_PRODUCT', 'yes', 'stage', '应用入口/迁移/说明')

    if status == 'untracked':
        return ('E_REVIEW', 'review', 'review-before-commit',
                '未匹配既有规则的新文件，需人工判定归属')

    return ('B_FEATURE_WIP', 'yes', 'stage', '已跟踪文件的当前功能改动')


def file_size(root: Path, path: str) -> int:
    p = root / path
    try:
        return p.stat().st_size if p.is_file() else 0
    except OSError:
        return 0


def write_outputs(root: Path, out: Path, rows: list[dict]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    for row in rows:
        group, commit, action, reason = classify(row)
        row.update(group=group, commit=commit, action=action, reason=reason,
                   size_kb=round(file_size(root, row['path']) / 1024, 2))

    rows.sort(key=lambda r: (r['group'], r['path']))

    csv_path = out / 'commit_groups.csv'
    with csv_path.open('w', encoding='utf-8-sig', newline='') as fh:
        writer = csv.DictWriter(
            fh, fieldnames=['group', 'commit', 'status', 'path', 'size_kb', 'action', 'reason'])
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, '') for k in writer.fieldnames})

    for group in GROUPS:
        paths = [r['path'] for r in rows if r['group'] == group]
        (out / f'{group}.txt').write_text(
            '\n'.join(paths) + ('\n' if paths else ''), encoding='utf-8')

    counts = Counter(r['group'] for r in rows)
    status_counts = Counter(r['status'] for r in rows)
    bytes_by_group: dict[str, int] = defaultdict(int)
    for row in rows:
        bytes_by_group[row['group']] += int(row['size_kb'] * 1024)

    summary = {
        'total_entries': len(rows),
        'by_status': dict(status_counts),
        'by_group': {g: counts.get(g, 0) for g in GROUPS},
        'bytes_by_group': dict(bytes_by_group),
        'review_files': [r['path'] for r in rows if r['group'] == 'E_REVIEW'],
        'private_largest': [
            {'path': r['path'], 'size_kb': r['size_kb']}
            for r in sorted(rows, key=lambda r: r['size_kb'], reverse=True)
            if r['commit'] == 'no'
        ][:10],
    }
    (out / 'summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')

    md = []
    md.append('# 仓库卫生审计 — 2026-11-15\n')
    md.append(f'- 条目总数：**{len(rows)}**')
    md.append(f'- 状态分布：{", ".join(f"{k}={v}" for k, v in status_counts.most_common())}')
    md.append(f'- 可提交（commit=yes）：**{sum(1 for r in rows if r["commit"] == "yes")}**')
    md.append(f'- 私有/忽略（commit=no）：**{sum(1 for r in rows if r["commit"] == "no")}**')
    md.append(f'- 待人工确认（commit=review）：**{sum(1 for r in rows if r["commit"] == "review")}**\n')
    md.append('| 组 | 含义 | 数量 |')
    md.append('|---|---|---:|')
    for group, label in GROUPS.items():
        md.append(f'| `{group}` | {label} | {counts.get(group, 0)} |')
    md.append('\n## 待人工确认\n')
    for r in rows:
        if r['group'] == 'E_REVIEW':
            md.append(f'- `{r["path"]}` — {r["reason"]}')
    md.append('\n## 私有资产中体积最大的 10 项\n')
    for item in summary['private_largest']:
        md.append(f'- `{item["path"]}` — {item["size_kb"]:.1f} KB')
    md.append('\n详细逐文件清单见 `commit_groups.csv`；可直接提交清单见 `A_PRODUCT.txt` / `B_FEATURE_WIP.txt` / `F_ARCHIVE_LATER.txt`。\n')
    (out / 'summary.md').write_text('\n'.join(md), encoding='utf-8')
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Read-only git hygiene audit')
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--out', type=Path, default=None)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    out = (args.out or root / 'reports' / 'repo-hygiene-20261115').resolve()
    rows = parse_status(root)
    summary = write_outputs(root, out, rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f'\nwritten: {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())



