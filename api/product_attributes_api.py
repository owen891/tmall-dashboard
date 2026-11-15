# -*- coding: utf-8 -*-
"""商品属性打标与主题选品查询接口。

数据来自 ``product_attributes`` / ``product_themes``（由
``scripts/import_product_attributes.py`` 从产品矩阵表与主题投放清单导入）。
这里只读，不提供写入口——属性口径由源 Excel 决定，避免库内出现第二套。

路由：
    GET /api/product-attributes
        按属性维度筛选商品，可带销量排序。
    GET /api/product-attributes/facets
        返回各维度的可选值及商品数，供前端下拉。
    GET /api/product-themes
        主题清单（哪个商品进了哪个主题、排第几、分级多少）。
"""
from __future__ import annotations

from flask import Blueprint, request

from api.api_response import failure, success
from db import get_db, get_shop_id
from services.category_mode_service import category_filters_from_request
from services.product_attribute_vocab import FAMILY_VALUES, categories_for_family

product_attributes_bp = Blueprint('product_attributes', __name__)

# 可等值筛选的属性维度。key 是 query 参数名，value 是列名。
# 品类走 category_norm（已把矩阵「筒长」与主题「品类」两套词归一），
# 但 family 参数可以按族查（长筒 = 小腿袜+长筒袜+过膝袜）。
EQUALITY_FILTERS = {
    'category': 'category_norm',
    'category_family': None,  # 特殊处理：按 CATEGORY_FAMILY 展开
    'category_raw': 'category',
    'material': 'material_primary',
    'material_group': 'material_group',
    'material_tier': 'material_tier',
    'gender': 'gender_norm',
    'season': 'season_group',
    'season_raw': 'season',
    'thickness': 'thickness',
    'role': 'role',
    'grid_status': 'grid_status',
    'line': 'line',
    'style': 'style',
    'owner': 'owner',
    'action_tag': 'action_tag',
    'price_band': 'price_band',
    'new_old': 'new_old',
}

# 可排序字段：销量/销售额来自 daily_data 聚合，选品分来自主题清单。
SORT_COLUMNS = {
    'sales_qty': 'sales_qty',
    'payment_amount': 'payment_amount',
    'net_sales': 'net_sales',
    'buyers': 'buyers',
    'ad_spend': 'ad_spend',
    'selection_score': 'selection_score',
    'trend_score': 'trend_score',
    'gsv': 'gsv',
    # 主料百分比（真实成分，仅 115 个商品有值）
    'primary_material_pct': 'primary_material_pct',
}

# CATEGORY_FAMILY 的反向索引由 services/product_attribute_vocab 提供，
# 与导入器共用同一份定义，避免两处漂移。


def _like(value: str) -> str:
    """把逗号多值字段（feature/style/scene）的包含匹配转义后用 LIKE。"""
    escaped = value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def _period():
    return (request.args.get('start') or '').strip(), (request.args.get('end') or '').strip()


def build_filters(alias: str = 'a') -> tuple[list[str], list]:
    clauses: list[str] = []
    params: list = []
    for param, column in EQUALITY_FILTERS.items():
        raw = (request.args.get(param) or '').strip()
        if not raw or raw == 'all':
            continue
        values = [item.strip() for item in raw.split(',') if item.strip()]
        if not values:
            continue
        if param == 'category_family':
            values = categories_for_family(values)
            column = 'category_norm'
        if not column:
            continue
        placeholders = ','.join('?' * len(values))
        clauses.append(f'COALESCE({alias}.{column}, \'\') IN ({placeholders})')
        params.extend(values)

    # 多值字段按「包含」匹配：feature/style/scene 存的是逗号分隔串。
    for param, column in (('feature', 'feature'), ('style', 'style'), ('scene', 'scene')):
        raw = (request.args.get(param) or '').strip()
        if not raw or raw == 'all':
            continue
        clauses.append(f"COALESCE({alias}.{column}, '') LIKE ? ESCAPE '\\'")
        params.append(_like(raw))

    theme = (request.args.get('theme') or '').strip()
    if theme and theme != 'all':
        clauses.append('EXISTS (SELECT 1 FROM product_themes pt '
                       'WHERE pt.product_id = a.product_id AND pt.theme = ?)')
        params.append(theme)

    keyword = (request.args.get('search') or '').strip()
    if keyword:
        clauses.append("COALESCE(a.title, '') LIKE ? ESCAPE '\\'")
        params.append(_like(keyword))

    # 真实成分（usp-batch-1031 的天猫面料字段）：composition_contains 按
    # 成分名包含匹配，min_material_pct 按主料百分比下限筛。这两个维度
    # 只有 115 个商品有值，且比 material_tier 档层精确。
    #
    # 注意 min_material_pct 筛的是「主料」（占比最高的那一项）的百分比，
    # 不等于「某成分的百分比」——棉 65.9% 的商品可以含羊毛 3.5%，
    # primary_material_pct=65.9 照样过 30 的门槛。要按具体成分的含量筛，
    # 用 composition_contains + min_composition_pct 组合（走 JSON 解析）。
    composition = (request.args.get('composition_contains') or '').strip()
    if composition and composition != 'all':
        clauses.append("COALESCE(a.composition_text, '') LIKE ? ESCAPE '\\'")
        params.append(_like(composition))

    min_pct = request.args.get('min_material_pct', type=float)
    if min_pct is not None:
        clauses.append('a.primary_material_pct >= ?')
        params.append(min_pct)

    composition_min = request.args.get('min_composition_pct', type=float)
    if composition_min is not None and composition:
        # json_each 展开成分数组，按 {name 包含 composition, pct >= 阈值} 判存在。
        # 用 json_extract 而不是 ->> 运算符：后者在 SOME 上下文里会被
        # SQLite 解析成列名，产生 "no such column" 而不是报语法错。
        clauses.append(
            "EXISTS (SELECT 1 FROM json_each(COALESCE(a.composition_json, '[]')) ingredient "
            "WHERE instr(json_extract(ingredient.value, '$.name'), ?) > 0 "
            "  AND COALESCE(json_extract(ingredient.value, '$.pct'), 0) >= ?)"
        )
        params.extend([composition, composition_min])

    return clauses, params


