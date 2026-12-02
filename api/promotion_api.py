from flask import Blueprint, request

from api.api_response import evidence_level_for, failure, limitations_for, success
from services.category_mode_service import category_filters_from_request
from services.promotion_matrix_service import promotion_matrix_service
from services.promotion_dimension_service import (
    PromotionDimensionValidationError,
    promotion_dimension_service,
)
from services.promotion_service import PromotionValidationError, promotion_service


promotion_bp = Blueprint('promotion_domain', __name__)


@promotion_bp.route('/api/promotion')
def promotion():
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    filters = {
        **{key: request.args.get(key) for key in ('channel', 'campaign_id', 'unit_id', 'product_id')},
        'channel': request.args.get('channel') or request.args.get('promotionChannel'),
    }
    filters.update(category_filters_from_request())
    group_by = request.args.get('group_by', 'channel')
    try:
        result = promotion_service.list(start_date, end_date, group_by, filters)
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    missing_ranges = result['missing_ranges']
    availability = 'available' if result['rows'] else 'no-data'
    missing_inputs = ['promotion_daily'] if not result['rows'] else []
    return success(
        result,
        availability=availability,
        capabilities=result['capabilities'],
        filters={**{key: value for key, value in filters.items() if value},
                 'start': start_date, 'end': end_date, 'group_by': group_by},
        missing_ranges=missing_ranges,
        missing_fields=result.get('missing_fields', []),
        source_batches=result['source_batches'],
        evidence_level=('partial' if result.get('missing_fields') or result.get('partial_fields') else
                        evidence_level_for(availability, missing_inputs=missing_inputs, missing_ranges=missing_ranges)),
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs, missing_ranges=missing_ranges) + result.get('limitations', []),
        freshness={'start': start_date, 'end': end_date},
        evidence=[{'source': 'promotion_daily_facts', 'row_count': len(result['rows'])}],
    )


@promotion_bp.route('/api/promotion/dimensions')
def promotion_dimensions():
    """万相台关键词/人群/地域/单元维度只读聚合。

    这些维度分别来自 promotion_keyword_daily / promotion_crowd_daily /
    promotion_area_daily，单元复用 promotion_daily_facts.grain='unit'。
    不与 promotion_daily_facts 的主盘相加。
    """
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    dimension = request.args.get('dimension', 'keyword')
    filters = {
        key: request.args.get(key)
        for key in ('channel', 'campaign_id', 'unit_id', 'product_id')
        if request.args.get(key)
    }
    filters.update(category_filters_from_request())
    try:
        result = promotion_dimension_service.list(
            dimension, start_date, end_date, filters,
            page=request.args.get('page', 1),
            page_size=request.args.get('page_size', 50),
            sort=request.args.get('sort', 'ad_spend'),
            order=request.args.get('order', 'desc'),
            search=request.args.get('search', ''),
            min_spend=request.args.get('min_spend'),
            zero_only=request.args.get('zero_only') in ('1', 'true', 'True'),
        )
    except PromotionDimensionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)

    availability = 'available' if result['rows'] else 'no-data'
    missing_inputs = [f"promotion_{result['dimension']}_daily"] if not result['rows'] else []
    limitations = limitations_for(availability, missing_inputs=missing_inputs)
    if result['dimension'] == 'area' and filters.get('shop_label'):
        limitations.append('地域报表没有商品归属，未按品类筛选')
    return success(
        result,
        availability=availability,
        capabilities={
            'can_filter': True,
            'can_sort': True,
            'can_paginate': True,
            'sort_columns': list(promotion_dimension_service.SORT_COLUMNS),
        },
        filters={
            **filters, 'start': start_date, 'end': end_date,
            'dimension': result['dimension'],
            'page': result['page'], 'page_size': result['page_size'],
            'sort': request.args.get('sort', 'ad_spend'),
            'order': request.args.get('order', 'desc'),
            'search': request.args.get('search', ''),
            'min_spend': request.args.get('min_spend'),
            'zero_only': request.args.get('zero_only') in ('1', 'true', 'True'),
        },
        missing_inputs=missing_inputs,
        limitations=limitations,
        freshness={'start': start_date, 'end': end_date},
        evidence=[{
            'source': f"promotion_{result['dimension']}_daily",
            'row_count': result['total'],
        }],
    )


