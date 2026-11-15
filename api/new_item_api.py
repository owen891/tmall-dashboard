# -*- coding: utf-8 -*-
"""竞店新品监控 API（/api/new-item/*）。

定位：市场分析下的**新品维度** —— 「竞店最近上了什么」，不是「谁卖得好」。

三个端点：
    /api/new-item/status    采集状态（表是否就绪、最新采集时间、店数）
    /api/new-item/stores    竞店清单
    /api/new-item/items     某次采集的新品明细（可按店筛选）

口径提醒（响应里显式带出，避免前端误读）：
    rank_in_store 是**店内按上新时间倒序的名次**（1 = 该店最新上的），
    不是类目成交排名。要看成交排名请走 /api/sycm/ 的 market item rank。
"""
from flask import Blueprint, request

from api.api_response import success, failure
from db import get_connection
from repos import new_item_repo

new_item_bp = Blueprint('new_item', __name__, url_prefix='/api/new-item')

RANK_SEMANTICS = 'store_newest_order'


def _guard():
    """表未建时统一返回 available=false，而不是 500。"""
    if not new_item_repo.new_item_schema_ready():
        return failure('NEW_ITEM_NOT_READY', '新品监控数据尚未导入（先跑 collectors/collect_new_item_monitor.py）')
    return None


@new_item_bp.route('/status', methods=['GET'])
def status():
    blocked = _guard()
    if blocked:
        return blocked
    latest = new_item_repo.latest_capture()
    summary = new_item_repo.batch_summary()
    total_stores = len(new_item_repo.store_list())
    return success({
        'latest_capture': latest['latest'],
        'store_count': latest['stores'],
        'total_stores_known': total_stores,
        'batch': summary,
        'batch_note': '最新一批覆盖 %d 家店，库内共登记 %d 家；'
                      '各店采集节奏不同，未进最新一批不表示该店没有数据' % (
                          summary.get('stores', 0), total_stores),
        'rank_semantics': RANK_SEMANTICS,
        'rank_semantics_note': 'rank_in_store 是店内按上新时间倒序的名次，不是类目成交排名',
    })


@new_item_bp.route('/stores', methods=['GET'])
def stores():
    blocked = _guard()
    if blocked:
        return blocked
    rows = new_item_repo.store_list()
    return success({'count': len(rows), 'stores': rows})


@new_item_bp.route('/items', methods=['GET'])
def items():
    blocked = _guard()
    if blocked:
        return blocked
    captured_at = (request.args.get('captured_at') or '').strip() or None
    store_id = (request.args.get('store_id') or '').strip()
    try:
        limit = min(max(int(request.args.get('limit', 500)), 1), 2000)
    except (TypeError, ValueError):
        return failure('BAD_LIMIT', 'limit 必须是 1..2000 的整数')

    result = new_item_repo.new_items_at(captured_at, store_id=store_id, limit=limit)
    if not result['rows']:
        return failure('NO_DATA', '没有该批次的新品数据')

    rows = result['rows']
    return success({
        'captured_at': result['captured_at'],
        'batch_window_start': result['window'],
        'batch_window_note': '采集串行逐店执行，同批各店时间戳不同；'
                             '本批为 [batch_window_start, captured_at] 区间',
        'requested_captured_at': captured_at,
        'store_id': store_id or None,
        'count': len(rows),
        'stores_in_result': len({row['store_id'] for row in rows}),
        'rank_semantics': RANK_SEMANTICS,
        'rank_semantics_note': 'rank_in_store 是店内按上新时间倒序的名次，不是类目成交排名',
        'items': rows,
    })


@new_item_bp.route('/item/<item_id>/appearances', methods=['GET'])
def appearances(item_id):
    blocked = _guard()
    if blocked:
        return blocked
    rows = new_item_repo.new_item_appearances(item_id)
    if not rows:
        return failure('NO_DATA', f'商品 {item_id} 没有新品采集记录')
    return success({
        'item_id': item_id,
        'appearances': len(rows),
        'stores': len({row['store_id'] for row in rows}),
        'timeline': rows,
    })