def _sales_subquery(shop_id: str, start: str, end: str) -> tuple[str, list]:
    """销量窗口聚合。没给日期时返回空子查询，销量列全为 NULL。"""
    if not (start and end):
        return ('(SELECT NULL AS product_id, NULL AS sales_qty, NULL AS payment_amount, '
                'NULL AS net_sales, NULL AS buyers, NULL AS ad_spend WHERE 0)'), []
    sql = (
        '(SELECT product_id, SUM(payment_qty) AS sales_qty, '
        'SUM(payment_amount) AS payment_amount, SUM(net_sales) AS net_sales, '
        'SUM(buyers) AS buyers, SUM(ad_spend) AS ad_spend '
        'FROM daily_data WHERE shop_id = ? AND date BETWEEN ? AND ? GROUP BY product_id)'
    )
    return sql, [shop_id, start, end]


@product_attributes_bp.route('/api/product-attributes', methods=['GET'])
def list_product_attributes():
    """按属性维度筛选商品并按销量（或选品分）排序。"""
    start, end = _period()
    if start and end and start > end:
        return failure('VALIDATION_ERROR', 'start 不能晚于 end',
                       {'start': start, 'end': end}, status=422)

    sort_by = (request.args.get('sort') or 'sales_qty').strip()
    if sort_by not in SORT_COLUMNS:
        return failure('VALIDATION_ERROR', 'invalid sort',
                       {'sort': sort_by, 'allowed': sorted(SORT_COLUMNS)}, status=422)
    order = 'ASC' if (request.args.get('order') or 'desc').lower() == 'asc' else 'DESC'
    limit = max(1, min(request.args.get('limit', 50, type=int) or 50, 500))
    offset = max(0, request.args.get('offset', 0, type=int) or 0)

    clauses, params = build_filters()
    label_filters = category_filters_from_request()
    if label_filters.get('shop_label'):
        label = label_filters['shop_label']
        clauses.append("(p.shop_label = ? OR instr(',' || COALESCE(p.shop_label, '') || ',', ',' || ? || ',') > 0)")
        params.extend([label, label])

    where = ' AND '.join(['1=1', *clauses])
    sales_sql, sales_params = _sales_subquery(get_shop_id(), start, end)

    # 主题维度的排序/评分取「该商品在任一主题里的最好名次」，避免同一商品
    # 因为进了多个主题而重复出行。
    base = f'''
        FROM product_attributes a
        JOIN products p ON p.product_id = a.product_id
        LEFT JOIN {sales_sql} d ON d.product_id = a.product_id
        LEFT JOIN (
            SELECT product_id, MAX(selection_score) AS selection_score,
                   MAX(trend_score) AS trend_score, MAX(gsv) AS gsv,
                   MIN(rank) AS best_rank
              FROM product_themes GROUP BY product_id
        ) t ON t.product_id = a.product_id
        WHERE {where}
    '''
    query_params = [*sales_params, *params]

    allowed_sort = SORT_COLUMNS[sort_by]
    with get_db() as conn:
        total = conn.execute(f'SELECT COUNT(*) {base}', query_params).fetchone()[0]
        rows = conn.execute(
            f'''
            SELECT a.product_id, a.title, a.line, a.material_group, a.material_tier,
                   a.material_primary, a.category, a.category_norm, a.gender,
                   a.gender_norm, a.season, a.season_group, a.thickness,
                   a.feature, a.style, a.role, a.grid_status, a.recommend_action,
                   a.item_code, a.owner, a.new_old, a.action_tag, a.health_score,
                   a.price_band, a.specific_action,
                   a.composition_text, a.primary_material_pct,
                   p.shop_label, p.status,
                   d.sales_qty, d.payment_amount, d.net_sales, d.buyers, d.ad_spend,
                   t.selection_score, t.trend_score, t.gsv, t.best_rank
              {base}
             ORDER BY ({allowed_sort}) IS NULL, {allowed_sort} {order}, a.product_id
             LIMIT ? OFFSET ?
            ''',
            [*query_params, limit, offset],
        ).fetchall()

    data = [dict(row) for row in rows]
    return success(
        {'rows': data, 'total': total, 'start': start or None, 'end': end or None,
         'sort': sort_by, 'order': order.lower()},
        availability='available' if data else 'no-data',
        filters={'start': start, 'end': end,
                 **{key: request.args.get(key) for key in EQUALITY_FILTERS
                    if request.args.get(key)}},
        evidence=[{'source': 'product_attributes', 'row_count': len(data)},
                  {'source': 'product_themes', 'row_count': len(data)}],
        limitations=[] if start and end else ['未指定 start/end，销量列为空；选品分仍可用'],
    )