@promotion_bp.route('/api/promotion/relations')
def promotion_relations():
    """商品×计划关系：计划商品映射 + 计划级事实。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    filters = {
        key: request.args.get(key)
        for key in ('channel', 'campaign_id', 'product_id', 'search')
        if request.args.get(key)
    }
    filters.update(category_filters_from_request())
    result = promotion_service.relations(start_date, end_date, filters)
    availability = 'available' if result['rows'] else 'no-data'
    missing_inputs = ['promotion_campaign_items'] if not result['rows'] else []
    limitations = limitations_for(availability, missing_inputs=missing_inputs)
    limitations.extend([
        '关系基于 promotion_campaign_items 当前快照，历史关系只对快照窗口成立',
        '只汇总计划级事实，单元级事实不重复相加；多商品计划的计划花费会在每个商品行重复显示，合计按计划去重',
    ])
    return success(
        result,
        availability=availability,
        capabilities={'can_filter': True, 'can_search': True},
        filters={**filters, 'start': start_date, 'end': end_date},
        missing_inputs=missing_inputs,
        limitations=limitations,
        freshness={'start': start_date, 'end': end_date},
        evidence=[
            {'source': 'promotion_campaign_items', 'row_count': result['total']},
            {'source': 'promotion_daily_facts(grain=campaign)', 'row_count': result['total']},
        ],
    )


@promotion_bp.route('/api/promotion/creatives')
def promotion_creatives():
    """素材看板：创意维度汇总（CTR/CVR/加购/花费）。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    product_id = request.args.get('product_id')
    channel = request.args.get('channel')
    sort = request.args.get('sort', 'clicks')
    category_filters = category_filters_from_request()
    result = promotion_service.creatives(start_date, end_date, product_id, channel, sort, category_filters)
    availability = result['availability']
    missing_inputs = ['promotion_creatives'] if not result['rows'] else []
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date,
                 'product_id': product_id, 'channel': channel, 'sort': sort,
                 **{k: v for k, v in category_filters.items() if v}},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs) + result.get('limitations', []),
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_creative_daily', 'row_count': len(result['rows'])}],
    )


@promotion_bp.route('/api/promotion/plan-types')
def promotion_plan_types():
    """投放方式效果对比：计划名解析投放方式后聚合。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    filters = {
        **{key: request.args.get(key) for key in ('channel', 'campaign_id', 'unit_id', 'product_id')},
    }
    filters.update(category_filters_from_request())
    result = promotion_service.plan_types(start_date, end_date, filters)
    availability = result['availability']
    missing_inputs = ['promotion_daily'] if not result['rows'] else []
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs),
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_daily_facts', 'row_count': len(result['rows'])}],
    )


@promotion_bp.route('/api/promotion/new-products')
def promotion_new_products():
    """新品数据看板：60 天内上架商品的推广投放效率与销售贡献。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    filters = {
        **{key: request.args.get(key) for key in ('channel', 'campaign_id', 'unit_id', 'product_id')},
    }
    filters.update(category_filters_from_request())
    try:
        result = promotion_service.new_products(start_date, end_date, filters)
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    availability = result['availability']
    missing_inputs = ['promotion_daily'] if availability == 'no-data' else []
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date,
                 **{k: v for k, v in filters.items() if v}},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs) + result.get('limitations', []),
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_daily_facts', 'row_count': len(result['rows'])}],
    )


