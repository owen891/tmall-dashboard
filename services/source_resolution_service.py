"""Field-level source precedence and lineage for product-day facts."""

import json
import math
from contextlib import contextmanager

from db import get_db
from services.snapshot_source_types import AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES


SOURCE_SYSTEMS = {
    'business_advisor': '生意参谋',
    'promotion_tool': '推广工具',
    'dmp_product_day': 'DMP 全店单品日度',
    'other_report': '其他报表',
}

DAILY_FIELD_COLUMNS = {
    'payment_amount': 'payment_amount',
    'successful_refund_amount': 'refund_amount',
    'net_sales': 'net_sales',
    'payment_items': 'payment_qty',
    'product_visitors': 'ipv',
    'page_views': 'pv',
    'search_visitors': 'search_ipv',
    'recommend_visitors': 'recommend_ipv',
    'paid_visitors': 'paid_ipv',
    'organic_visitors': 'organic_ipv',
    'payment_conversion': 'payment_conversion',
    'bounce_rate': 'bounce_rate',
    'avg_stay_duration': 'avg_stay_duration',
    'favorite_cart_rate': 'favorite_cart_rate',
    # Derived by the BI collectors (cart_users / product_visitors and
    # favorite_users / product_visitors). They used to be dropped silently
    # because they were missing from this whitelist, leaving both columns
    # permanently zero in daily_data.
    'cart_rate': 'cart_rate',
    'fav_rate': 'fav_rate',
    'repurchase_rate': 'repurchase_rate',
    'ad_spend': 'ad_spend',
    'ad_roi': 'ad_roi',
    # Kept in observations for deterministic promotion ROI derivation; it is
    # not a physical daily_data column.
    'attributed_payment_amount': None,
    'payment_buyers': 'buyers',
    'payment_unit_price': 'avg_order_value',
    'uv_value': 'uv_value',
    'cart_items': 'cart_qty',
    'favorite_users': 'fav_users',
    'cart_users': 'cart_users',
    'search_conversion': 'search_conversion',
    'search_click_rate': 'search_click_rate',
    'order_buyers': 'order_buyers',
    'order_items': 'order_items',
    'order_amount': 'order_amount',
    'order_conversion': 'order_conversion',
    'new_payment_buyers': 'new_payment_buyers',
    'returning_payment_buyers': 'returning_payment_buyers',
    'returning_payment_amount': 'returning_payment_amount',
    'juhuasuan_payment_amount': 'juhuasuan_payment_amount',
    'competitiveness_score': 'competitiveness_score',
    'year_to_date_payment_amount': 'year_to_date_payment_amount',
    'month_to_date_payment_amount': 'month_to_date_payment_amount',
    'month_to_date_payment_items': 'month_to_date_payment_items',
    'search_payment_buyers': 'search_payment_buyers',
    'structured_detail_conversion': 'structured_detail_conversion',
    'structured_detail_payment_ratio': 'structured_detail_payment_ratio',
    'presale_amount': 'presale_amount',
    'presale_qty': 'presale_qty',
    'cross_sell_qty': 'cross_sell_qty',
    'cross_sell_rate': 'cross_sell_rate',
    'cross_sell_categories': 'cross_sell_categories',
    'category_width': 'category_width',
    'repurchase_users': 'repurchase_users',
    # 成本与利润字段（来源：BI 运营视窗「商品总览」）。
    # 口径统一为「支付预估」：利润(支付预估)
    #   = 净销售额(支付) − 销售费用(支付预估) − 自定义费用
    #     − 净货品成本(支付) − 发货费用(支付) − 其他费用(支付)
    # 该式已在 2025-09-01 / 2025-09-15 / 2026-08-15 / 2026-09-10 四个日期上
    # 做逐商品回归，聚合误差 < 0.1 元；商品成本取「净货品成本(支付)」。
    'product_cost': 'product_cost',
    'sales_cost': 'sales_cost',
    'custom_cost': 'custom_cost',
    'logistics_cost': 'logistics_cost',
    'other_cost': 'other_cost',
    'platform_fee': 'platform_fee',
    'after_sales_loss': 'after_sales_loss',
    'gross_profit': 'gross_profit',
    'operating_profit': 'operating_profit',
    'profit_rate': 'profit_rate',
    'profit_target': 'profit_target',
    # 推广平台明细（BI「商品总览」）。
    # 万相台 = 万相台无界版消耗；万相台成交金额用于推导无界 ROI；
    # 货品全站推花费 / 全站推广成交金额为「全站推广」口径；
    # 首单礼金为礼金类费用；品牌新享营销托管软件服务费为「商品营销托管」口径。
    'wujie_spend': 'wujie_spend',
    'wujie_payment': 'wujie_payment',
    'product_sitewide_spend': 'product_sitewide_spend',
    'product_sitewide_payment': 'product_sitewide_payment',
    'gift_cost': 'gift_cost',
    'brand_marketing_spend': 'brand_marketing_spend',
}