@product_attributes_bp.route('/api/product-attributes/facets', methods=['GET'])
def product_attribute_facets():
    """各维度可选值 + 商品数，供前端筛选器填充。"""
    facet_columns = {
        'category': 'category_norm',
        'category_raw': 'category',
        'material': 'material_primary',
        'material_group': 'material_group',
        'material_tier': 'material_tier',
        'gender': 'gender_norm',
        'season': 'season_group',
        'season_raw': 'season',
        'thickness': 'thickness',
        'role': 'role',
        'grid_status': 'grid_status',
        'line': 'line',
        # 第二批来源带来的维度（BI 打标表 + step5 + keyword 表）
        'style': 'style',
        'owner': 'owner',
        'action_tag': 'action_tag',
        'price_band': 'price_band',
        'new_old': 'new_old',
    }
    with get_db() as conn:
        facets = {}
        for name, column in facet_columns.items():
            rows = conn.execute(
                f"SELECT {column} AS value, COUNT(*) AS count FROM product_attributes "
                f"WHERE COALESCE({column}, '') <> '' GROUP BY {column} "
                f'ORDER BY count DESC, value'
            ).fetchall()
            facets[name] = [dict(row) for row in rows]
        facets['category_family'] = [
            {'value': family, 'count': len(categories), 'categories': categories}
            for family, categories in sorted(FAMILY_VALUES.items())
        ]
        themes = conn.execute(
            'SELECT theme, COUNT(*) AS count FROM product_themes '
            'GROUP BY theme ORDER BY count DESC, theme'
        ).fetchall()
        total = conn.execute('SELECT COUNT(*) FROM product_attributes').fetchone()[0]

    return success(
        {'facets': facets, 'themes': [dict(row) for row in themes], 'total': total},
        availability='available' if total else 'no-data',
        evidence=[{'source': 'product_attributes', 'row_count': total}],
    )


@product_attributes_bp.route('/api/product-themes', methods=['GET'])
def list_product_themes():
    """某个主题下的商品清单（按名次），或某商品进过的所有主题。"""
    theme = (request.args.get('theme') or '').strip()
    product_id = (request.args.get('product_id') or '').strip()
    limit = max(1, min(request.args.get('limit', 100, type=int) or 100, 500))

    clauses, params = [], []
    if theme:
        clauses.append('t.theme = ?')
        params.append(theme)
    if product_id:
        clauses.append('t.product_id = ?')
        params.append(product_id)
    if not clauses:
        return failure('VALIDATION_ERROR', '需要提供 theme 或 product_id',
                       {'allowed': ['theme', 'product_id']}, status=422)
    where = ' AND '.join(clauses)

    with get_db() as conn:
        rows = conn.execute(
            f'''
            SELECT t.theme, t.product_id, t.rank, t.link_grade, t.gsv, t.gsv_prev,
                   t.net_profit, t.profit_rate, t.expense_ratio, t.refund_rate,
                   t.visitors, t.conversion, t.sales_qty, t.trend_score,
                   t.selection_score, t.diagnosis,
                   a.title, a.category_norm, a.material_primary, a.gender_norm,
                   a.season_group, a.thickness
              FROM product_themes t
              LEFT JOIN product_attributes a ON a.product_id = t.product_id
             WHERE {where}
             ORDER BY t.theme, t.rank IS NULL, t.rank
             LIMIT ?
            ''',
            [*params, limit],
        ).fetchall()

    data = [dict(row) for row in rows]
    return success(
        {'rows': data, 'theme': theme or None, 'product_id': product_id or None},
        availability='available' if data else 'no-data',
        evidence=[{'source': 'product_themes', 'row_count': len(data)}],
    )