@promotion_bp.route('/api/promotion/matrix')
def promotion_matrix():
    """新老品 × 渠道投放矩阵：按 60 天口径切新老品，判单品可放大/需优化。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    if not start_date or not end_date:
        return failure('VALIDATION_ERROR', '必须提供 start 和 end', status=422)
    filters = {**category_filters_from_request()}
    try:
        result = promotion_matrix_service.matrix(start_date, end_date, filters)
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    availability = result['availability']
    missing_inputs = []
    if availability == 'no-data':
        missing_inputs = ['promotion_creatives', 'promotion_daily']
    evidence_level = evidence_level_for(availability, missing_inputs=missing_inputs)
    if availability == 'available' and (result['coverage'].get('spend_coverage') or 0) < 0.95:
        # 商品级明细覆盖不到账单口径的 95% 时，结论只代表这部分花费。
        evidence_level = 'partial'
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date,
                 **{k: v for k, v in filters.items() if v}},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs) + result.get('limitations', []),
        evidence_level=evidence_level,
        freshness={'start': start_date, 'end': end_date},
        evidence=[
            {'source': 'promotion_creative_daily', 'row_count': len(result['products'])},
            {'source': 'promotion_campaign_items', 'row_count': len(result['products'])},
        ],
    )


@promotion_bp.route('/api/promotion/campaign-detail')
def promotion_campaign_detail():
    """计划看板行展开：计划汇总 + 投放商品列表。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    campaign_id = request.args.get('campaign_id')
    if not start_date or not end_date or not campaign_id:
        return failure('VALIDATION_ERROR', '必须提供 start、end 和 campaign_id', status=422)
    try:
        result = promotion_service.campaign_detail(start_date, end_date, campaign_id)
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    availability = 'available' if (result['products'] or result['summary'].get('ad_spend')) else 'no-data'
    missing_inputs = ['promotion_daily'] if availability == 'no-data' else []
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date, 'campaign_id': campaign_id},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs),
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_campaign_items', 'row_count': len(result['products'])}],
    )


@promotion_bp.route('/api/creative-board')
def creative_board():
    """素材点击率看板:全历史累计,按单品分组,按品类筛选(无时间维度)。"""
    category = request.args.get('category')
    product_id = request.args.get('product_id')
    category_filters = category_filters_from_request()
    selected_label = None if product_id else (category or category_filters.get('shop_label'))
    try:
        result = promotion_service.creative_board(
            selected_label,
            product_id=product_id,
            include_system=bool(product_id),
        )
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    availability = 'available' if result['products'] else 'no-data'
    missing_inputs = ['products'] if availability == 'no-data' else []
    return success(
        result,
        availability=availability,
        filters={**category_filters, 'category': category or '', 'category_mode': request.args.get('category_mode', ''), 'product_id': product_id or ''},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs) + [
            '素材指标为全部历史累计,不含时间维度;系统自动创意(智能创意/黑盒等)不在展示范围',
            '商品目录中的单品全部展示,暂无人工素材的单品可进入明细后查看',
        ],
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_creative_daily', 'row_count': result['totals']['creative_count']}],
    )


@promotion_bp.route('/api/promotion/product-detail')
def promotion_product_detail():
    """商品推广详情抽屉：该商品的计划列表 + 渠道花费结构。"""
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    product_id = request.args.get('product_id')
    if not start_date or not end_date or not product_id:
        return failure('VALIDATION_ERROR', '必须提供 start、end 和 product_id', status=422)
    try:
        result = promotion_service.product_detail(start_date, end_date, product_id)
    except PromotionValidationError as error:
        return failure('VALIDATION_ERROR', str(error), status=422)
    availability = 'available' if (result['campaigns'] or result['channel_mix']) else 'no-data'
    missing_inputs = ['promotion_daily'] if availability == 'no-data' else []
    return success(
        result,
        availability=availability,
        filters={'start': start_date, 'end': end_date, 'product_id': product_id},
        missing_inputs=missing_inputs,
        limitations=limitations_for(availability, missing_inputs=missing_inputs) + result.get('limitations', []),
        evidence_level=evidence_level_for(availability, missing_inputs=missing_inputs),
        evidence=[{'source': 'promotion_campaign_items', 'row_count': len(result['campaigns'])}],
    )
