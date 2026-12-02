import json

from db import get_db, get_shop_id
from repos.audit_repo import AuditRepo


class LifecycleRepo:
    @staticmethod
    def product_row(product_id):
        with get_db() as connection:
            row = connection.execute(
                'SELECT product_id, title, list_date FROM products WHERE product_id = ?',
                (product_id,),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def product_rows(product_ids=None):
        with get_db() as connection:
            scope = ' WHERE product_id IN (SELECT value FROM json_each(?))' if product_ids is not None else ''
            params = (json.dumps([str(pid) for pid in product_ids]),) if product_ids is not None else ()
            rows = connection.execute('SELECT product_id, title, list_date FROM products' + scope + ' ORDER BY product_id', params).fetchall()
        return [dict(row) for row in rows]

    # 超过这个商品数时，带 IN 作用域的查询反而比整表扫描更慢：
    # 2026-11-15 实测同一份库，daily_data 全量扫描 1.88s，而 1 万个 id 的
    # 「IN (SELECT value FROM json_each(?))」5 分钟没跑完、按 400 一段切开的
    # IN(?,...) 也要 10.5s（1.04M 行）。因此大范围直接走全量，再由调用方按
    # product_id 取用；结果集合是超集，语义不变。
    FULL_SCAN_THRESHOLD = 800

    @staticmethod
    def assessment_context(product_ids=None):
        shop_id = get_shop_id()
        # 单个 JSON 参数避免 SQLite 变量上限；None 保留原全量入口，[] 明确为空。
        if product_ids is not None and len(product_ids) > LifecycleRepo.FULL_SCAN_THRESHOLD:
            product_ids = None
        scope = ' AND product_id IN (SELECT value FROM json_each(?))' if product_ids is not None else ''
        params = (json.dumps([str(pid) for pid in product_ids]),) if product_ids is not None else ()
        monthly_scope = scope.replace('AND product_id', 'AND m.product_id')
        profile_scope = (' WHERE 1=1' + scope) if scope else ''
        with get_db() as connection:
            # 不要在这里 ORDER BY product_id, date：库里没有 (shop_id, product_id, date)
            # 这个顺序的索引，SQLite 只能对 111 万行做临时表排序 —— 2026-11-15
            # 实测同一条查询「带排序 7.81s / 不带 1.88s」，占满整页 11s 的 6s。
            # 改为取回后按商品分组、再按日期排各商品的小数组（总代价 <1s）。
            # ipv/buyers 两列在生命周期评估里没被用到，一并去掉。
            daily = connection.execute(
                f'''SELECT product_id, date, payment_amount, payment_conversion, ad_spend
                   FROM daily_data WHERE shop_id = ?{scope}''', (shop_id, *params)
            ).fetchall()
            monthly = connection.execute(
                f'''SELECT m.product_id, m.month, m.payment_amount,
                          COUNT(DISTINCT d.date) AS covered_days,
                          CAST(strftime('%d', date(m.month || '-01', '+1 month', '-1 day')) AS INTEGER) AS expected_days
                   FROM monthly_data m
                   LEFT JOIN daily_data d ON d.shop_id = ? AND d.product_id = m.product_id
                                           AND d.date >= m.month || '-01'
                                           AND d.date < date(m.month || '-01', '+1 month')
                   WHERE 1=1{monthly_scope}
                   GROUP BY m.product_id, m.month, m.payment_amount
                   ORDER BY m.product_id, m.month'''
                , (shop_id, *params)).fetchall()
            profiles = connection.execute('SELECT * FROM lifecycle_profiles' + profile_scope, params).fetchall()
            history = connection.execute('SELECT * FROM lifecycle_history' + profile_scope + ' ORDER BY product_id, id DESC', params).fetchall()

        context = {'daily': {}, 'monthly': {}, 'profiles': {}, 'history': {}}
        for row in daily:
            item = dict(row)
            context['daily'].setdefault(item.pop('product_id'), []).append(item)
        for rows in context['daily'].values():
            rows.sort(key=lambda item: item['date'])
        for row in monthly:
            item = dict(row)
            context['monthly'].setdefault(item.pop('product_id'), []).append(item)
        for row in profiles:
            item = dict(row)
            context['profiles'][item['product_id']] = item
        for row in history:
            item = dict(row)
            context['history'].setdefault(item['product_id'], []).append(item)
        return context

    @staticmethod
    def daily_rows(product_id):
        shop_id = get_shop_id()
        with get_db() as connection:
            rows = connection.execute(
                '''SELECT date, payment_amount, ipv, buyers, payment_conversion, ad_spend
                   FROM daily_data WHERE shop_id = ? AND product_id = ? ORDER BY date''', (shop_id, product_id)
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def monthly_rows(product_id):
        shop_id = get_shop_id()
        with get_db() as connection:
            rows = connection.execute(
                '''SELECT m.month, m.payment_amount,
                          COUNT(DISTINCT d.date) AS covered_days,
                          CAST(strftime('%d', date(m.month || '-01', '+1 month', '-1 day')) AS INTEGER) AS expected_days
                   FROM monthly_data m
                   LEFT JOIN daily_data d ON d.shop_id = ? AND d.product_id = m.product_id
                                           AND d.date >= m.month || '-01'
                                           AND d.date < date(m.month || '-01', '+1 month')
                   WHERE m.product_id = ?
                   GROUP BY m.month, m.payment_amount ORDER BY m.month''', (shop_id, product_id)
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def get_profile(product_id):
        with get_db() as connection:
            row = connection.execute('SELECT * FROM lifecycle_profiles WHERE product_id = ?', (product_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def upsert(profile, reason, operator):
        with get_db() as connection:
            try:
                existing = connection.execute('SELECT * FROM lifecycle_profiles WHERE product_id = ?', (profile['product_id'],)).fetchone()
                if existing and existing['version'] != profile['version']:
                    return None
                version = (existing['version'] if existing else 0) + 1
                connection.execute(
                    '''INSERT INTO lifecycle_profiles (
                         product_id, recommended_stage, manual_stage, stage_locked, seasonal_attribute,
                         seasonal_source, confidence, rationale, next_key_date, version, updated_by
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(product_id) DO UPDATE SET
                         recommended_stage=excluded.recommended_stage, manual_stage=excluded.manual_stage,
                         stage_locked=excluded.stage_locked, seasonal_attribute=excluded.seasonal_attribute,
                         seasonal_source=excluded.seasonal_source, confidence=excluded.confidence,
                         rationale=excluded.rationale, next_key_date=excluded.next_key_date,
                         version=excluded.version, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP''',
                    (profile['product_id'], profile.get('recommended_stage'), profile.get('manual_stage'),
                     int(bool(profile.get('stage_locked'))), profile.get('seasonal_attribute'),
                     profile.get('seasonal_source'), profile.get('confidence'), profile.get('rationale'),
                     profile.get('next_key_date'), version, operator),
                )
                connection.execute(
                    '''INSERT INTO lifecycle_history (product_id, recommended_stage, manual_stage, seasonal_attribute,
                       locked, reason, operator, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                    (profile['product_id'], profile.get('recommended_stage'), profile.get('manual_stage'),
                     profile.get('seasonal_attribute'), int(bool(profile.get('stage_locked'))), reason, operator, version),
                )
                after = connection.execute(
                    'SELECT * FROM lifecycle_profiles WHERE product_id = ?', (profile['product_id'],)
                ).fetchone()
                AuditRepo.record(
                    'lifecycle', profile['product_id'], 'update', operator, reason,
                    dict(existing) if existing else None, dict(after), connection=connection,
                )
                connection.commit()
                return version
            except Exception:
                connection.rollback()
                raise

    @staticmethod
    def history(product_id):
        with get_db() as connection:
            rows = connection.execute('SELECT * FROM lifecycle_history WHERE product_id = ? ORDER BY id DESC', (product_id,)).fetchall()
        return [dict(row) for row in rows]
