import logging
import threading
from collections import OrderedDict

from utils.cache import cache as _catalog_cache, read_mutation_generation

from db import get_db, get_db_path
from services.metric_definitions import metric_metadata


# build_catalog 会对 19 个数据域 × 35 张源表跑 COUNT/COUNT(DISTINCT)/MIN/MAX
# 全表扫描，在 25GB 生产库上冷启动约 8.5s、热缓存约 1.2s，而前端每个页面
# 加载都会请求能力目录（导航过滤 + 页面门控），不缓存时每次换页都重付。
# 全量构建结果按 (db_path, mutation generation) 缓存：任何写库路径都会
# bump generation（Web 端 after_request、后台脚本），旧键自动失效；TTL 只
# 是兜底。过滤（domain/availability）在缓存副本上做，所有过滤组合共享同
# 一次全量构建。
CATALOG_CACHE_TTL_SECONDS = 300

_log = logging.getLogger(__name__)

# 构建一次要跑 35 张表的 COUNT/COUNT(DISTINCT)/MIN/MAX。并发未命中时 N 个
# worker 会同时扫同一批大表，把磁盘和 GIL 一起打满（2026-11-15 生产日志：
# 4 个 worker 同时构建，单请求 13~48s）。这里做两件事：
#   1) single-flight —— 只让一个线程真正扫表，其余等它的结果；
#   2) 写库导致 generation 变化时，先交付上一版目录（毫秒级），再后台刷新。
_build_locks = {}
_build_locks_guard = threading.Lock()
_snapshots = {}
_refreshing = set()


def _build_lock_for(path):
    with _build_locks_guard:
        lock = _build_locks.get(path)
        if lock is None:
            lock = threading.Lock()
            _build_locks[path] = lock
        return lock


def _store_snapshot(path, generation, domains):
    if generation is None:
        return
    _catalog_cache.set(
        f'data-capability-catalog:{path}:g{generation}',
        domains,
        CATALOG_CACHE_TTL_SECONDS,
    )
    with _build_locks_guard:
        _snapshots[path] = (generation, domains)


def _refresh_in_background(path, generation):
    with _build_locks_guard:
        if path in _refreshing:
            return
        _refreshing.add(path)

    def run():
        try:
            domains = _build_full_catalog(path)
            _store_snapshot(path, generation, domains)
        except Exception:  # 后台刷新失败不能影响已经交付的旧目录
            _log.warning('capability catalog refresh failed', exc_info=True)
        finally:
            with _build_locks_guard:
                _refreshing.discard(path)

    threading.Thread(target=run, name='capability-catalog-refresh', daemon=True).start()


AVAILABILITIES = (
    'available', 'no-data', 'insufficient-data', 'missing-fields',
    'calculation-failed', 'source-unavailable', 'partial',
)


def _evidence_level(availability):
    if availability == 'available':
        return 'full'
    if availability in {'partial', 'missing-fields'}:
        return 'partial'
    return 'insufficient'