PRIMARY_SOURCES = {
    'product_id': 'business_advisor',
    'title': 'business_advisor',
    'payment_amount': 'business_advisor',
    'payment_items': 'business_advisor',
    'product_visitors': 'business_advisor',
    'page_views': 'business_advisor',
    'payment_buyers': 'business_advisor',
    'payment_conversion': 'business_advisor',
    'paid_visitors': 'promotion_tool',
    'ad_spend': 'promotion_tool',
    'ad_roi': 'promotion_tool',
    'promotion_payment_amount': 'promotion_tool',
    'attributed_payment_amount': 'promotion_tool',
}

DMP_UNIQUE_FIELDS = {
    'search_visitors', 'recommend_visitors', 'organic_visitors', 'search_click_rate',
    'presale_amount', 'presale_qty', 'repurchase_rate', 'repurchase_users',
    'cross_sell_qty', 'cross_sell_rate', 'cross_sell_categories', 'category_width',
}

SOURCE_PRIORITY = {
    'business_advisor': 30,
    'promotion_tool': 30,
    'dmp_product_day': 20,
    'other_report': 10,
}

# A dated 商品总览 workbook is a complete, user-provided daily snapshot. When
# it contains a field, that value must take precedence over older
# product/day, promotion, and DMP imports for the same product/date.
# Fields absent from the snapshot still fall through to the normal source
# precedence rules, so historical imports can supplement those fields.
# The literal source_type is deployment-specific (see snapshot_source_types).

def source_system_for(source_type, source_filename=''):
    text = f'{source_type} {source_filename}'.lower()
    if source_type == 'dmp_product_day' or 'dmp' in text or '全店单品' in source_filename:
        return 'dmp_product_day'
    if source_type.startswith('promotion_') or any(token in text for token in ('推广', 'paid', 'promotion')):
        return 'promotion_tool'
    if source_type in {'product_day', 'product_week', 'product_month', 'store_day'}:
        return 'business_advisor'
    return 'other_report'


def _present(value):
    if value is None:
        return False
    if isinstance(value, float) and math.isnan(value):
        return False
    return str(value).strip() not in {'', '-', '--', 'nan', 'None'}


def _json_value(value):
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


def _threshold(field_key, values):
    numbers = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not numbers:
        return None
    if field_key in {'payment_amount', 'ad_spend', 'presale_amount'}:
        return max(1.0, max(abs(v) for v in numbers) * 0.001)
    if field_key.endswith('_rate') or field_key in {'payment_conversion', 'search_click_rate'}:
        return 0.005
    if field_key == 'ad_roi':
        return max(0.1, max(abs(v) for v in numbers) * 0.05)
    return max(1.0, max(abs(v) for v in numbers) * 0.01)


BI_API_BATCH_PREFIX = 'bi_api_'
BI_SNAPSHOT_FINANCIAL_KEYS = (
    'net_sales',
    'ad_spend',
    'product_cost',
    'sales_cost',
    'custom_cost',
    'logistics_cost',
    'other_cost',
    'operating_profit',
)


def _candidate_source(row):
    return row['source_system'], row['source_type'], row['source_batch_id'], row['payload']


def _is_complete_bi_snapshot_payload(payload):
    """Whether a BI API row carries the full financial bucket contract.

    The API did not always return cost/profit buckets.  Treating every
    ``bi_api_*`` batch as partial is equally wrong: current payloads contain
    all buckets and must not be displaced by an older Excel export.
    """
    return all(_present(payload.get(key)) for key in BI_SNAPSHOT_FINANCIAL_KEYS)


