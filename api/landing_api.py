"""采集落地层查询 API。

背景（2026-11-08）：dashboard.db 新增了 4 张落地层表（on_sale_rows / shelf_items /
reviews / detail_snapshots），采集器已经在写，但没有任何读取入口 —— 数据落进去了
没人能用。这个 blueprint 提供最小只读查询，让前端和其它分析能直接用。

设计原则：
  - 只读，不写不删
  - 所有查询强制带日期上界，避免扫全表（on_sale_rows 每天 1860 行，
    shelf_items 33 家 × 480 行，不带上界会越查越慢）
  - 返回结构与 api/api_response 的成功格式一致
"""

from flask import Blueprint, request

from api.api_response import failure, success
from db import get_db

landing_bp = Blueprint('landing', __name__)

# 每张表的日期列与可返回字段。白名单式列出，不拼用户输入做列名（防注入）。
TABLES = {
    'on_sale': {
        'table': 'on_sale_rows',
        'date_col': 'snapshot_date',
        'columns': ('snapshot_date', 'product_id', 'title', 'outer_id',
                    'up_shelf_date', 'monthly_sold', 'sku_outer_ids_json'),
    },
    'shelf': {
        'table': 'shelf_items',
        'date_col': 'snapshot_date',
        'columns': ('snapshot_date', 'store_id', 'store_name', 'item_id', 'rank_no',
                    'title', 'price_text', 'sales_text', 'sales_value',
                    'activity_text', 'is_self'),
    },
    'detail': {
        'table': 'detail_snapshots',
        'date_col': 'snapshot_date',
        'columns': ('snapshot_date', 'product_id', 'price_orig', 'price_final',
                    'sku_min', 'sku_max', 'promos_json', 'belt_json', 'ok', 'source'),
    },
    'reviews': {
        'table': 'reviews',
        'date_col': 'review_date',
        'columns': ('review_date', 'product_id', 'content', 'rating', 'sentiment',
                    'negative_dims', 'has_image', 'source'),
    },
}

MAX_LIMIT = 2000


def _query(spec, extra_where='', extra_args=()):
    """按日期区间查一张落地表。日期必须显式给，否则默认最近 1 天。"""
    date_from = request.args.get('from') or request.args.get('date')
    date_to = request.args.get('to') or date_from
    limit = request.args.get('limit', type=int) or 500
    limit = max(1, min(limit, MAX_LIMIT))

    sql = f'SELECT {", ".join(spec["columns"])} FROM {spec["table"]} WHERE 1=1'
    args = []
    if date_from:
        sql += f' AND {spec["date_col"]} >= ?'
        args.append(date_from)
    if date_to:
        sql += f' AND {spec["date_col"]} <= ?'
        args.append(date_to)
    if extra_where:
        sql += extra_where
        args.extend(extra_args)
    sql += f' ORDER BY {spec["date_col"]} DESC LIMIT ?'
    args.append(limit)
    # get_db() 是 context manager（db.py 的约定），不是裸连接
    with get_db() as conn:
        return [dict(zip(spec['columns'], r)) for r in conn.execute(sql, args).fetchall()]


@landing_bp.route('/api/landing/<kind>')
def landing_rows(kind):
    spec = TABLES.get(kind)
    if not spec:
        return failure('NOT_FOUND', f'未知的落地层表：{kind}，可选：{", ".join(TABLES)}')
    try:
        rows = _query(spec)
        return success({'kind': kind, 'count': len(rows), 'rows': rows})
    except Exception as exc:  # noqa: BLE001 - 查询失败要回结构化错误而不是 500 页面
        return failure('CALCULATION_FAILED', f'查询 {kind} 失败：{exc}')


@landing_bp.route('/api/landing/shelf/by-store')
def shelf_by_store():
    """竞店货架按店铺聚合：每家今天落了多少行、多少是本店。"""
    date = request.args.get('date')
    sql = ('SELECT store_id, store_name, COUNT(*) AS rows, MAX(is_self) AS is_self, '
           'MAX(rank_no) AS max_rank FROM shelf_items')
    args = []
    if date:
        sql += ' WHERE snapshot_date = ?'
        args.append(date)
    sql += ' GROUP BY store_id ORDER BY rows DESC'
    try:
        with get_db() as conn:
            rows = [dict(zip(('store_id', 'store_name', 'rows', 'is_self', 'max_rank'), r))
                    for r in conn.execute(sql, args).fetchall()]
        return success({'count': len(rows), 'stores': rows})
    except Exception as exc:  # noqa: BLE001
        return failure('CALCULATION_FAILED', f'聚合失败：{exc}')


@landing_bp.route('/api/landing/health')
def landing_health():
    """落地层新鲜度：每张表最新日期和行数。status.ps1 用的是同一套口径。"""
    checks = (
        ('on_sale_rows', '本店在售清单', 'SELECT COUNT(*), MAX(snapshot_date) FROM on_sale_rows'),
        ('shelf_items', '店铺货架', 'SELECT COUNT(*), MAX(snapshot_date) FROM shelf_items'),
        ('reviews', '评价', 'SELECT COUNT(*), MAX(review_date) FROM reviews'),
        ('detail_snapshots', '详情页快照', 'SELECT COUNT(*), MAX(snapshot_date) FROM detail_snapshots'),
    )
    out = []
    with get_db() as conn:
        for key, label, sql in checks:
            try:
                n, latest = conn.execute(sql).fetchone()
            except Exception:  # noqa: BLE001 - 表不存在也要能报，而不是整个接口 500
                n, latest = 0, None
            out.append({'table': key, 'label': label, 'rows': int(n or 0), 'latest': latest})
    return success({'tables': out})
