#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""只读对账：store_daily_facts 与 daily_data 是否全历史一致。

为什么需要它（2026-10-28）
--------------------------
``check_collect_gaps.py`` 只验收**目标日期**的分区（presence/population/fields），
`aggregate_store_daily.py --skip-if-current` 也只比较 lookback 窗口内的日期。
两者都看不见「窗口之外某一天的数字被算小过」这种情况。

生产实例：store_daily_facts 的 2025-09-04..2025-09-30 共 27 天，payment 只有
daily_data 的 1/4~1/3（合计 1,380,564.00 vs 4,315,605.83，差 2,935,041.83），
而 daily_collect_all.ps1 每天只聚合 T-1、任务默认 lookback=14 天，所以这个缺口
存在了一年多都没被任何检查发现。本脚本把「按源表重算的金额」与「已落库的金额」
逐日对比，专门抓这一类历史缺口。

口径（与 scripts/aggregate_store_daily.py:45-57 AGGREGATE_SOURCE_SQL 一致）
--------------------------------------------------------------------------
payment_amount = SUM(daily_data.payment_amount) GROUP BY shop_id, date

店铺 scope 归一化：本机部署把历史行的 shop_id 记成 'default'（2025-04-01..2025-07-14
共 105 天，source_batch_id 为 NULL），而 daily_data 与后续 sdf 行统一是
TMALL_LEGACY_SHOP_ID（3828498662，2025-07-15 起）。两者是同一次店铺 ID 迁移的两段，
不归一化会把 105 天算成「一边缺失、一边多余」。归一化后按 (归一 shop_id, date) 比对。

只读：sqlite 以 ``mode=ro`` 打开，只做 SELECT。

退出码：
  0  全部一致（或差异在容差内）
  2  数据库打不开 / 查询异常
  3  检出不一致（仅在 --fail-on-mismatch 时；默认仍返回 0）
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = Path(os.environ.get('TMALL_DB_PATH', PROJECT_ROOT / 'data' / 'dashboard.db'))

# Windows 控制台默认 GBK，直接 print 中文会乱码；显式按 UTF-8 输出。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        try:
            _stream.reconfigure(encoding='utf-8')
        except Exception:  # noqa: BLE001 - 老环境无 reconfigure 时保持原样
            pass

