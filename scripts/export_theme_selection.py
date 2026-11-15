# -*- coding: utf-8 -*-
"""按推广主题（自由文本主题名）从看板库匹配商品并按销量排序导出 XLSX。

背景：看板的商品标签只有两种口径——生意参谋标签（products.shop_label，
标注品类/运营分组，如「非标袜子女」「标品袜子」）和人工自定义标签
（product_tags 表，几乎没人用）。没有「主题」这一维度（万相台主题选品
是外部操作），所以主题只能按商品标题关键词组匹配。

用法：
    python scripts/export_theme_selection.py
    python scripts/export_theme_selection.py --start 2026-09-30 --end 2026-10-29
    python scripts/export_theme_selection.py --top 30 --out exports/themes.xlsx

每个主题 = 若干「必须组」，组内命中任一关键词即算该组通过（AND of ORs）。
这样「羊毛加厚中筒袜」= [羊毛] AND [加厚|保暖] AND [中筒]，不会因为标题
只写「加厚羊毛袜」就漏掉中筒变体。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = PROJECT_ROOT / 'data' / 'dashboard.db'
DEFAULT_SHOP = '3828498662'

# 主题名 -> 必须组列表（组内 OR，组间 AND）
THEMES: dict[str, list[list[str]]] = {
    '小腿袜冬加厚': [['小腿袜'], ['加厚', '保暖', '冬', '羊毛', '绒']],
    '秋冬女袜': [['秋冬', '秋季', '秋款'], ['女']],
    '冬季袜子': [['冬季', '冬天', '冬款']],
    '羊毛袜': [['羊毛', '羊绒', '美利奴']],
    # 「纯羊毛」在架商品为 0，用美利奴/高含量羊毛做代理口径
    '纯羊毛袜品质对比': [['纯羊毛', '全羊毛', '100%羊毛', '美利奴']],
    '冬季保暖袜子推荐': [['冬季', '冬天'], ['保暖', '加厚', '绒']],
    '厚袜子': [['厚袜', '加厚', '加绒']],
    '羊毛加厚中筒袜': [['羊毛', '美利奴'], ['加厚', '保暖'], ['中筒']],
}

# 不参与选品的标签：清库存/已下架品不值得投
EXCLUDED_LABELS = ('淘汰商品', '卖完下架')

SORT_LABELS = {
    'amount': '销售额',
    'qty': '销量(件)',
    'buyers': '支付人数',
}


def fetch_rows(conn: sqlite3.Connection, shop_id: str, start: str, end: str) -> list[dict]:
    rows = conn.execute(
        '''
        SELECT p.product_id, p.title, COALESCE(p.shop_label, '') AS label,
               COALESCE(p.tier, '') AS tier,
               SUM(d.payment_amount) AS amount,
               SUM(d.payment_qty) AS qty,
               SUM(d.buyers) AS buyers,
               SUM(d.net_sales) AS net_sales,
               SUM(d.refund_amount) AS refund_amount
          FROM daily_data d
          JOIN products p ON p.product_id = d.product_id
         WHERE d.shop_id = ? AND d.date BETWEEN ? AND ? AND p.status = 'active'
         GROUP BY p.product_id
        HAVING amount > 0
        ''',
        (shop_id, start, end),
    ).fetchall()
    return [dict(r) for r in rows]


def match(row: dict, groups: list[list[str]]) -> bool:
    title = row['title'] or ''
    return all(any(kw in title for kw in group) for group in groups)


def select(rows: list[dict], groups: list[list[str]], sort_key: str) -> list[dict]:
    # 同一个商品可能命中多个主题，必须拷一份再写 rank，否则后一个主题会
    # 覆盖前一个主题里同一个 dict 的排名。
    hits = [
        dict(r) for r in rows
        if match(r, groups) and not any(x in r['label'] for x in EXCLUDED_LABELS)
    ]
    hits.sort(key=lambda r: -(r[sort_key] or 0))
    for index, row in enumerate(hits, 1):
        row['rank'] = index
        row['url'] = f'https://detail.tmall.com/item.htm?id={row["product_id"]}'
    return hits


def write_xlsx(result: dict[str, list[dict]], out: Path, start: str, end: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment

    workbook = Workbook()
    workbook.remove(workbook.active)

    header = ['排名', '商品ID', '标题', '生意参谋标签', '分层', '销售额', '销量(件)',
              '支付人数', '净销售额', '退款金额', '客单价', '链接']
    widths = [6, 16, 52, 14, 10, 12, 10, 10, 12, 12, 10, 46]

    overview = workbook.create_sheet('主题汇总')
    overview.append(['主题', '命中商品数', '销售额合计', '销量合计(件)', '匹配规则'])
    for cell in overview[1]:
        cell.font = Font(bold=True)
    for theme, hits in result.items():
        rule = ' AND '.join('(' + '|'.join(g) + ')' for g in THEMES[theme])
        overview.append([
            theme, len(hits),
            round(sum(h['amount'] or 0 for h in hits), 2),
            int(sum(h['qty'] or 0 for h in hits)),
            rule,
        ])
    for col, width in zip('ABCDE', [26, 14, 16, 16, 56]):
        overview.column_dimensions[col].width = width

    for theme, hits in result.items():
        # 工作表名上限 31 字符，且不能含 : \ / ? * [ ]
        name = theme[:31]
        sheet = workbook.create_sheet(name)
        sheet.append(header)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal='center')
        for hit in hits:
            amount = hit['amount'] or 0
            buyers = hit['buyers'] or 0
            sheet.append([
                hit['rank'], hit['product_id'], hit['title'], hit['label'], hit['tier'],
                round(amount, 2), int(hit['qty'] or 0), int(buyers),
                round(hit['net_sales'] or 0, 2), round(hit['refund_amount'] or 0, 2),
                round(amount / buyers, 2) if buyers else 0,
                hit['url'],
            ])
        for col, width in zip('ABCDEFGHIJKL', widths):
            sheet.column_dimensions[col].width = width
        sheet.freeze_panes = 'C2'

    out.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(out)


def main() -> int:
    parser = argparse.ArgumentParser(description='按主题匹配商品并按销量排序导出 XLSX')
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--shop-id', default=DEFAULT_SHOP)
    parser.add_argument('--start', default='2026-09-30')
    parser.add_argument('--end', default='2026-10-29')
    parser.add_argument('--top', type=int, default=30, help='每个主题导出前 N 个')
    parser.add_argument('--sort', default='amount', choices=list(SORT_LABELS))
    parser.add_argument('--out', default=str(PROJECT_ROOT / 'exports' / 'theme_selection.xlsx'))
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f'库文件不存在：{db_path}')

    conn = sqlite3.connect(f'file:{db_path.as_posix()}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = fetch_rows(conn, args.shop_id, args.start, args.end)
    finally:
        conn.close()
    if not rows:
        raise SystemExit(f'{args.start}~{args.end} 没有销量数据，检查日期窗口')

    result = {theme: select(rows, groups, args.sort)[: args.top] for theme, groups in THEMES.items()}
    out = Path(args.out)
    write_xlsx(result, out, args.start, args.end)

    print(f'窗口 {args.start}~{args.end}｜有销量商品 {len(rows)} 个｜排序 {SORT_LABELS[args.sort]}')
    for theme, hits in result.items():
        total = sum(h['amount'] or 0 for h in hits)
        print(f'  {theme:<22} 前{len(hits):>2}个  销售额合计 ¥{total:>12,.0f}')
    print(f'\n已导出：{out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