def _row_value(row, key, default=None):
    if row is None:
        return default
    if hasattr(row, 'keys'):
        return row[key] if key in row.keys() else default
    columns = getattr(row, '_fields', ())
    if key in columns:
        return row[columns.index(key)]
    return default


def _load_candidates(connection, product_id, stat_date, field_key, legacy=None, shop_id='default'):
    rows = connection.execute(
        '''SELECT source_system, source_type, source_batch_id, payload_json
           FROM daily_data_observations INDEXED BY idx_daily_observations_latest
           WHERE shop_id = ? AND product_id = ? AND date = ?
           ORDER BY observed_at DESC, id DESC''',
        (shop_id, product_id, stat_date),
    ).fetchall()
    candidates = []
    for row in rows:
        payload_json = row['payload_json'] if hasattr(row, 'keys') else row[3]
        source_system = row['source_system'] if hasattr(row, 'keys') else row[0]
        source_type = row['source_type'] if hasattr(row, 'keys') else row[1]
        source_batch_id = row['source_batch_id'] if hasattr(row, 'keys') else row[2]
        payload = json.loads(payload_json or '{}')
        if field_key in payload and _present(payload[field_key]):
            candidates.append((
                source_system,
                source_type,
                source_batch_id,
                payload[field_key],
                _is_complete_bi_snapshot_payload(payload),
            ))
    if legacy and _present(legacy.get('value')):
        legacy_tuple = (legacy['source_system'], 'legacy', None, legacy['value'], None)
        if not any(item[0] == legacy_tuple[0] and item[3] == legacy_tuple[3] for item in candidates):
            candidates.append(legacy_tuple)
    return candidates


def _is_partial_bi_snapshot(item):
    """True only when a BI API row lacks the full financial contract."""
    if item[1] not in AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES:
        return False
    batch_id = item[2]
    if not (isinstance(batch_id, str) and batch_id.startswith(BI_API_BATCH_PREFIX)):
        return False
    # Four-field tuples are retained as a compatibility shape for callers that
    # construct candidates manually; unknown API completeness stays partial.
    return len(item) < 5 or item[4] is not True


def _authoritative_snapshot_rank(item):
    """Rank authoritative snapshots for overlapping fields.

    A complete BI API payload is the current BI source of truth and outranks an
    older Excel export even when Excel was observed later.  A workbook remains
    the best available fallback when API is absent or incomplete, and Excel-only
    fields continue to fall through to the workbook.  Incomplete API payloads
    must never displace a complete workbook for fields they overlap.
    """
    if item[1] not in AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES:
        return 0
    batch_id = item[2]
    is_bi_api = isinstance(batch_id, str) and batch_id.startswith(BI_API_BATCH_PREFIX)
    if is_bi_api:
        return 2 if len(item) >= 5 and item[4] is True else 0
    return 1


def _choose(field_key, candidates):
    if not candidates:
        return None
    # The dated BI 商品总览 import is explicitly selected by the user as the
    # replacement source.  Use it for every field it actually supplies;
    # unprovided fields continue through the ordinary primary/fallback rules.
    authoritative = [
        item for item in candidates
        if item[1] in AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES
    ]
    primary = PRIMARY_SOURCES.get(field_key)
    preferred = [item for item in candidates if item[0] == primary] if primary else []
    pool = authoritative or preferred or candidates
    # Within an equal source priority, use an explicit snapshot hierarchy:
    # complete BI API > workbook fallback > incomplete API.  Source priority
    # still dominates outside the authoritative snapshot pool.
    pool = sorted(
        pool,
        key=lambda item: (SOURCE_PRIORITY.get(item[0], 0), _authoritative_snapshot_rank(item)),
        reverse=True,
    )
    selected = pool[0]
    distinct = []
    for item in candidates:
        if item[3] not in distinct:
            distinct.append(item[3])
    threshold = _threshold(field_key, distinct)
    conflict = 'none'
    if len(distinct) > 1:
        try:
            delta = max(float(v) for v in distinct) - min(float(v) for v in distinct)
            conflict = 'warning' if threshold is not None and delta > threshold else 'minor'
        except (TypeError, ValueError):
            conflict = 'warning'
    source = selected[0]
    role = (
        'effective_unique'
        if source == 'dmp_product_day' and (field_key in DMP_UNIQUE_FIELDS or not primary)
        else ('fallback_filled' if source == 'dmp_product_day' else 'primary')
    )
    fallback_used = bool(source == 'dmp_product_day' and primary)
    return {
        'source_system': source,
        'source_type': selected[1],
        'source_batch_id': selected[2],
        'value': selected[3],
        'source_role': role,
        'fallback_used': fallback_used,
        'conflict_status': conflict,
        'resolution_status': role if role != 'primary' else 'primary_kept',
        'distinct': distinct,
        'threshold': threshold,
    }