# 金额容差：分位级 ROUND 差异（整月 747 万时实测 0.01），给 0.05 足够。
DEFAULT_TOLERANCE = 0.05


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + '?mode=ro'
    connection = sqlite3.connect(uri, uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def _has_table(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def load_source(connection: sqlite3.Connection, *, start: str | None, end: str | None):
    """按 (shop_id, date) 从 daily_data 重算支付金额。"""
    where = []
    params: list[str] = []
    if start:
        where.append('date >= ?')
        params.append(start)
    if end:
        where.append('date <= ?')
        params.append(end)
    clause = ('WHERE ' + ' AND '.join(where)) if where else ''
    sql = (
        'SELECT shop_id, date, ROUND(SUM(payment_amount), 2) AS payment_amount '
        'FROM daily_data ' + clause + ' GROUP BY shop_id, date'
    )
    return {(row['shop_id'], row['date']): float(row['payment_amount'] or 0) for row in connection.execute(sql, params)}


def load_target(connection: sqlite3.Connection, *, start: str | None, end: str | None):
    where = []
    params: list[str] = []
    if start:
        where.append('date >= ?')
        params.append(start)
    if end:
        where.append('date <= ?')
        params.append(end)
    clause = ('WHERE ' + ' AND '.join(where)) if where else ''
    sql = 'SELECT shop_id, date, payment_amount FROM store_daily_facts ' + clause
    return {(row['shop_id'], row['date']): float(row['payment_amount'] or 0) for row in connection.execute(sql, params)}


def canonical_shop_id(target_shop_ids, source_shop_ids) -> str | None:
    """同一次店铺 ID 迁移的两段（'default' 与真实 ID）应当等价比对。

    优先用部署注入的 TMALL_LEGACY_SHOP_ID / db.legacy_shop_id()；没配置时退回
    「两侧都非 default 的那个 ID」—— 本机就是 3828498662。两边都判不出来时返回
    None，此时不做归一（宁可报差异，也不静默合并两个真正不同的店铺）。
    """
    try:
        from db import legacy_shop_id  # noqa: PLC0415 - 延迟导入，脚本可独立运行
        legacy = (legacy_shop_id() or '').strip()
    except Exception:  # noqa: BLE001 - 独立运行/导入失败时退回环境变量
        legacy = (os.environ.get('TMALL_LEGACY_SHOP_ID') or '').strip()
    if not legacy:
        legacy = (os.environ.get('TMALL_LEGACY_SHOP_ID') or '').strip()
    if legacy:
        return legacy
    candidates = {shop for shop in list(target_shop_ids) + list(source_shop_ids) if shop and shop != 'default'}
    if len(candidates) == 1:
        return candidates.pop()
    return None


def normalize(rows: dict, canonical: str | None) -> dict:
    if not canonical:
        return rows
    legacy_keys = {'default', ''}
    return {
        (canonical if shop in legacy_keys else shop, date): value
        for (shop, date), value in rows.items()
    }


def compare(source: dict, target: dict, tolerance: float):
    mismatched = []
    missing = []
    orphan = []
    for key in sorted(set(source) | set(target)):
        left = source.get(key)
        right = target.get(key)
        if left is None:
            orphan.append({'shop_id': key[0], 'date': key[1], 'target': round(right, 2)})
            continue
        if right is None:
            missing.append({'shop_id': key[0], 'date': key[1], 'source': round(left, 2)})
            continue
        diff = round(left - right, 2)
        if abs(diff) > tolerance:
            mismatched.append({
                'shop_id': key[0],
                'date': key[1],
                'source': round(left, 2),
                'target': round(right, 2),
                'diff': diff,
                'ratio': round(right / left, 4) if left else None,
            })
    return mismatched, missing, orphan


def _summarize_dates(rows, key='date'):
    dates = sorted({row[key] for row in rows})
    return {'count': len(dates), 'first': dates[0] if dates else None, 'last': dates[-1] if dates else None}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Compare store_daily_facts against daily_data (read-only)')
    parser.add_argument('--database', default=str(DEFAULT_DB))
    parser.add_argument('--start', help='起始业务日期 YYYY-MM-DD（含）')
    parser.add_argument('--end', help='结束业务日期 YYYY-MM-DD（含）')
    parser.add_argument('--tolerance', type=float, default=DEFAULT_TOLERANCE)
    parser.add_argument('--fail-on-mismatch', action='store_true', help='检出不一致时返回 3')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    db_path = Path(args.database)
    if not db_path.exists():
        print(f'数据库不存在: {db_path}', file=sys.stderr)
        return 2
    try:
        connection = _connect_readonly(db_path)
    except sqlite3.Error as exc:
        print(f'数据库打不开: {exc}', file=sys.stderr)
        return 2

    try:
        for table in ('daily_data', 'store_daily_facts'):
            if not _has_table(connection, table):
                print(f'缺表: {table}', file=sys.stderr)
                return 2
        source = load_source(connection, start=args.start, end=args.end)
        target = load_target(connection, start=args.start, end=args.end)
    except sqlite3.Error as exc:
        print(f'查询失败: {exc}', file=sys.stderr)
        return 2
    finally:
        connection.close()

    canonical = canonical_shop_id({k[0] for k in target}, {k[0] for k in source})
    source = normalize(source, canonical)
    target = normalize(target, canonical)

    mismatched, missing, orphan = compare(source, target, args.tolerance)
    report = {
        'ok': not (mismatched or missing or orphan),
        'database': str(db_path),
        'range': {'start': args.start, 'end': args.end},
        'tolerance': args.tolerance,
        'canonical_shop_id': canonical,
        'source_rows': len(source),
        'target_rows': len(target),
        'source_total': round(sum(source.values()), 2),
        'target_total': round(sum(target.values()), 2),
        'mismatched': mismatched,
        'missing_in_target': missing,
        'orphan_in_target': orphan,
        'mismatched_scope': _summarize_dates(mismatched),
        'missing_scope': _summarize_dates(missing),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print('source(daily_data) 合计 {:.2f} / target(store_daily_facts) 合计 {:.2f}'.format(
            report['source_total'], report['target_total']))
        if report['ok']:
            print('一致：{} 个 (shop, date) 分区全部对得上。'.format(report['source_rows']))
        else:
            print('不一致：金额差异 {} 天 / 缺失 {} 天 / 多余 {} 天'.format(
                len(mismatched), len(missing), len(orphan)))
            for row in mismatched[:20]:
                print('  {date} shop={shop_id} source={source} target={target} diff={diff} ratio={ratio}'.format(**row))
            if len(mismatched) > 20:
                print('  ... 另有 {} 天'.format(len(mismatched) - 20))
            if mismatched:
                dates = ','.join(row['date'] for row in mismatched)
                print('修复：python scripts/aggregate_store_daily.py --apply --dates ' + dates
                      + ' --backup-destination data/backups/aggregate-consistency-fix.db')

    if args.fail_on_mismatch and not report['ok']:
        return 3
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
