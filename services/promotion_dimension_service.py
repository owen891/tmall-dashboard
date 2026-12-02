"""万相台关键词/人群/地域/单元维度查询服务。

这些维度的原始事实分别落在 promotion_keyword_daily / promotion_crowd_daily /
promotion_area_daily；单元维度复用 promotion_daily_facts.grain='unit'。
本服务只做只读聚合，不把维度行混入 promotion_daily_facts 的总盘。
"""
from db import get_db, get_shop_id


class PromotionDimensionValidationError(ValueError):
    pass


class PromotionDimensionService:
    DIMENSIONS = {
        'keyword': {
            'table': 'promotion_keyword_daily',
            'id': 'bidword_id',
            'name': 'bidword_name',
            'group': ('channel', 'campaign_id', 'unit_id', 'product_id', 'bidword_id', 'bidword_name'),
            'filters': ('channel', 'campaign_id', 'unit_id', 'product_id'),
            'base_where': '',
        },
        'crowd': {
            'table': 'promotion_crowd_daily',
            'id': 'crowd_id',
            'name': 'crowd_name',
            'group': ('channel', 'campaign_id', 'unit_id', 'product_id', 'crowd_id', 'crowd_name'),
            'filters': ('channel', 'campaign_id', 'unit_id', 'product_id'),
            'base_where': '',
        },
        'area': {
            'table': 'promotion_area_daily',
            'id': 'province',
            'name': 'province',
            'group': ('channel', 'province'),
            'filters': ('channel',),
            'base_where': '',
        },
        'unit': {
            'table': 'promotion_daily_facts',
            'id': 'unit_id',
            'name': 'unit_id',
            'group': ('channel', 'campaign_id', 'unit_id'),
            'filters': ('channel', 'campaign_id', 'unit_id', 'product_id'),
            'base_where': "grain = 'unit'",
        },
    }
    SORT_COLUMNS = {
        'id': 'dimension_id', 'name': 'dimension_name',
        'ad_spend': 'ad_spend', 'attributed_payment_amount': 'attributed_payment_amount',
        'roi': 'roi', 'impressions': 'impressions', 'clicks': 'clicks',
        'ctr': 'ctr', 'cpc': 'cpc', 'payment_buyers': 'payment_buyers',
        'cvr': 'cvr', 'cart_adds': 'cart_adds', 'new_buyers': 'new_buyers',
        'campaign_id': 'campaign_id', 'unit_id': 'unit_id', 'product_id': 'product_id',
        'channel': 'channel', 'province': 'dimension_name',
    }

    @classmethod
    def _config(cls, dimension):
        key = str(dimension or '').strip().lower()
        if key not in cls.DIMENSIONS:
            raise PromotionDimensionValidationError(
                f'不支持的维度: {dimension}；仅支持 keyword/crowd/area/unit')
        return key, cls.DIMENSIONS[key]

    @staticmethod
    def _derive(row):
        spend = row.get('ad_spend')
        revenue = row.get('attributed_payment_amount')
        clicks = row.get('clicks')
        impressions = row.get('impressions')
        buyers = row.get('payment_buyers')
        row['roi'] = round(revenue / spend, 6) if spend not in (None, 0) and revenue is not None else None
        row['ctr'] = round(clicks / impressions * 100, 6) if impressions not in (None, 0) and clicks is not None else None
        row['cpc'] = round(spend / clicks, 6) if clicks not in (None, 0) and spend is not None else None
        row['cvr'] = round(buyers / clicks * 100, 6) if clicks not in (None, 0) and buyers is not None else None
        row['cart_cost'] = round(spend / row['cart_adds'], 6) if row.get('cart_adds') not in (None, 0) and spend is not None else None
        row['new_customer_cost'] = round(spend / row['new_buyers'], 6) if row.get('new_buyers') not in (None, 0) and spend is not None else None
        return row

    @classmethod
    def list(cls, dimension, start_date, end_date, filters=None, page=1, page_size=50,
             sort='ad_spend', order='desc', search='', min_spend=None, zero_only=False):
        key, config = cls._config(dimension)
        if not start_date or not end_date:
            raise PromotionDimensionValidationError('必须提供 start 和 end')
        try:
            page = max(int(page or 1), 1)
            page_size = min(max(int(page_size or 50), 1), 200)
        except (TypeError, ValueError) as exc:
            raise PromotionDimensionValidationError('page 和 page_size 必须是整数') from exc
        filters = filters or {}
        sort_sql = cls.SORT_COLUMNS.get(str(sort or 'ad_spend'))
        if not sort_sql:
            raise PromotionDimensionValidationError(f'不支持的排序字段: {sort}')
        order_sql = 'ASC' if str(order).lower() == 'asc' else 'DESC'

        table = config['table']
        dimension_id = config['id']
        dimension_name = config['name']
        group_cols = config['group']
        select_cols = [
            f'{dimension_id} AS dimension_id',
            f'{dimension_name} AS dimension_name',
            *[col for col in group_cols if col not in (dimension_id, dimension_name)],
            'SUM(ad_spend) AS ad_spend',
            'SUM(attributed_payment_amount) AS attributed_payment_amount',
            'SUM(impressions) AS impressions',
            'SUM(clicks) AS clicks',
            'SUM(payment_buyers) AS payment_buyers',
            'SUM(direct_payment_amount) AS direct_payment_amount',
            'SUM(indirect_payment_amount) AS indirect_payment_amount',
            'SUM(cart_adds) AS cart_adds',
            'SUM(new_buyers) AS new_buyers',
            'MAX(source_batch_id) AS source_batch_id',
            # 派生列必须在这里先算出来，外层 ORDER BY 才能按 roi/ctr/cpc/cvr 排序。
            'SUM(attributed_payment_amount) / NULLIF(SUM(ad_spend), 0) AS roi',
            'SUM(clicks) * 100.0 / NULLIF(SUM(impressions), 0) AS ctr',
            'SUM(ad_spend) / NULLIF(SUM(clicks), 0) AS cpc',
            'SUM(payment_buyers) * 100.0 / NULLIF(SUM(clicks), 0) AS cvr',
            'SUM(ad_spend) / NULLIF(SUM(cart_adds), 0) AS cart_cost',
            'SUM(ad_spend) / NULLIF(SUM(new_buyers), 0) AS new_customer_cost',
            'COUNT(*) AS row_count',
        ]
        where = ['shop_id = ?', 'date BETWEEN ? AND ?']
        params = [get_shop_id(), start_date, end_date]
        if config.get('base_where'):
            where.append(config['base_where'])
        label = str(filters.get('shop_label') or '').strip()
        if label and label != 'all' and key in ('keyword', 'crowd', 'unit'):
            where.append(
                f"({table}.product_id = '' OR EXISTS (SELECT 1 FROM products p "
                f"WHERE p.product_id = {table}.product_id "
                "AND (p.shop_label = ? OR instr(',' || p.shop_label || ',', ',' || ? || ',') > 0)))"
            )
            params.extend([label, label])
        for field in config['filters']:
            if filters.get(field):
                where.append(f'{field} = ?')
                params.append(filters[field])
        if search:
            where.append(f'({dimension_id} LIKE ? OR {dimension_name} LIKE ?)')
            search_like = f'%{search}%'
            params.extend([search_like, search_like])

        group_sql = (
            f"SELECT {', '.join(select_cols)} FROM {table} "
            f"WHERE {' AND '.join(where)} "
            f"GROUP BY {', '.join(group_cols)}"
        )
        having = []
        having_params = []
        if min_spend not in (None, ''):
            try:
                min_spend_value = float(min_spend)
            except (TypeError, ValueError) as exc:
                raise PromotionDimensionValidationError('min_spend 必须是数字') from exc
            having.append('SUM(ad_spend) >= ?')
            having_params.append(min_spend_value)
        if zero_only:
            having.append('SUM(ad_spend) > 0 AND SUM(attributed_payment_amount) = 0')
        if having:
            group_sql += ' HAVING ' + ' AND '.join(having)

        with get_db() as conn:
            total = conn.execute(
                f'SELECT COUNT(*) FROM ({group_sql}) grouped', [*params, *having_params]
            ).fetchone()[0]
            rows = [dict(row) for row in conn.execute(
                f'SELECT * FROM ({group_sql}) grouped ORDER BY {sort_sql} {order_sql} LIMIT ? OFFSET ?',
                [*params, *having_params, page_size, (page - 1) * page_size],
            ).fetchall()]
            summary_row = conn.execute(
                f'''SELECT SUM(ad_spend) AS ad_spend,
                           SUM(attributed_payment_amount) AS attributed_payment_amount,
                           SUM(impressions) AS impressions,
                           SUM(clicks) AS clicks,
                           SUM(payment_buyers) AS payment_buyers,
                           SUM(direct_payment_amount) AS direct_payment_amount,
                           SUM(indirect_payment_amount) AS indirect_payment_amount,
                           SUM(cart_adds) AS cart_adds,
                           SUM(new_buyers) AS new_buyers,
                           COUNT(*) AS row_count
                    FROM ({group_sql}) grouped''',
                [*params, *having_params],
            ).fetchone()

        for row in rows:
            cls._derive(row)
        summary = cls._derive(dict(summary_row)) if summary_row else {}
        return {
            'dimension': key,
            'rows': rows,
            'total': total,
            'page': page,
            'page_size': page_size,
            'summary': summary,
            'columns': ['dimension_id', 'dimension_name', 'channel', 'campaign_id',
                        'unit_id', 'product_id', 'ad_spend',
                        'attributed_payment_amount', 'roi', 'impressions', 'clicks',
                        'ctr', 'cpc', 'payment_buyers', 'cvr', 'cart_adds',
                        'new_buyers', 'cart_cost', 'new_customer_cost'],
            'date_range': {'start': start_date, 'end': end_date},
        }


promotion_dimension_service = PromotionDimensionService()