def _derive_formula_fields(row):
    """Prefer deterministic ratios when their numerator and denominator exist."""
    derived = dict(row)
    buyers = derived.get('payment_buyers')
    visitors = derived.get('product_visitors')
    payment = derived.get('payment_amount')
    spend = derived.get('ad_spend')
    attributed = derived.get('attributed_payment_amount')
    if _present(buyers) and _present(visitors) and float(visitors) != 0:
        derived['payment_conversion'] = float(buyers) / float(visitors)
    if _present(payment) and _present(buyers) and float(buyers) != 0:
        derived['payment_unit_price'] = float(payment) / float(buyers)
    if _present(attributed) and _present(spend) and float(spend) != 0:
        derived['ad_roi'] = float(attributed) / float(spend)
    # 退款兜底：BI overViewPageList 对近 ~13 天的日期不返回退款字段（字段窗口），
    # 采集到的观测会长期缺退款。净销售额=支付−退款 恒等式逐行实测 99.4% 成立，
    # 用它补推导值占位；窗口过后真实退款随重采覆盖此值。净销>支付的异常行不推导。
    refund = derived.get('successful_refund_amount')
    net = derived.get('net_sales')
    if not _present(refund) and _present(payment) and _present(net):
        derived_refund = float(payment) - float(net)
        if derived_refund >= 0:
            derived['successful_refund_amount'] = derived_refund
    return derived