DOMAIN_DEFINITIONS = OrderedDict([
    ('store_daily', {
        'label': '\u5e97\u94fa\u65e5\u5e38',
        'source_tables': ('store_daily_facts',),
        'grain': ('shop_id', 'date'),
        'date_column': 'date',
        'entity_column': 'shop_id',
        'raw_fields': ('payment_amount', 'successful_refund_amount', 'product_visitors', 'payment_buyers', 'returning_payment_buyers', 'ad_spend'),
        'required_fields': ('payment_amount', 'successful_refund_amount', 'product_visitors', 'payment_buyers'),
        'metric_keys': ('net_sales', 'refund_rate', 'payment_conversion_rate', 'average_order_value', 'expense_ratio', 'returning_buyer_ratio'),
        'consumer_pages': ('overview', 'goals', 'compare'),
        'capabilities_when_available': ('trend', 'matrix', 'export'),
    }),
    ('product_master', {
        'label': '\u5546\u54c1\u4e3b\u6570\u636e',
        'source_tables': ('products',),
        'grain': ('product_id',),
        'date_column': None,
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'title', 'category', 'tier', 'style', 'scene', 'status', 'manager'),
        'required_fields': ('product_id', 'title'),
        'metric_keys': (),
        'consumer_pages': ('products', 'product-detail', 'lifecycle'),
        'capabilities_when_available': ('search', 'filter', 'export'),
    }),
    ('product_daily', {
        'label': '\u5546\u54c1\u65e5\u5e38\u4e8b\u5b9e',
        'source_tables': ('daily_data',),
        'grain': ('product_id', 'date'),
        'date_column': 'date',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'date', 'payment_amount', 'refund_amount', 'net_sales', 'ipv', 'pv', 'ad_spend', 'ad_roi', 'buyers', 'avg_order_value'),
        'required_fields': ('product_id', 'date', 'payment_amount'),
        'metric_keys': ('net_sales', 'refund_rate', 'payment_conversion_rate', 'average_order_value', 'expense_ratio', 'ad_roi'),
        'metric_evidence': {
            'net_sales': ('net_sales',),
            'refund_rate': ('refund_amount', 'payment_amount'),
            'payment_conversion_rate': ('payment_conversion',),
            'average_order_value': ('avg_order_value',),
            'ad_roi': ('ad_roi',),
        },
        'consumer_pages': ('products', 'product-detail', 'overview'),
        'capabilities_when_available': ('trend', 'ranking', 'export'),
    }),
    ('product_weekly', {
        'label': '\u5546\u54c1\u5468\u671f\u4e8b\u5b9e',
        'source_tables': ('weekly_data',),
        'grain': ('product_id', 'week_start'),
        'date_column': 'week_start',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'week_start', 'payment_amount', 'refund_amount', 'net_sales', 'ipv', 'payment_conversion', 'ad_spend', 'ad_roi'),
        'required_fields': ('product_id', 'week_start', 'payment_amount'),
        'metric_keys': ('net_sales', 'refund_rate', 'payment_conversion_rate', 'average_order_value', 'expense_ratio', 'ad_roi'),
        'metric_evidence': {
            'net_sales': ('net_sales',),
            'refund_rate': ('refund_amount', 'payment_amount'),
            'payment_conversion_rate': ('payment_conversion',),
            'average_order_value': ('avg_order_value',),
            'ad_roi': ('ad_roi',),
        },
        'consumer_pages': ('compare', 'reviews', 'product-detail'),
        'capabilities_when_available': ('trend', 'compare', 'export'),
    }),
    ('product_monthly', {
        'label': '\u5546\u54c1\u6708\u5ea6\u4e8b\u5b9e',
        'source_tables': ('monthly_data',),
        'grain': ('product_id', 'month'),
        'date_column': 'month',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'month', 'payment_amount', 'refund_amount', 'net_sales', 'visitors', 'payment_conversion', 'ad_spend', 'ad_roi', 'buyers', 'avg_order_value'),
        'required_fields': ('product_id', 'month', 'payment_amount'),
        'metric_keys': ('net_sales', 'refund_rate', 'payment_conversion_rate', 'average_order_value', 'expense_ratio', 'ad_roi'),
        'metric_evidence': {
            'net_sales': ('net_sales',),
            'refund_rate': ('refund_rate',),
            'payment_conversion_rate': ('payment_conversion',),
            'average_order_value': ('avg_order_value',),
            'ad_roi': ('ad_roi',),
        },
        'consumer_pages': ('products', 'lifecycle', 'promotion', 'product-detail'),
        'capabilities_when_available': ('trend', 'ranking', 'export'),
    }),
    ('product_sku_daily', {
        'label': '\u5546\u54c1 SKU \u65e5\u5e38\u4e8b\u5b9e',
        'source_tables': ('product_sku_daily',),
        'grain': ('product_id', 'sku_id', 'date'),
        'date_column': 'date',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'sku_id', 'sku_name', 'sku_properties', 'date', 'payment_amount', 'payment_quantity', 'buyers', 'refund_amount'),
        'required_fields': ('product_id', 'sku_id', 'date'),
        'metric_keys': (),
        'consumer_pages': ('product-detail',),
        'capabilities_when_available': ('sku_ranking', 'sku_contribution', 'export'),
        'limitations': ('\u672a\u5efa\u7acb SKU \u65e5\u4e8b\u5b9e\u8868\uff1b\u5546\u54c1\u65e5\u5ea6\u603b\u8ba1\u4e0d\u80fd\u62c6\u5206\u4e3a SKU \u6570\u636e',),
    }),
    ('product_region_daily', {
        'label': '\u5546\u54c1\u5730\u57df\u65e5\u5e38\u4e8b\u5b9e',
        'source_tables': ('product_region_daily',),
        'grain': ('product_id', 'region_code', 'date'),
        'date_column': 'date',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'region_code', 'region_name', 'date', 'visitors', 'buyers', 'payment_amount', 'payment_conversion'),
        'required_fields': ('product_id', 'region_code', 'date'),
        'metric_keys': (),
        'consumer_pages': ('product-detail',),
        'capabilities_when_available': ('region_ranking', 'region_conversion', 'export'),
        'limitations': ('\u672a\u53d1\u73b0\u53ef\u7528\u5546\u54c1\u5730\u57df\u4e8b\u5b9e\u8868\u6216\u5df2\u9a8c\u8bc1\u7684\u91c7\u96c6\u6765\u6e90\uff1b\u5546\u54c1\u65e5\u5ea6\u603b\u8ba1\u4e0d\u80fd\u62c6\u5206\u4e3a\u5730\u57df\u6570\u636e',),
    }),
    ('product_hourly', {
        'label': '\u5546\u54c1\u5c0f\u65f6\u7ecf\u8425\u4e8b\u5b9e',
        'source_tables': ('product_hourly',),
        'grain': ('product_id', 'date', 'hour'),
        'date_column': 'date',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'date', 'hour', 'visitors', 'buyers', 'payment_amount', 'payment_conversion', 'ad_spend'),
        'required_fields': ('product_id', 'date', 'hour'),
        'metric_keys': (),
        'consumer_pages': ('product-detail',),
        'capabilities_when_available': ('hourly_trend', 'peak_periods', 'export'),
        'limitations': ('\u672a\u5efa\u7acb\u5546\u54c1\u5c0f\u65f6\u4e8b\u5b9e\u8868\uff1b\u4e07\u76f8\u53f0\u5c0f\u65f6\u5206\u65f6\u80fd\u529b\u4e0d\u7b49\u4e8e\u5546\u54c1\u5c0f\u65f6\u7ecf\u8425\u6570\u636e',),
    }),
    ('promotion_daily', {
        'label': '\u63a8\u5e7f\u65e5\u5e38\u4e8b\u5b9e',
        'source_tables': ('promotion_daily_facts',),
        'grain': ('shop_id', 'date', 'channel', 'campaign_id', 'unit_id', 'product_id'),
        'date_column': 'date',
        'entity_column': 'product_id',
        'raw_fields': ('date', 'channel', 'campaign_id', 'unit_id', 'product_id', 'ad_spend', 'attributed_payment_amount', 'impressions', 'clicks', 'payment_buyers', 'direct_payment_amount', 'indirect_payment_amount'),
        'required_fields': ('date', 'channel', 'ad_spend'),
        'metric_keys': ('ad_roi', 'payment_conversion_rate'),
        'consumer_pages': ('promotion', 'overview', 'product-detail'),
        'capabilities_when_available': ('trend', 'drilldown', 'export'),
    }),
    ('reviews', {
        'label': '\u8bc4\u4ef7\u4e8b\u5b9e',
        'source_tables': ('reviews', 'review_summary'),
        'grain': ('product_id', 'review_date'),
        'date_column': 'review_date',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'review_date', 'content', 'rating', 'sentiment', 'positive_dims', 'negative_dims', 'scenes'),
        'required_fields': ('product_id', 'content'),
        'metric_keys': (),
        'consumer_pages': ('reviews', 'product-detail'),
        'capabilities_when_available': ('sentiment', 'dimension_summary', 'export'),
    }),
    ('product_health', {
        'label': '\u5546\u54c1\u5065\u5eb7\u5ea6',
        'source_tables': ('product_health',),
        'grain': ('product_id', 'period'),
        'date_column': 'period',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'period', 'health_score', 'health_level', 'sales_score', 'conversion_score', 'roi_score', 'refund_score', 'alert_dimensions'),
        'required_fields': ('product_id', 'period', 'health_score'),
        'metric_keys': (),
        'consumer_pages': ('products', 'overview'),
        'capabilities_when_available': ('health_score', 'alerts', 'export'),
    }),
    ('lifecycle', {
        'label': '\u751f\u547d\u5468\u671f',
        'source_tables': ('lifecycle_profiles', 'lifecycle_history'),
        'grain': ('product_id',),
        'date_column': 'updated_at',
        'entity_column': 'product_id',
        'raw_fields': ('product_id', 'recommended_stage', 'manual_stage', 'stage_locked', 'seasonal_attribute', 'confidence', 'rationale', 'next_key_date'),
        'required_fields': ('product_id', 'recommended_stage'),
        'metric_keys': (),
        'consumer_pages': ('lifecycle', 'product-detail'),
        'capabilities_when_available': ('assessment', 'history', 'export'),
    }),
    ('actions', {
        'label': '\u8fd0\u8425\u52a8\u4f5c',
        # product_actions is the formal workflow source. operation_actions is
        # a frozen legacy read-only surface and must not make the formal
        # action capability appear partially unavailable when it is empty.
        'source_tables': ('product_actions',),
        'grain': ('product_id', 'action_date'),
        'date_column': 'planned_at',
        'entity_column': 'product_id',
        'raw_fields': ('id', 'product_id', 'purpose_type', 'action_type', 'target_metric', 'status', 'planned_at', 'observer_window_days', 'before_metric_value', 'after_metric_value', 'review_conclusion'),
        'required_fields': ('product_id', 'status'),
        'metric_keys': (),
        'consumer_pages': ('reviews', 'product-detail', 'overview'),
        'capabilities_when_available': ('workflow', 'review', 'audit'),
    }),
    ('goals', {
        'label': '\u7ecf\u8425\u76ee\u6807',
        'source_tables': ('shop_targets', 'goal_versions', 'daily_goals', 'goal_adjustments', 'goal_locks'),
        'grain': ('period',),
        'date_column': 'period',
        'entity_column': None,
        'raw_fields': ('period', 'target_gsv', 'target_ad_spend', 'target_ad_ratio', 'target_conversion', 'target_refund_rate'),
        'required_fields': ('period',),
        'metric_keys': (),
        'consumer_pages': ('goals', 'overview'),
        'capabilities_when_available': ('progress', 'lock', 'adjustment', 'export'),
    }),
    ('imports', {
        'label': '\u5bfc\u5165\u6279\u6b21',
        'source_tables': ('import_batches', 'import_batch_changes', 'import_previews'),
        'grain': ('id',),
        'date_column': 'created_at',
        'entity_column': 'id',
        'raw_fields': ('id', 'source_type', 'source_filename', 'source_hash', 'status', 'total_rows', 'valid_rows', 'invalid_rows', 'completed_at'),
        'required_fields': ('id', 'source_type', 'status'),
        'metric_keys': (),
        'consumer_pages': ('data-center',),
        'capabilities_when_available': ('preview', 'confirm', 'revert', 'audit'),
    }),
    ('market', {
        'label': '\u5e02\u573a\u548c\u5173\u952e\u8bcd',
        'source_tables': ('market_analysis', 'market_keyword_opportunities', 'keyword_metrics'),
        'grain': ('analysis_date', 'keyword'),
        'date_column': 'analysis_date',
        'entity_column': 'keyword',
        'raw_fields': ('analysis_date', 'keyword', 'pop_30d', 'ctr_7d', 'cvr_30d', 'opportunity_score'),
        'required_fields': ('analysis_date',),
        'metric_keys': (),
        'consumer_pages': ('data-center',),
        'capabilities_when_available': ('keyword_summary', 'trend'),
        'limitations': ('\u5f53\u524d\u4e0d\u627f\u8bfa\u5b8c\u6574\u5e02\u573a\u673a\u4f1a\u5206\u6790',),
    }),
    ('dmp_competition', {
        'label': '达摩盘竞争分析',
        'source_tables': ('dmp_competitor_monitor', 'dmp_competition_indicators',
                          'dmp_competitors_detection'),
        'grain': ('end_date', 'competitor_name'),
        'date_column': 'end_date',
        'entity_column': 'competitor_name',
        'raw_fields': ('competitor_name', 'day_cost', 'day_cost_rate',
                       'intersection_click_uv', 'intersection_rate', 'buy_uv_rate'),
        'required_fields': ('competitor_name', 'day_cost', 'intersection_click_uv'),
        'metric_keys': (),
        'consumer_pages': ('rival-analysis',),
        'capabilities_when_available': ('view', 'export'),
        'limitations': ('双窗口快照口径（endDate vs peerEndDate），与生意参谋单日观察口径不可直接混算',),
    }),
    ('dmp_shop', {
        'label': '达摩盘全店洞察',
        'source_tables': ('dmp_shop_overview', 'dmp_shop_items',
                          'dmp_shop_item_indicators'),
        'grain': ('end_date', 'period', 'item_id'),
        'date_column': 'end_date',
        'entity_column': 'item_id',
        'raw_fields': ('gmv', 'paidCvr', 'itemCount', 'item_id', 'ind_key',
                       'value', 'peer_value'),
        'required_fields': ('item_id', 'value', 'peer_value'),
        'metric_keys': (),
        'consumer_pages': ('rival-analysis',),
        'capabilities_when_available': ('view', 'export'),
        'limitations': ('同行同层的 GMV/IPV/转化率仅分档串（generalized*），与本店精确值不可直连比较',),
    }),
    ('new_item', {
        'label': '竞店新品监控',
        'source_tables': ('new_item_store', 'new_item_snapshot', 'new_item_run'),
        'grain': ('store_id', 'item_id', 'captured_at'),
        'date_column': 'captured_at',
        'entity_column': 'item_id',
        'raw_fields': ('store_id', 'item_id', 'captured_at', 'rank_in_store',
                       'title', 'price', 'sales_text', 'activity'),
        'required_fields': ('store_id', 'item_id', 'captured_at'),
        'metric_keys': (),
        'consumer_pages': ('rival-new',),
        'capabilities_when_available': ('view',),
        'limitations': (
            'rank_in_store 是店内按上架时间倒序的名次，不是类目成交排名',
            '一次采集覆盖的店数不等于库内全部竞店（采集串行逐店、各店节奏不同）',
            '销量为「N人付款」累计展示值，不是日销',
        ),
    }),
])