@new_item_bp.route('/potential', methods=['GET'])
def potential():
    """入池以来增长潜力：按 fatiaocheng 的口径逐个商品判定。

    这是本页的核心 —— 不是罗列「谁上了什么」，而是判断「谁在起量」。

    判定分三类：
      qualified   观察 >1 天且增长 → 潜力产品
      watch       观察中/从零起量/平或降
      insufficient 数据不足（口径未确认、模糊销量、累计回退、观察窗口不足）

    ⚠ 数据不足占比通常很高（实测 4701 个商品里 2205 个）——
    这不是 bug，是口径严格的结果：33 家店里 10 家没登记累计口径，
    它们的商品全部无法计算增长率。前端必须把这个数摆出来，
    否则会被当成「大部分商品没潜力」。
    """
    blocked = _guard()
    if blocked:
        return blocked

    from repos.new_item_potential import evaluate_many, STATUS_QUALIFIED, STATUS_WATCH

    store_id = (request.args.get('store_id') or '').strip()
    quick = (request.args.get('quick') or 'all').strip()
    try:
        limit = min(max(int(request.args.get('limit', 200)), 1), 2000)
    except (TypeError, ValueError):
        return failure('BAD_LIMIT', 'limit 必须是 1..2000 的整数')

    conn = get_connection()
    try:
        history = new_item_repo.new_item_history(conn)
    finally:
        conn.close()

    if store_id:
        history = [item for item in history if item['store_id'] == store_id]
    if not history:
        return failure('NO_DATA', '没有可用于增长判定的历史快照')

    results, end_day = evaluate_many(history)

    counts = {
        STATUS_QUALIFIED: 0,
        STATUS_WATCH: 0,
        'insufficient': 0,
    }
    for item in results:
        counts[item['status']] = counts.get(item['status'], 0) + 1

    filtered = results
    if quick == 'potential':
        filtered = [item for item in results if item['status'] == STATUS_QUALIFIED]
    elif quick == 'watch':
        filtered = [item for item in results if item['status'] == STATUS_WATCH]
    elif quick == 'insufficient':
        filtered = [item for item in results if item['status'] != STATUS_QUALIFIED
                    and item['status'] != STATUS_WATCH]
    elif quick == 'zero':
        filtered = [item for item in results if item.get('zero_start')]

    # 排序严格对齐 fatiaocheng 的 comparePotential：
    #   观察天数升序 → 口径 → 暂估 → 增长率降序 → 净增量降序 → item_id
    #
    # 「观察天数升序」排在最前是刻意的：5 天和 16 天的增长率不可比，
    # 先把同观察期的放一起，组内再看增长率。只按增长率排会把
    # 「1→71 人 = +7000%」这种小基数噪声顶到最前面。
    def sort_key(item):
        return (
            item.get('observation_days') or 0,
            str(item.get('basis') or ''),
            1 if item.get('provisional') else 0,
            -(item.get('growth_rate') if item.get('growth_rate') is not None else float('-inf')),
            -((item.get('net_increase') if item.get('net_increase') is not None else float('-inf'))),
            str(item.get('item_id') or ''),
        )

    filtered = sorted(filtered, key=sort_key)

    # 把商品快照合并进来：标题/图/活动/价格只存在于带 captured_at 的最新行，
    # 历史行这些字段是空的。不合并的话卡片只能显示一串 ID，看不出是什么商品。
    snapshots = {}
    conn = get_connection()
    try:
        for row in conn.execute(
            '''SELECT store_id, item_id, title, pic_url, item_url, price, price_note,
                      sales_text, activity, rank_in_store, captured_at
                 FROM new_item_snapshot
                WHERE COALESCE(title, '') <> ''
                ORDER BY captured_at'''
        ).fetchall():
            snapshots[f"{row['store_id']}|{row['item_id']}"] = dict(row)
    finally:
        conn.close()

    enriched = []
    for item in filtered[:limit]:
        item = dict(item)
        snap = snapshots.get(f"{item['store_id']}|{item['item_id']}") or {}
        title = snap.get('title') or ''
        item.update({
            'title': title,
            # 有些商品只在历史快照里出现过、从未进入该店当前「新品前 100」，
            # 源库就没有它们的标题（实测 1401 个）。前端据此显示「已掉榜」而不是空白。
            'identity_missing': not bool(title),
            'pic_url': snap.get('pic_url') or '',
            'item_url': snap.get('item_url') or '',
            'price': snap.get('price'),
            'price_note': snap.get('price_note') or '',
            'sales_text': snap.get('sales_text') or '',
            'current_rank': snap.get('rank_in_store'),
            'activity': snap.get('activity') or '',
            'snapshot_at': snap.get('captured_at'),
        })
        enriched.append(item)

    return success({
        'end_day': end_day.isoformat(),
        'total': len(results),
        'counts': counts,
        'counts_note': '数据不足占比高是口径严格所致：累计口径未登记、'
                       '销量为分档值、累计回退的商品都不计算增长率',
        'returned': len(enriched),
        'items': enriched,
    })


@new_item_bp.route('/potential/<item_id>/trend', methods=['GET'])
def potential_trend(item_id):
    """单个商品的入池以来逐日趋势（给卡片的迷你趋势线用）。"""
    blocked = _guard()
    if blocked:
        return blocked
    from repos.new_item_potential import evaluate_many

    store_id = (request.args.get('store_id') or '').strip()
    conn = get_connection()
    try:
        history = new_item_repo.new_item_history(conn)
    finally:
        conn.close()

    target = [
        item for item in history
        if item['item_id'] == item_id and (not store_id or item['store_id'] == store_id)
    ]
    if not target:
        return failure('NO_DATA', f'商品 {item_id} 没有历史快照')
    results, end_day = evaluate_many(target)
    return success({'end_day': end_day.isoformat(), 'trends': results})