def _materialize_daily_fact(connection, product_id, stat_date, source_system=None,
                            source_filename='', source_type=None, shop_id='default', preserve_legacy=True):
    existing = connection.execute(
        'SELECT * FROM daily_data WHERE shop_id = ? AND product_id = ? AND date = ?',
        (shop_id, product_id, stat_date),
    ).fetchone()
    legacy_values = {}
    if preserve_legacy and existing is not None:
        rows = connection.execute(
            '''SELECT field_key, effective_source_system, effective_value_json
               FROM fact_field_lineage WHERE shop_id = ? AND product_id = ? AND date = ?''',
            (shop_id, product_id, stat_date),
        ).fetchall()
        legacy_values = {
            row['field_key']: {'source_system': row['effective_source_system'],
                               'value': json.loads(row['effective_value_json'])}
            for row in rows if row['effective_value_json'] is not None
        }
    connection.execute(
        'DELETE FROM fact_field_lineage WHERE shop_id = ? AND product_id = ? AND date = ?',
        (shop_id, product_id, stat_date),
    )
    connection.execute(
        'DELETE FROM reconciliation_results WHERE shop_id = ? AND product_id = ? AND date = ?',
        (shop_id, product_id, stat_date),
    )
    effective = {}
    fallback_fields = []
    reference_fields = []
    conflict_fields = []
    primary_fields = []
    unique_fields = []
    for field_key, daily_column in DAILY_FIELD_COLUMNS.items():
        candidates = _load_candidates(
            connection, product_id, stat_date, field_key,
            legacy_values.get(field_key), shop_id=shop_id,
        )
        chosen = _choose(field_key, candidates)
        if not chosen:
            continue
        if daily_column:
            effective[daily_column] = chosen['value']
        else:
            effective[field_key] = chosen['value']
        if field_key == 'search_visitors':
            effective['search_visitors'] = chosen['value']
        if chosen['fallback_used']:
            fallback_fields.append(field_key)
        if chosen['source_role'] == 'effective_unique':
            unique_fields.append(field_key)
        elif chosen['source_role'] == 'primary':
            primary_fields.append(field_key)
        if source_system == 'dmp_product_day' and chosen['source_system'] != source_system:
            reference_fields.append(field_key)
        if chosen['conflict_status'] in {'warning', 'minor'}:
            conflict_fields.append(field_key)
        observed = [
            {'source_system': item[0], 'source_type': item[1],
             'source_batch_id': item[2], 'value': item[3]}
            for item in candidates
        ]
        connection.execute(
            '''INSERT INTO fact_field_lineage
               (shop_id, product_id, date, field_key, effective_source_system, effective_source_type, source_batch_id,
                source_role, fallback_used, conflict_status, observed_sources_json, effective_value_json, reason)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(shop_id, product_id, date, field_key) DO UPDATE SET
                effective_source_system=excluded.effective_source_system,
                effective_source_type=excluded.effective_source_type, source_batch_id=excluded.source_batch_id,
                source_role=excluded.source_role, fallback_used=excluded.fallback_used,
                conflict_status=excluded.conflict_status, observed_sources_json=excluded.observed_sources_json,
                effective_value_json=excluded.effective_value_json, reason=excluded.reason,
                updated_at=CURRENT_TIMESTAMP''',
            (shop_id, product_id, stat_date, field_key, chosen['source_system'], chosen['source_type'], chosen['source_batch_id'],
             chosen['source_role'], int(chosen['fallback_used']),
             ('conflict' if chosen['conflict_status'] == 'warning' else chosen['conflict_status']),
             json.dumps(observed, ensure_ascii=False), json.dumps(chosen['value'], ensure_ascii=False),
             'DMP fallback' if chosen['fallback_used'] else ('DMP unique field' if chosen['source_role'] == 'effective_unique' else 'source precedence')),
        )
        if chosen['conflict_status'] in {'warning', 'minor'}:
            connection.execute(
                '''INSERT INTO reconciliation_results
                   (shop_id, product_id, date, field_key, status, primary_source, effective_source_system, values_json, threshold, details_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(shop_id, product_id, date, field_key) DO UPDATE SET
                    status=excluded.status, primary_source=excluded.primary_source,
                    effective_source_system=excluded.effective_source_system, values_json=excluded.values_json,
                    threshold=excluded.threshold, details_json=excluded.details_json, created_at=CURRENT_TIMESTAMP''',
                (shop_id, product_id, stat_date, field_key,
                 ('conflict' if chosen['conflict_status'] == 'warning' else chosen['conflict_status']),
                 PRIMARY_SOURCES.get(field_key), chosen['source_system'],
                 json.dumps(chosen['distinct'], ensure_ascii=False), chosen['threshold'],
                 json.dumps({'reason': 'multiple non-null source values'}, ensure_ascii=False)),
            )
    # Formula metrics are derived from the effective numerator/denominator,
    # never selected as an independent source value when inputs are complete.
    derived_fields = {}
    if effective.get('buyers') is not None and effective.get('ipv') not in (None, 0):
        derived_fields['payment_conversion'] = round(float(effective['buyers']) / float(effective['ipv']), 6)
    if effective.get('payment_amount') is not None and effective.get('buyers') not in (None, 0):
        derived_fields['payment_unit_price'] = round(float(effective['payment_amount']) / float(effective['buyers']), 2)
    if effective.get('attributed_payment_amount') is not None and effective.get('ad_spend') not in (None, 0):
        derived_fields['ad_roi'] = round(float(effective['attributed_payment_amount']) / float(effective['ad_spend']), 6)
    for field_key, value in derived_fields.items():
        daily_column = DAILY_FIELD_COLUMNS[field_key]
        effective[daily_column] = value
        connection.execute(
            '''UPDATE fact_field_lineage
               SET effective_value_json = ?, reason = 'derived from effective numerator and denominator',
                   updated_at = CURRENT_TIMESTAMP
               WHERE shop_id = ? AND product_id = ? AND date = ? AND field_key = ?''',
            (json.dumps(value, ensure_ascii=False), shop_id, product_id, stat_date, field_key),
        )
    # A dated BI overview is a complete snapshot. Fields that the BI payload
    # does not provide must stay NULL, otherwise SQLite column defaults make
    # them look like real zeroes in the dashboard (notably order_amount and
    # paid/organic/recommendation traffic).
    if source_system == 'business_advisor' and (
        str(source_filename).startswith('bi_api_')
        or source_type in AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES
    ):
        for daily_column in DAILY_FIELD_COLUMNS.values():
            if daily_column and daily_column not in effective:
                effective[daily_column] = None
    if not effective:
        if existing is not None:
            connection.execute(
                'DELETE FROM daily_data WHERE shop_id = ? AND product_id = ? AND date = ?',
                (shop_id, product_id, stat_date),
            )
        return {
            'inserted': existing is None, 'effective_fields': [], 'fallback_fields': [],
            'reference_fields': [], 'conflict_fields': [], 'conflicts': 0,
            'primary_fields': [], 'unique_fields': [],
        }
    # Observation-only numerators are retained in lineage/payload, not copied
    # into the physical daily fact table.
    effective.pop('attributed_payment_amount', None)
    columns = {'shop_id': shop_id, 'product_id': product_id, 'date': stat_date, **effective}
    if existing is None or not _row_value(existing, 'data_source'):
        columns['data_source'] = source_filename or source_system or 'source_resolution'
    names = list(columns)
    updates = ', '.join(
        f'{name}=excluded.{name}' for name in names if name not in {'shop_id', 'product_id', 'date'}
    )
    connection.execute(
        f'''INSERT INTO daily_data ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})
            ON CONFLICT(shop_id, product_id, date) DO UPDATE SET {updates or 'product_id=excluded.product_id'}, imported_at=CURRENT_TIMESTAMP''',
        [columns[name] for name in names],
    )
    return {
        'inserted': existing is None, 'effective_fields': list(effective),
        'fallback_fields': fallback_fields, 'reference_fields': reference_fields,
        'conflict_fields': conflict_fields, 'conflicts': len(conflict_fields),
        'primary_fields': primary_fields, 'unique_fields': unique_fields,
    }


