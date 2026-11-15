#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""只读检查「品类标签覆盖率」：某月有销售但 shop_label 为空的商品占了多少 GMV。

为什么需要它（2026-10-28）
--------------------------
`products.shop_label` 只有两条写入路径：手工导入生意参谋「商品总览」导出
（``scripts/import_sycm_product_tags.py``）和人工确认后的回填
（``scripts/backfill_shop_labels.py``）。采集链路（BI 接口）**不携带商家标签**
（``bi_product_daily_raw.raw_data`` 里 tagGroup 恒为 ``'--'``），所以每天新上架的
链接天然是空标签。

2026-10 的真实后果：41.1%（307 万 / 747 万）的 GMV 挂在空标签下，不参与任何品类
拆分，看起来就是「非标女的数据不对」。当时没有任何自动检查发现这件事，直到有人
手工翻数据才暴露。本脚本把「空标签占比」变成一个每天都会被验的硬指标。

判定口径：空标签口径 = ``TRIM(COALESCE(shop_label,'')) = ''``；分母是同期全店支付
金额（与 ``/api/overview?category_mode=all`` 同源，都来自 daily_data）。

只读：sqlite 以 ``mode=ro`` 打开，只做 SELECT。

退出码：
  0  空标签占比在阈值内（默认 1%）
  2  数据库打不开 / 查询异常
  3  空标签占比超阈值（仅在 --fail-on-exceed 时；默认仍返回 0）
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path(os.environ.get('TMALL_DB_PATH', PROJECT_ROOT / 'data' / 'dashboard.db'))

# 默认阈值 1%。历史基线：2026-08 0.02% / 2026-09 0.04% / 回填后 2026-10 0.27%。
# 1% 约等于「一个月里多出 7 万 GMV 的黑洞」就会报出来，足够早。
DEFAULT_MAX_SHARE = 0.01

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        try:
            _stream.reconfigure(encoding='utf-8')
        except Exception:  # noqa: BLE001 - 老环境无 reconfigure 时保持原样
            pass


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def collect(connection: sqlite3.Connection, start: str, end: str) -> dict:
    """返回该区间内空标签与全店的支付金额、商品数，以及空标签 TOP 商品。"""
    total = connection.execute(
        'SELECT ROUND(SUM(payment_amount), 2) AS amount, COUNT(*) AS rows_ '
        'FROM daily_data WHERE date BETWEEN ? AND ?',
        (start, end),
    ).fetchone()
    unlabeled = connection.execute(
        """SELECT ROUND(SUM(d.payment_amount), 2) AS amount,
                  COUNT(DISTINCT d.product_id) AS products
           FROM daily_data d JOIN products p ON p.product_id = d.product_id
           WHERE d.date BETWEEN ? AND ?
             AND TRIM(COALESCE(p.shop_label, '')) = ''
             AND d.payment_amount > 0""",
        (start, end),
    ).fetchone()
    top = connection.execute(
        """SELECT d.product_id, COALESCE(p.title, '') AS title,
                  ROUND(SUM(d.payment_amount), 2) AS amount
           FROM daily_data d JOIN products p ON p.product_id = d.product_id
           WHERE d.date BETWEEN ? AND ?
             AND TRIM(COALESCE(p.shop_label, '')) = ''
             AND d.payment_amount > 0
           GROUP BY d.product_id ORDER BY amount DESC LIMIT 10""",
        (start, end),
    ).fetchall()
    total_amount = float(total['amount'] or 0)
    unlabeled_amount = float(unlabeled['amount'] or 0)
    return {
        'range': {'start': start, 'end': end},
        'total_amount': total_amount,
        'total_rows': int(total['rows_'] or 0),
        'unlabeled_amount': unlabeled_amount,
        'unlabeled_products': int(unlabeled['products'] or 0),
        'unlabeled_share': (unlabeled_amount / total_amount) if total_amount else 0.0,
        'top_unlabeled': [dict(row) for row in top],
    }


def month_bounds(month: str) -> tuple[str, str]:
    year, mon = (int(part) for part in month.split('-'))
    nxt_year, nxt_mon = (year + 1, 1) if mon == 12 else (year, mon + 1)
    import datetime as _dt
    return f'{month}-01', (_dt.date(nxt_year, nxt_mon, 1) - _dt.timedelta(days=1)).isoformat()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Check shop_label coverage (read-only)')
    parser.add_argument('--database', default=str(DEFAULT_DB))
    parser.add_argument('--month', help='YYYY-MM；与 --start/--end 二选一')
    parser.add_argument('--start')
    parser.add_argument('--end')
    parser.add_argument('--max-share', type=float, default=DEFAULT_MAX_SHARE,
                        # argparse 会对 help 做 %-格式化，百分比必须写成 %%
                        help='空标签 GMV 占比上限，默认 {}'.format(DEFAULT_MAX_SHARE))
    parser.add_argument('--fail-on-exceed', action='store_true', help='超阈值时返回 3')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    if args.month:
        start, end = month_bounds(args.month)
    elif args.start and args.end:
        start, end = args.start, args.end
    else:
        parser.error('需要 --month 或 --start/--end')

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
        report = collect(connection, start, end)
    except sqlite3.Error as exc:
        print(f'查询失败: {exc}', file=sys.stderr)
        return 2
    finally:
        connection.close()

    exceeded = report['unlabeled_share'] > args.max_share
    report['max_share'] = args.max_share
    report['ok'] = not exceeded

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print('{}..{} 全店支付 {:.2f} / 空标签 {:.2f}（{:.2%}，阈值 {:.0%}）'.format(
            start, end, report['total_amount'], report['unlabeled_amount'],
            report['unlabeled_share'], args.max_share))
        print('空标签但有销售：{} 款'.format(report['unlabeled_products']))
        if exceeded:
            print('超阈值，最大几款：')
            for row in report['top_unlabeled']:
                print('  {} {:.2f} {}'.format(row['product_id'], row['amount'], row['title'][:40]))
            print('补齐：python scripts/backfill_shop_labels.py --month {} '
                  '（先看 outputs/待确认标签清单_{}.xlsx 再 --apply）'.format(
                      start[:7], start[:7]))
        else:
            print('在阈值内。')

    if args.fail_on_exceed and exceeded:
        return 3
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
