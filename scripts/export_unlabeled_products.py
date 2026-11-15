# -*- coding: utf-8 -*-
"""导出指定月份「有销售但未打品类标签」的商品清单（供人工确认标签后回填）。

背景（2026-10-28 排查）：BI 接口不带商家品类标签（tagGroup 恒 '--'），采集链路
新建的商品 shop_label 恒为空；而这些空标签商品既不进任何品类模式，也不进
/api/overview 的品类拆分，导致「非标袜子女」等品类占比被系统性低估。

本脚本只读、不改库。产物是一份 xlsx：商品ID / 标题 / 类目 / 入库时间 / 当月GMV /
建议标签（按标题关键词猜，供人改）/ 权威标签（留空待填）。

用法：
    python scripts/export_unlabeled_products.py --month 2026-10
    python scripts/export_unlabeled_products.py --month 2026-10 --out outputs/未打标.xlsx
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = PROJECT_ROOT / 'data' / 'dashboard.db'

# 建议标签的猜测规则，只为省人工，不作为写入依据。
GUESS_RULES = (
    ('直播间', '直播间'),
    ('儿童', '儿童袜'),
    ('童袜', '儿童袜'),
    ('连裤袜', '连裤袜'),
    ('打底', '连裤袜'),
)


def guess_label(title: str) -> str:
    text = title or ''
    for keyword, label in GUESS_RULES:
        if keyword in text:
            return label
    has_f = '女' in text
    has_m = '男' in text
    if has_f and not has_m:
        return '非标袜子女'
    if has_m and not has_f:
        return '非标袜子男'
    if has_f and has_m:
        return '非标袜子女'  # 男女同款按女款组挂
    return ''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--month', required=True, help='YYYY-MM')
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--out')
    args = parser.parse_args()

    month = args.month
    start, end = f'{month}-01', f'{month}-31'
    out = Path(args.out) if args.out else PROJECT_ROOT / 'outputs' / f'未打标商品清单_{month}.xlsx'

    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT p.product_id, p.title, p.category, p.created_at, p.source_status,
               p.status, SUM(d.payment_amount) AS payment_amount,
               SUM(d.net_sales) AS net_sales, COUNT(*) AS fact_days
        FROM daily_data d
        JOIN products p ON p.product_id = d.product_id
        WHERE d.date BETWEEN ? AND ?
          AND COALESCE(NULLIF(TRIM(p.shop_label), ''), '') = ''
        GROUP BY p.product_id
        HAVING SUM(d.payment_amount) > 0
        ORDER BY payment_amount DESC
        """,
        (start, end),
    ).fetchall()

    total_all = connection.execute(
        'SELECT SUM(payment_amount) AS amt FROM daily_data WHERE date BETWEEN ? AND ?',
        (start, end),
    ).fetchone()['amt'] or 0.0
    unlabeled_total = sum(r['payment_amount'] for r in rows)
    connection.close()

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = f'未打标_{month}'
    # 列名要和 scripts/import_sycm_product_tags.py 的表头扫描对得上：
    # 它会取「第一个匹配 标签 的列」，所以猜测列不能带「标签」二字。
    headers = ['商品ID', '标题', '类目', '入库时间', '来源状态', '商品状态',
               '当月支付金额', '当月净销售', '当月数据天数', '建议(不写入)', '商品标签']
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal='center')

    for row in rows:
        sheet.append([
            row['product_id'], row['title'] or '', row['category'] or '',
            (row['created_at'] or '')[:19], row['source_status'] or '', row['status'] or '',
            round(row['payment_amount'] or 0, 2), round(row['net_sales'] or 0, 2),
            row['fact_days'] or 0, guess_label(row['title']), '',
        ])

    widths = [16, 56, 18, 20, 14, 10, 15, 15, 12, 14, 14]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = width
    sheet.freeze_panes = 'A2'

    sheet.append([])
    sheet.append(['合计', f'{len(rows)} 款有销售未打标', '', '', '', '',
                  round(unlabeled_total, 2), '', '', '', ''])
    sheet.append(['占当月全店', '', '', '', '', '', round(unlabeled_total / total_all * 100, 2) if total_all else 0, '', '', '', ''])

    out.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(out)

    print(f'月份 {month}: 有销售未打标 {len(rows)} 款，支付金额 {unlabeled_total:,.2f}'
          f'（占全店 {unlabeled_total / total_all * 100:.1f}%，全店 {total_all:,.2f}）')
    print(f'清单已写入 {out}')
    print('填好「权威标签」列后回填：')
    print(f'  python scripts/import_sycm_product_tags.py --file "{out}" --dry-run')
    print(f'  python scripts/import_sycm_product_tags.py --file "{out}"')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