UNSUPPORTED_CAPABILITIES = (
    {'key': 'profit', 'label': '\u5229\u6da6', 'prerequisite': '\u6210\u672c\u3001\u6bdb\u5229\u548c\u8d39\u7528\u660e\u7ec6'},
    {'key': 'inventory', 'label': '\u5e93\u5b58\u4e0e\u5468\u8f6c', 'prerequisite': '\u5e93\u5b58\u3001\u5165\u5e93\u3001\u51fa\u5e93\u548c\u91c7\u8d2d\u4e8b\u5b9e'},
    {'key': 'customer_cohort', 'label': '\u7528\u6237 cohort', 'prerequisite': '\u7528\u6237\u7ea7\u8ba2\u5355\u548c\u7559\u5b58\u4e8b\u5b9e'},
    {'key': 'causal_attribution', 'label': '\u4e25\u683c\u56e0\u679c\u5f52\u56e0', 'prerequisite': '\u5b9e\u9a8c\u6216\u53ef\u8bc6\u522b\u7684\u5bf9\u7167\u8bbe\u8ba1'},
    {'key': 'market_opportunity', 'label': '\u5b8c\u6574\u5e02\u573a\u673a\u4f1a', 'prerequisite': '\u5e02\u573a\u4e8b\u5b9e\u3001\u884c\u4e1a benchmark \u548c\u5e02\u573a\u8986\u76d6'},
)


