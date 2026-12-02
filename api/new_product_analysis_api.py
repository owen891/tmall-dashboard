# -*- coding: utf-8 -*-
"""新品分析 API（``/api/products/new-analysis``）。

商品页「新品分析」的唯一数据入口：最近 N 天上架商品的潜力评分、S/A/B/C 分层、
以及每一层的推广预算/ROI/费比标准。计算全部在
``services.new_product_analysis_service`` 里完成，本模块只做参数校验、店铺
scope 保护和筛选/排序/截断。
"""
from datetime import datetime

from flask import Blueprint, request

from api.api_response import failure, success
from db import get_db, get_shop_id, legacy_shop_id
from services.new_product_analysis_service import (
    MAX_WINDOW_DAYS,
    MIN_WINDOW_DAYS,
    analyze_new_products,
    analyze_product_trend,
)
from services.category_mode_service import SOCK_LABEL, mode_to_label, requested_category_mode
from services.shop_scope_service import current_request_shop_id


new_product_analysis_bp = Blueprint('new_product_analysis', __name__)

_SORT_FIELDS = {
    'score', 'net_sales', 'days_online', 'roi', 'conversion_rate',
    'expense_ratio', 'list_date', 'cart_rate',
}


def _reject_named_shop_read():
    """on_sale_rows / products / daily_data 仍是单店表，命名店铺必须 fail closed。"""
    shop_id = current_request_shop_id() or get_shop_id()
    if shop_id in ('default', legacy_shop_id()):
        return None
    return failure(
        'UNSUPPORTED_SCOPE',
        f'新品分析当前仅支持 default 店铺 scope，不允许访问 shop_id={shop_id}',
        {'shop_id': shop_id},
        status=422,
    )


def _parse_int(name, default, low, high):
    raw = request.args.get(name)
    if raw is None or raw == '':
        return default, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, failure('VALIDATION_ERROR', f'{name} 必须是 {low}..{high} 的整数', status=422)
    if value < low or value > high:
        return None, failure('VALIDATION_ERROR', f'{name} 必须是 {low}..{high} 的整数', status=422)
    return value, None


@new_product_analysis_bp.get('/api/products/new-analysis/<product_id>/trend')
def new_product_trend(product_id):
    rejected = _reject_named_shop_read()
    if rejected is not None:
        return rejected
    days, error = _parse_int('days', 30, MIN_WINDOW_DAYS, MAX_WINDOW_DAYS)
    if error is not None:
        return error
    end_raw = (request.args.get('end') or '').strip()
    if end_raw:
        try:
            datetime.strptime(end_raw, '%Y-%m-%d')
        except ValueError:
            return failure('VALIDATION_ERROR', 'end 必须是 YYYY-MM-DD', {'end': end_raw}, status=422)

    with get_db() as conn:
        payload = analyze_product_trend(conn, product_id, end_date=end_raw or None, days=days)
    evidence = [{'source': 'daily_data', 'row_count': len(payload['series']),
                 'version': payload['window'].get('end')}]
    if not payload.get('data_days'):
        return success(
            payload, availability='no-data', evidence_level='insufficient',
            limitations=payload.get('limitations') or ['窗口内没有逐日数据'],
            evidence=evidence,
        )
    return success(payload, evidence=evidence)


@new_product_analysis_bp.get('/api/products/new-analysis')
def new_product_analysis():
    rejected = _reject_named_shop_read()
    if rejected is not None:
        return rejected

    days, error = _parse_int('days', 30, MIN_WINDOW_DAYS, MAX_WINDOW_DAYS)
    if error is not None:
        return error
    limit, error = _parse_int('limit', 300, 1, 500)
    if error is not None:
        return error

    end_raw = (request.args.get('end') or '').strip()
    if end_raw:
        try:
            datetime.strptime(end_raw, '%Y-%m-%d')
        except ValueError:
            return failure('VALIDATION_ERROR', 'end 必须是 YYYY-MM-DD', {'end': end_raw}, status=422)

    tier = (request.args.get('tier') or '').strip().upper()
    if tier and tier not in {'S', 'A', 'B', 'C'}:
        return failure('VALIDATION_ERROR', 'tier 只支持 S/A/B/C', {'tier': tier}, status=422)
    action = (request.args.get('action') or '').strip()
    search = (request.args.get('search') or '').strip().lower()
    sort = (request.args.get('sort') or 'score').strip()
    if sort not in _SORT_FIELDS:
        return failure('VALIDATION_ERROR', f'sort 只支持 {", ".join(sorted(_SORT_FIELDS))}', status=422)
    order = (request.args.get('order') or 'desc').strip().lower()
    if order not in {'asc', 'desc'}:
        return failure('VALIDATION_ERROR', 'order 只支持 asc/desc', status=422)

    mode = requested_category_mode()
    if mode == 'sock':
        scope = {'mode': 'sock', 'label': SOCK_LABEL}
    elif mode and mode != 'all':
        label = mode_to_label(mode)
        scope = {'mode': 'label', 'label': label} if label else {'mode': 'all'}
    else:
        scope = {'mode': 'all'}

    with get_db() as conn:
        payload = analyze_new_products(
            conn, end_date=end_raw or None, window_days=days, scope=scope,
        )

    rows = payload['items']
    filtered = rows
    if tier:
        filtered = [row for row in filtered if row['tier'] == tier]
    if action:
        filtered = [row for row in filtered if row['action'] == action]
    if search:
        filtered = [
            row for row in filtered
            if search in str(row.get('product_id') or '').lower()
            or search in str(row.get('title') or '').lower()
        ]

    def sort_value(row):
        value = row.get(sort)
        if value is None:
            # 缺失值永远排在最后，不伪装成 0。
            return (1, 0)
        return (0, value)

    # Unknown metrics stay last in both sorting directions.
    filtered = (sorted([row for row in filtered if row.get(sort) is not None],
                       key=sort_value, reverse=(order == 'desc'))
                + [row for row in filtered if row.get(sort) is None])
    payload['filtered_count'] = len(filtered)
    payload['returned'] = len(filtered[:limit])
    payload['items'] = filtered[:limit]
    payload['filters'] = {
        'days': days,
        'end': end_raw or payload['window']['end'],
        'tier': tier or None,
        'action': action or None,
        'search': search or None,
        'sort': sort,
        'order': order,
        'limit': limit,
    }

    evidence = [
        {'source': 'on_sale_rows', 'row_count': payload['summary'].get('new_count', 0),
         'version': payload['source'].get('snapshot_date')},
        {'source': 'daily_data', 'row_count': payload['summary'].get('new_count', 0),
         'version': payload['source'].get('daily_end')},
    ]
    if not rows:
        return success(
            payload, availability='no-data', evidence_level='insufficient',
            limitations=payload.get('limitations') or ['窗口内没有上架商品'],
            evidence=evidence,
        )
    lagging = payload['source'].get('daily_end') != payload['window'].get('end')
    return success(
        payload, evidence=evidence, limitations=payload.get('limitations') or [],
        availability='partial' if lagging else 'available',
        evidence_level='partial' if lagging else 'full',
        freshness=payload['source'],
    )