"""清理已验证的同源备份；默认 dry-run，不删除未知/异源文件。

【已作废 2026-10-18】旧“最新2份 + .bak文件名白名单”策略会绕过
SAFE-01 恢复代保护。现在唯一删除入口是 prune_verified_backups。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import get_db_path  # noqa: E402
from scripts.backup_retention import prune_verified_backups, retention_settings  # noqa: E402

DEFAULT_BACKUPS_DIR = ROOT / 'data' / 'backups'
BACKUPS_DIR = DEFAULT_BACKUPS_DIR


def resolve_backups_dir(explicit=None):
    """实际备份目录：--backups-dir > TMALL_BACKUP_DIR > 常量 BACKUPS_DIR。

    2026-10-27 修复：此前硬编码 data/backups，而生产环境 TMALL_BACKUP_DIR 指向
    F:\\tmall-dashboard-backups，导致清理脚本对着空目录跑「成功」，真实备份目录
    无人轮换、代数一路堆积（单代 22GB）。常量保持可被测试替换的语义：一旦调用方
    把 BACKUPS_DIR 换成非默认值（测试注入），就不再让环境变量覆盖它。
    """
    if explicit:
        return Path(explicit).resolve()
    override = os.environ.get('TMALL_BACKUP_DIR')
    if override and Path(BACKUPS_DIR) == DEFAULT_BACKUPS_DIR:
        return Path(override).resolve()
    return Path(BACKUPS_DIR).resolve()


# Historical identifiers retained for callers; no longer deletion authority.
KEEP_NEWEST_BACKUPS = 2
KEEP_BAK = (
    'dashboard.db.bak_costcols_20260920_221255',
    'dashboard.db.bak_parents_20260920_214057',
)


def gb(size):
    return size / 1024 ** 3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path, default=None,
                        help='Only rotate verified backups belonging to this exact source database')
    parser.add_argument('--backups-dir', type=Path, default=None,
                        help='备份目录；默认取 TMALL_BACKUP_DIR，未设置则 data/backups')
    args = parser.parse_args()
    source = (args.source or Path(get_db_path())).resolve()
    backups_dir = resolve_backups_dir(args.backups_dir)
    keep, cap = retention_settings()
    print(f'源数据库: {source}')
    print(f'备份目录: {backups_dir}')
    print(f'策略: 至少 {max(3, keep)} 个已验证同源代，容量 {gb(cap):.2f}GB；冲突告警不删保护代')
    print('未验证、异源、源数据库及 .bak_* 文件全部保护；非递归，仅验证 sidecar 成员')
    baks = sorted(p for p in (ROOT / 'data').glob('dashboard.db.bak_*') if p.is_file())
    for path in baks:
        print(f'  保护未验证旧备份: {path.name}')
    if not args.apply:
        # No second, approximate pruning algorithm: exact delete eligibility is
        # determined by the single verified policy at explicit apply time.
        print('dry-run: 仅展示策略，不声明未经完整验证的可删除清单；未删除。加 --apply 执行')
        return 0
    report = {}
    removed = prune_verified_backups(backups_dir, keep_newest=keep,
                                    max_total_bytes=cap, protected=[source],
                                    source=source, report=report)
    for path in removed:
        print(f'  已删除已验证轮换代: {path.name}')
    for warning in report.get('warnings', []):
        print(f'WARNING: {warning}')
    print(f"实际删除 {len(removed)} 个备份；有效同源代 {report.get('verified_generations', 0)}；"
          f"目录当前容量 {gb(report.get('total_bytes', 0)):.2f}GB")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