def record_daily_observation(connection, row, source_type, source_filename='', source_batch_id=None,
                             source_system=None, shop_id='default'):
    """Persist one source observation and materialize the effective daily row."""
    source_system = source_system or source_system_for(source_type, source_filename)
    row = _derive_formula_fields(row)
    product_id, stat_date = str(row['product_id']), row['date']
    payload = {key: _json_value(value) for key, value in row.items()
               if key not in {'product_id', 'date'} and _present(value)}
    fields = {key: value for key, value in payload.items() if key in DAILY_FIELD_COLUMNS}
    if not fields:
        return {'inserted': False, 'effective_fields': [], 'fallback_fields': [],
                'reference_fields': [], 'conflict_fields': [], 'conflicts': 0,
                'primary_fields': [], 'unique_fields': []}
    presence = {key: True for key in fields}
    previous = connection.execute(
        '''SELECT payload_json FROM daily_data_observations
           WHERE shop_id = ? AND product_id = ? AND date = ? AND source_system = ?
             AND source_type = ? AND source_batch_id IS ?''',
        (shop_id, product_id, stat_date, source_system, source_type, source_batch_id),
    ).fetchone()
    if previous and previous['payload_json'] and source_type not in AUTHORITATIVE_SNAPSHOT_SOURCE_TYPES:
        old_fields = json.loads(previous['payload_json'])
        old_fields.update(fields)
        fields = old_fields
        presence = {key: True for key in fields}
    connection.execute(
        '''INSERT INTO daily_data_observations
           (shop_id, product_id, date, source_system, source_type, source_batch_id, source_filename, payload_json, field_presence_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(shop_id, product_id, date, source_system, source_type, source_batch_id)
           DO UPDATE SET payload_json=excluded.payload_json, field_presence_json=excluded.field_presence_json,
                         source_filename=excluded.source_filename, observed_at=CURRENT_TIMESTAMP''',
        (shop_id, product_id, stat_date, source_system, source_type, source_batch_id, source_filename,
         json.dumps(fields, ensure_ascii=False), json.dumps(presence, ensure_ascii=False)),
    )
    return _materialize_daily_fact(
        connection, product_id, stat_date, source_system=source_system,
        source_filename=source_filename, source_type=source_type, shop_id=shop_id,
    )