_FIELD_LABELS = {
    'payment_amount': '\u9500\u552e\u989d',
    'competitor_name': '竞对店铺',
    'day_cost': '日消耗',
    'day_cost_rate': '消耗环比',
    'intersection_click_uv': '人群争夺交集UV',
    'intersection_rate': '交集环比',
    'buy_uv_rate': '购买UV环比',
    'successful_refund_amount': '\u6210\u529f\u9000\u6b3e\u91d1\u989d',
    'product_visitors': '\u5546\u54c1\u8bbf\u5ba2',
    'payment_buyers': '\u652f\u4ed8\u4e70\u5bb6',
    'returning_payment_buyers': '\u8001\u5ba2\u652f\u4ed8\u4e70\u5bb6',
    'ad_spend': '\u63a8\u5e7f\u82b1\u8d39',
}


def _table_columns(connection, table):
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    if not exists:
        return None
    return {row['name'] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def _coverage(connection, table, definition, columns):
    date_column = definition.get('date_column')
    if date_column not in columns:
        date_column = next((field for field in ('date', 'created_at', 'updated_at', 'imported_at') if field in columns), None)
    entity_column = definition.get('entity_column')
    updated_column = 'updated_at' if 'updated_at' in columns else ('imported_at' if 'imported_at' in columns else None)
    selections = ['COUNT(*) AS row_count']
    if entity_column and entity_column in columns:
        selections.append(f'COUNT(DISTINCT "{entity_column}") AS entity_count')
    else:
        selections.append('0 AS entity_count')
    if date_column and date_column in columns:
        selections.extend([f'MIN("{date_column}") AS start_date', f'MAX("{date_column}") AS end_date'])
    else:
        selections.extend(['NULL AS start_date', 'NULL AS end_date'])
    if updated_column:
        selections.append(f'MAX("{updated_column}") AS latest_update')
    else:
        selections.append('NULL AS latest_update')
    row = connection.execute(f'SELECT {", ".join(selections)} FROM "{table}"').fetchone()
    return {
        'row_count': int(row['row_count'] or 0),
        'entity_count': int(row['entity_count'] or 0),
        'start': row['start_date'],
        'end': row['end_date'],
        'latest_update': row['latest_update'],
    }


def _source_batches(connection, table, columns):
    if 'source_batch_id' not in columns:
        return []
    rows = connection.execute(
        f'''SELECT DISTINCT source_batch_id FROM "{table}"
            WHERE source_batch_id IS NOT NULL AND TRIM(source_batch_id) <> ''
            ORDER BY source_batch_id''',
    ).fetchall()
    return [row['source_batch_id'] for row in rows]


def _metric_entries(definition, availability, columns):
    metadata = metric_metadata()
    entries = []
    for key in definition.get('metric_keys', ()):
        item = dict(metadata[key])
        evidence_fields = list(definition.get('metric_evidence', {}).get(key, item['dependencies']))
        missing = [field for field in evidence_fields if field not in columns]
        item['key'] = key
        item['evidence_fields'] = evidence_fields
        item['availability'] = availability if availability in {'no-data', 'source-unavailable'} else ('missing-fields' if missing else 'available')
        item['missing_fields'] = missing
        item['missing_inputs'] = missing
        item['evidence_level'] = _evidence_level(item['availability'])
        entries.append(item)
    return entries


def _domain(connection, key, definition):
    tables = [(table, _table_columns(connection, table)) for table in definition['source_tables']]
    missing_tables = [table for table, columns in tables if columns is None]
    missing_fields = []
    if missing_tables:
        availability = 'source-unavailable'
        columns = set()
        coverage = {'row_count': 0, 'entity_count': 0, 'start': None, 'end': None, 'latest_update': None}
        source_coverage = []
        source_batches = []
    else:
        source_coverage = [
            {'table': table, 'coverage': _coverage(connection, table, definition, table_columns)}
            for table, table_columns in tables
        ]
        table_coverages = [item['coverage'] for item in source_coverage]
        columns = set().union(*(table_columns for _, table_columns in tables))
        missing_fields = [field for field in definition['required_fields'] if field not in columns]
        starts = [item['start'] for item in table_coverages if item['start']]
        ends = [item['end'] for item in table_coverages if item['end']]
        updates = [item['latest_update'] for item in table_coverages if item['latest_update']]
        coverage = {
            'row_count': sum(item['row_count'] for item in table_coverages),
            'entity_count': max((item['entity_count'] for item in table_coverages), default=0),
            'start': min(starts) if starts else None,
            'end': max(ends) if ends else None,
            'latest_update': max(updates) if updates else None,
        }
        source_batches = sorted({
            batch
            for table, table_columns in tables
            for batch in _source_batches(connection, table, table_columns)
        })
        if not coverage['row_count']:
            availability = 'no-data'
        elif missing_fields:
            availability = 'missing-fields'
        elif len(tables) > 1 and any(not item['row_count'] for item in table_coverages):
            availability = 'partial'
        else:
            availability = 'available'
    raw_fields = [
        {
            'key': field,
            'label': _FIELD_LABELS.get(field, field),
            'availability': 'available' if field in columns else 'missing-fields',
        }
        for field in definition['raw_fields']
    ]
    metrics = _metric_entries(definition, availability, columns)
    capabilities = list(definition.get('capabilities_when_available', ())) if availability == 'available' else []
    limitations = list(definition.get('limitations', ()))
    if missing_tables:
        limitations.append(f'\u6570\u636e\u8868\u4e0d\u53ef\u7528: {", ".join(missing_tables)}')
    if missing_fields:
        limitations.append(f'\u7f3a\u5c11\u5fc5\u586b\u5b57\u6bb5: {", ".join(missing_fields)}')
    return {
        'key': key,
        'label': definition['label'],
        'source_tables': list(definition['source_tables']),
        'grain': list(definition['grain']),
        'raw_fields': raw_fields,
        'coverage': coverage,
        'source_coverage': source_coverage,
        'availability': availability,
        'evidence_level': _evidence_level(availability),
        'missing_inputs': missing_fields,
        'freshness': {
            'start': coverage['start'],
            'end': coverage['end'],
            'latest_update': coverage['latest_update'],
        },
        'derived_metrics': metrics,
        'consumer_pages': list(definition['consumer_pages']),
        'capabilities': capabilities,
        'limitations': limitations,
        'source_batches': source_batches,
    }


def _build_full_catalog(db_path):
    with get_db(db_path) as connection:
        return [
            _domain(connection, key, definition)
            for key, definition in DOMAIN_DEFINITIONS.items()
        ]


def build_catalog(db_path=None, *, domain=None, availability=None):
    if domain is not None and domain not in DOMAIN_DEFINITIONS:
        raise ValueError(f'unknown domain: {domain}')
    if availability is not None and availability not in AVAILABILITIES:
        raise ValueError(f'unknown availability: {availability}')
    resolved_path = db_path if db_path is not None else get_db_path()
    # generation 必须从同一个库读：键里的代数才对应这份目录数据的状态。
    generation = read_mutation_generation(resolved_path)
    cache_key = f'data-capability-catalog:{resolved_path}:g{generation}'
    domains = _catalog_cache.get(cache_key)
    if domains is None:
        with _build_locks_guard:
            snapshot = _snapshots.get(resolved_path)
        if snapshot is not None and snapshot[0] != generation:
            # 库刚被写过（导入/采集）：旧目录仍然描述「有哪些数据」，先交付
            # 它，后台重算；页面门控晚几百毫秒收敛，好过整站等 13s。
            _refresh_in_background(resolved_path, generation)
            domains = snapshot[1]
        else:
            with _build_lock_for(resolved_path):
                domains = _catalog_cache.get(cache_key)
                if domains is None:
                    with _build_locks_guard:
                        snapshot = _snapshots.get(resolved_path)
                    if snapshot is not None and snapshot[0] != generation:
                        _refresh_in_background(resolved_path, generation)
                        domains = snapshot[1]
                    else:
                        domains = _build_full_catalog(resolved_path)
                        # generation 读取失败时（迁移未跑、库暂不可用）不能写
                        # 缓存：键里没有 generation，写进去就放弃了跨进程失效
                        # 能力（与 cached_api 的 CACHE-01 处理一致）。
                        _store_snapshot(resolved_path, generation, domains)
    if domain is not None:
        domains = [item for item in domains if item['key'] == domain]
    if availability is not None:
        domains = [item for item in domains if item['availability'] == availability]
    counts = {state: sum(item['availability'] == state for item in domains) for state in AVAILABILITIES}
    return {
        'summary': {
            'domain_count': len(domains),
            'available': counts['available'],
            'partial': counts['partial'],
            'no_data': counts['no-data'],
            'source_unavailable': counts['source-unavailable'],
            'missing_fields': counts['missing-fields'],
        },
        'domains': domains,
        'unsupported_capabilities': [dict(item) for item in UNSUPPORTED_CAPABILITIES],
    }
