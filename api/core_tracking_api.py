"""核心款追踪 API。

三个只读端点：
- `GET /api/core-tracking/products`：核心款清单（标签优先，缺失时按成交金额兜底）
- `GET /api/core-tracking/candidates`：选款器候选（全店商品，不受「核心款」标签收窄）
- `GET /api/core-tracking/daily`：单款逐日明细，对应飞书原表的一行一天
"""
import re
from datetime import date as _date

from flask import Blueprint, request

from api.api_response import failure, success
from db import get_db, get_shop_id
from services import core_tracking_service as service

core_tracking_bp = Blueprint('core_tracking_domain', __name__)

_DATE_PATTERN = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_MAX_LIMIT = 30
_MAX_PICKER_LIMIT = 200


def _parse_date(value, label):
    if value in (None, ''):
        return None
    text = str(value).strip()
    if not _DATE_PATTERN.match(text):
        raise ValueError(f'{label} 需为 YYYY-MM-DD')
    try:
        _date.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f'{label} 不是有效日期') from error
    return text


def _parse_range():
    """解析并校验 start/end；区间倒置直接报错，不要静默返回空数据。

    倒置区间如果放行，前端拿到的就是 `items: []`，页面会显示
    「该区间没有可追踪的核心款」——把用户填错日期误报成「没有核心款」。
    """
    start = _parse_date(request.args.get('start'), 'start')
    end = _parse_date(request.args.get('end'), 'end')
    if start and end and start > end:
        raise ValueError(f'start({start}) 不能晚于 end({end})')
    return start, end


def _parse_limit(value):
    if value in (None, ''):
        return service.DEFAULT_LIMIT
    try:
        limit = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError('limit 需为整数') from error
    return max(1, min(limit, _MAX_LIMIT))


@core_tracking_bp.route('/api/core-tracking/products')
def core_products():
    try:
        start, end = _parse_range()
        limit = _parse_limit(request.args.get('limit'))
    except ValueError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)

    shop_id = get_shop_id()
    with get_db() as conn:
        result = service.list_core_products(conn, start, end, shop_id, limit)

    availability = 'available' if result['available'] else 'no-data'
    limitations = []
    if result.get('mode') == 'auto':
        limitations.append('还没有商品打「核心款」标签，当前按区间成交金额 Top N 兜底排序，可在「选择商品」里点星标固定清单')
    return success(
        result,
        availability=availability,
        filters={'start': result.get('start'), 'end': result.get('end'), 'limit': limit},
        missing_inputs=result.get('missing_inputs', []),
        limitations=limitations,
        evidence=[{'source': 'daily_data', 'row_count': len(result.get('items', []))},
                  {'source': 'promotion_daily_facts', 'row_count': len(result.get('items', []))},
                  {'source': 'sycm_item_flow_source_daily', 'row_count': len(result.get('items', []))}],
        assumptions=[
            '核心款优先取打了「核心款」标签的商品，未打标签时按区间成交金额 Top N 兜底',
            '推广花费优先取万相台 channel=全部 的花费，缺失时回退商品日报花费',
            '搜索/访客/手淘推荐/直通车/引力魔方均为访客数，多触点口径下相加可大于总访客',
        ],
    )


@core_tracking_bp.route('/api/core-tracking/candidates')
def core_candidates():
    """选款器用的全店商品候选（带主图），不受「核心款」标签限制。"""
    try:
        start, end = _parse_range()
    except ValueError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    raw_limit = request.args.get('limit')
    try:
        limit = int(raw_limit) if raw_limit not in (None, '') else service.DEFAULT_LIMIT_PICKER
    except (TypeError, ValueError):
        return failure('VALIDATION_ERROR', 'limit 需为整数', status=422)
    limit = max(1, min(limit, _MAX_PICKER_LIMIT))
    query = str(request.args.get('q') or '').strip()[:60]

    shop_id = get_shop_id()
    with get_db() as conn:
        result = service.list_products(conn, start, end, shop_id, query, limit)

    availability = 'available' if result['available'] else 'no-data'
    limitations = []
    if query and not result['available']:
        limitations.append(f'没有标题或商品 ID 命中「{query}」的商品')
    return success(
        result,
        availability=availability,
        filters={'start': result.get('start'), 'end': result.get('end'),
                 'q': query, 'limit': limit},
        missing_inputs=result.get('missing_inputs', []),
        limitations=limitations,
        evidence=[{'source': 'products', 'row_count': len(result.get('items', []))},
                  {'source': 'daily_data', 'row_count': len(result.get('items', []))}],
        assumptions=['候选按区间成交金额倒序，只列出该区间内有商品日报的商品'],
    )


@core_tracking_bp.route('/api/core-tracking/daily')
def core_daily():
    product_id = str(request.args.get('product_id') or '').strip()
    if not product_id:
        return failure('VALIDATION_ERROR', '缺少 product_id', status=422)
    try:
        start, end = _parse_range()
    except ValueError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)

    shop_id = get_shop_id()
    with get_db() as conn:
        result = service.product_daily(conn, product_id, start, end, shop_id)

    availability = 'available' if result['available'] else 'no-data'
    missing_fields = result.get('missing_fields', [])
    limitations = []
    if 'flow_source' in missing_fields:
        limitations.append('部分日期的流量来源未采集，手淘推荐/直通车/引力魔方在那些天显示为空而非 0')
    return success(
        result,
        availability=availability,
        filters={'product_id': product_id, 'start': result.get('start'), 'end': result.get('end')},
        missing_fields=missing_fields,
        missing_inputs=result.get('missing_inputs', []),
        limitations=limitations,
        evidence=[{'source': source, 'row_count': len(result.get('rows', []))}
                  for source in result.get('sources', [])],
        assumptions=[
            '总投产=归因成交/花费；直接投产=直接成交/花费',
            '加购成本=花费/推广加购；拉新成本=花费/推广新客',
            '手淘推荐/直通车/引力魔方为生意参谋流量来源口径的访客数',
        ],
    )