def lineage_for_product_day(connection, product_id, stat_date, shop_id='default'):
    rows = connection.execute(
        '''SELECT field_key, effective_source_system, effective_source_type, source_batch_id,
                  source_role, fallback_used, conflict_status, observed_sources_json,
                  effective_value_json, reason,
                  (SELECT source_filename FROM daily_data_observations observation
                   WHERE observation.shop_id = fact_field_lineage.shop_id
                     AND observation.product_id = fact_field_lineage.product_id
                     AND observation.date = fact_field_lineage.date
                     AND observation.source_system = fact_field_lineage.effective_source_system
                     AND observation.source_batch_id = fact_field_lineage.source_batch_id
                   ORDER BY observation.id DESC LIMIT 1) AS source_filename
           FROM fact_field_lineage WHERE shop_id = ? AND product_id = ? AND date = ? ORDER BY field_key''',
        (shop_id, product_id, stat_date),
    ).fetchall()
    result = {}
    for row in rows:
        item = dict(row)
        item['observed_sources'] = json.loads(item.pop('observed_sources_json') or '[]')
        item['effective_value'] = json.loads(item.pop('effective_value_json')) if item.get('effective_value_json') is not None else None
        observed_systems = {source.get('source_system') for source in item['observed_sources'] if isinstance(source, dict)}
        if item['conflict_status'] == 'conflict':
            item['resolution_status'] = 'conflict'
        elif item['fallback_used']:
            item['resolution_status'] = 'fallback_filled'
        elif item['effective_source_system'] == 'dmp_product_day' and item['source_role'] == 'effective_unique':
            item['resolution_status'] = 'effective_unique'
        elif 'dmp_product_day' in observed_systems and item['effective_source_system'] != 'dmp_product_day' and PRIMARY_SOURCES.get(row['field_key']):
            item['resolution_status'] = 'reference_only'
        else:
            item['resolution_status'] = 'primary_kept'
        result[item.pop('field_key')] = item
    return result


class SourceResolutionService:
    """Reusable field-level source observation and resolution boundary.

    The import layer can record one field at a time or a complete row without
    knowing the storage schema. Resolution is idempotent for a source batch.
    """

    def __init__(self, db_path=None, shop_id='default'):
        self.db_path = db_path
        self.shop_id = shop_id

    @contextmanager
    def connection(self):
        with get_db(self.db_path) as connection:
            yield connection

    def record_observation(
        self, product_id, stat_date, standard_key, value, source_system,
        source_batch_id=None, source_type=None, source_filename='',
    ):
        row = {'product_id': product_id, 'date': stat_date, standard_key: value}
        with self.connection() as connection:
            result = record_daily_observation(
                connection, row, source_type or source_system,
                source_filename=source_filename,
                source_batch_id=source_batch_id,
                source_system=source_system,
                shop_id=self.shop_id,
            )
            connection.commit()
        resolved = self.resolve_field(product_id, stat_date, standard_key)
        return {**resolved, 'record': result}

    def record_observations(self, observations):
        groups = {}
        for item in observations:
            data = dict(item)
            group_key = (
                data['product_id'], data['date'], data['source_system'],
                data.get('source_batch_id'), data.get('source_type') or data['source_system'],
                data.get('source_filename', ''),
            )
            group = groups.setdefault(group_key, {
                'product_id': data['product_id'], 'date': data['date'],
                'source_system': data['source_system'],
                'source_batch_id': data.get('source_batch_id'),
                'source_type': data.get('source_type') or data['source_system'],
                'source_filename': data.get('source_filename', ''),
            })
            group[data['standard_key']] = data['value']
        results = []
        with self.connection() as connection:
            for group in groups.values():
                results.append(record_daily_observation(
                    connection, group, group.pop('source_type'),
                    source_filename=group.pop('source_filename'),
                    source_batch_id=group.pop('source_batch_id'),
                    source_system=group.pop('source_system'), shop_id=self.shop_id,
                ))
            connection.commit()
        return results

    def record(self, *args, **kwargs):
        return self.record_observation(*args, **kwargs)

    def resolve_field(self, product_id, stat_date, standard_key):
        with self.connection() as connection:
            candidates = _load_candidates(connection, product_id, stat_date, standard_key, shop_id=self.shop_id)
            chosen = _choose(standard_key, candidates)
            if not chosen:
                return {
                    'product_id': product_id, 'date': stat_date,
                    'standard_key': standard_key, 'value': None,
                    'effective_source': None, 'source_role': None,
                    'fallback_used': False, 'conflict_status': 'none',
                    'status': 'missing', 'resolution_status': 'missing',
                    'observations': [],
                }
            conflict = 'conflict' if chosen['conflict_status'] == 'warning' else chosen['conflict_status']
            status = conflict if conflict == 'conflict' else chosen['resolution_status']
            return {
                'product_id': product_id, 'date': stat_date,
                'standard_key': standard_key, 'value': chosen['value'],
                'effective_source': chosen['source_system'],
                'source_system': chosen['source_system'],
                'source_type': chosen['source_type'],
                'source_batch_id': chosen['source_batch_id'],
                'source_role': chosen['source_role'],
                'fallback_used': chosen['fallback_used'],
                'conflict_status': conflict,
                'status': status,
                'resolution_status': chosen['resolution_status'],
                'observations': [
                    {'source_system': item[0], 'value': item[3]}
                    for item in candidates
                ],
                'threshold': chosen['threshold'],
            }

    def resolve(self, product_id, stat_date, standard_key):
        return self.resolve_field(product_id, stat_date, standard_key)

    def resolve_product_day(self, product_id, stat_date, fields=None):
        keys = fields or tuple(DAILY_FIELD_COLUMNS)
        return {key: self.resolve_field(product_id, stat_date, key) for key in keys}

    def lineage(self, product_id, stat_date):
        with self.connection() as connection:
            return lineage_for_product_day(connection, product_id, stat_date, shop_id=self.shop_id)

    def list_observations(self, product_id=None, stat_date=None):
        with self.connection() as connection:
            clauses = ["shop_id = ?"]
            params = [self.shop_id]
            if product_id:
                clauses.append("product_id = ?"); params.append(product_id)
            if stat_date:
                clauses.append("date = ?"); params.append(stat_date)
            rows = connection.execute(
                f"SELECT * FROM daily_data_observations INDEXED BY idx_daily_observations_latest WHERE {' AND '.join(clauses)} ORDER BY observed_at DESC, id DESC",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _normalize_dmp_value(value):
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        if isinstance(value, str) and value.strip() in {'', '-', '--', 'nan', 'None'}:
            return None
        return value

    def validate_dmp_rows(self, rows):
        from services.import_service import ImportService, PERCENTAGE_FIELDS

        summary_rows = invalid_rows = 0
        valid = []
        field_warnings = []
        for row_number, row in enumerate(rows, start=2):
            item = {key: self._normalize_dmp_value(value) for key, value in dict(row).items()}
            product_id = item.get('product_id')
            stat_date = item.get('date')
            if product_id in {'总计', '合计', '小计'}:
                summary_rows += 1
                continue
            if not product_id or not stat_date:
                invalid_rows += 1
                continue
            for field in PERCENTAGE_FIELDS & set(item):
                raw = item[field]
                if raw is None:
                    continue
                try:
                    normalized = ImportService._optional_number(raw, percentage=True)
                    if normalized is None or not 0 <= normalized <= 1:
                        raise ValueError(f'{field} out of range 0..1')
                    item[field] = normalized
                except (TypeError, ValueError) as error:
                    field_warnings.append({
                        'row_number': row_number,
                        'standard_field': field,
                        'raw_value': str(raw),
                        'reason': str(error) or f'{field} value is invalid',
                    })
                    item[field] = None
            valid.append(item)
        return {
            'summary_rows': summary_rows,
            'invalid_rows': invalid_rows,
            'valid_rows': len(valid),
            'valid_rows_detail': valid,
            'invalid_field_count': len(field_warnings),
            'field_warnings': field_warnings,
        }
