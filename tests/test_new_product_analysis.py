# -*- coding: utf-8 -*-
"""新品分析：评分、分层、推广标准与 API 契约。"""
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.new_product_analysis_service import (  # noqa: E402
    _in_scope,
    classify,
    promotion_plan,
    score_product,
)


class ScoreAndTierTests(unittest.TestCase):
    def test_score_is_anchor_based_and_monotonic(self):
        strong = {
            'net_sales': 3000, 'conversion_rate': 0.06, 'cart_rate': 0.22,
            'uv_per_day': 120, 'wow_growth': 0.5, 'ad_spend': 500,
            'roi': 6, 'expense_ratio': 0.12, 'days_online': 20, 'data_days': 20,
        }
        weak = {
            'net_sales': 50, 'conversion_rate': 0.002, 'cart_rate': 0.01,
            'uv_per_day': 3, 'wow_growth': -0.8, 'ad_spend': 100,
            'roi': 0.2, 'expense_ratio': 2.0, 'days_online': 20, 'data_days': 20,
        }
        strong_score, strong_parts = score_product(strong)
        weak_score, _ = score_product(weak)
        self.assertGreater(strong_score, 75)
        self.assertLess(weak_score, 40)
        # 超出锚点不额外加分：3000 和 6000 净销售的规模分都封顶 100。
        richer = dict(strong, net_sales=6000)
        richer_score, richer_parts = score_product(richer)
        self.assertEqual(richer_parts['scale'], 100)
        self.assertEqual(richer_parts['scale'], 100)
        self.assertLessEqual(richer_score, 100)

    def test_growth_is_the_core_score_component(self):
        base = {
            'net_sales': 1200, 'conversion_rate': 0.03, 'cart_rate': 0.12,
            'uv_per_day': 40, 'wow_growth': 0.0, 'growth_rate': 0.0,
            'ad_spend': 200, 'roi': 4, 'expense_ratio': 0.2,
            'days_online': 20, 'data_days': 20,
        }
        flat, _ = score_product(base)
        growing, _ = score_product(dict(base, growth_rate=1.0, wow_growth=1.0))
        declining, _ = score_product(dict(base, growth_rate=-1.0, wow_growth=-1.0))
        self.assertGreater(growing, flat)
        self.assertGreater(flat, declining)
        self.assertGreaterEqual(growing - flat, 14.0)

    def test_growth_gates_drive_s_and_a(self):
        metrics = {
            'days_online': 20, 'data_days': 20, 'net_sales': 2000,
            'conversion_rate': 0.05, 'cart_rate': 0.2, 'uv_per_day': 100,
            'growth_rate': 0.2, 'growth_basis': 'wow_7d', 'wow_growth': 0.2,
            'ad_spend': 200, 'roi': 4, 'expense_ratio': 0.2, 'refund_rate': 0.05,
        }
        tier, action, reasons = classify(metrics, 80)
        self.assertEqual(tier, 'S')
        self.assertEqual(action, 'scale')
        self.assertTrue(any('近7日' in reason for reason in reasons))
        tier, action, _ = classify(dict(metrics, growth_rate=-0.2, wow_growth=-0.2), 80)
        self.assertEqual(tier, 'B')
        self.assertNotIn(action, {'scale', 'cultivate'})

    def test_insufficient_days_force_observation_tier(self):
        metrics = {
            'days_online': 3, 'data_days': 3, 'net_sales': 8000, 'conversion_rate': 0.08,
            'cart_rate': 0.25, 'uv_per_day': 300, 'wow_growth': None,
            'ad_spend': 0, 'roi': None, 'expense_ratio': None, 'refund_rate': 0.0,
        }
        tier, action, reasons = classify(metrics, 95)
        self.assertEqual(tier, 'B')
        self.assertEqual(action, 'watch')
        self.assertTrue(any('样本不足' in reason for reason in reasons))

    def test_high_refund_blocks_scaling(self):
        metrics = {
            'days_online': 20, 'data_days': 20, 'net_sales': 5000, 'conversion_rate': 0.06,
            'cart_rate': 0.2, 'uv_per_day': 120, 'wow_growth': 0.2,
            'ad_spend': 300, 'roi': 5, 'expense_ratio': 0.1, 'refund_rate': 0.42,
        }
        tier, action, reasons = classify(metrics, 88)
        self.assertIn(tier, {'B', 'C'})
        self.assertEqual(action, 'fix_refund')
        self.assertTrue(any('退款率' in reason for reason in reasons))

    def test_sock_scope_keeps_socks_and_drops_non_sock_and_live(self):
        scope = {'mode': 'sock', 'label': '标品袜子'}
        sock = {'category': '女士内衣>短袜/打底袜/丝袜/美腿袜（新）>中筒袜', 'shop_label': '标品袜子', 'title': '羊毛中筒袜'}
        nonstandard = {'category': '女士内衣>短袜/打底袜', 'shop_label': '非标袜子女', 'title': '卡通中筒袜'}
        live = {'category': '女士内衣>短袜/打底袜', 'shop_label': '直播', 'title': '直播专享袜'}
        scarf = {'category': '服饰配件>围巾/丝巾/披肩', 'shop_label': '儿童袜', 'title': '儿童围巾'}
        hair = {'category': '饰品>发饰', 'shop_label': '成人周边', 'title': '发夹'}
        self.assertTrue(_in_scope(sock, scope))
        self.assertFalse(_in_scope(nonstandard, scope))
        self.assertFalse(_in_scope(live, scope))
        self.assertFalse(_in_scope(scarf, scope))
        self.assertFalse(_in_scope(hair, scope))

    def test_promotion_budget_scales_with_daily_net_and_caps(self):
        plan = promotion_plan(
            'S',
            {'net_per_day': 400, 'gross_margin': 0.5},
            store_margin=0.35,
        )
        self.assertEqual(plan['daily_budget'], 100)  # 400 × 25%
        self.assertEqual(plan['target_roi'], 3.0)     # 1/0.5 × 1.5
        capped = promotion_plan('S', {'net_per_day': 99999, 'gross_margin': 0.5}, 0.35)
        self.assertEqual(capped['daily_budget'], 600)
        stopped = promotion_plan('C', {'net_per_day': 400, 'gross_margin': 0.5}, 0.35)
        self.assertEqual(stopped['daily_budget'], 0)
        self.assertIsNone(stopped['target_roi'])


class NewProductAnalysisApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tmall-new-product-analysis-')
        from app import create_app
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': os.path.join(self.temp.name, 'dashboard.db')})
        self.client = self.app.test_client()
        self._seed()

    def tearDown(self):
        self.temp.cleanup()

    def _seed(self):
        from db import get_db
        with get_db(self.app.config['DATABASE_PATH']) as conn:
            conn.executemany(
                'INSERT INTO on_sale_rows (snapshot_date, product_id, title, up_shelf_date) VALUES (?, ?, ?, ?)',
                [
                    ('2026-11-17', 'p-good', '测试新品A', '2026-10-25 10:00'),
                    ('2026-11-17', 'p-new', '测试新品B', '2026-11-15 09:00'),
                    ('2026-11-17', 'p-old', '测试老品', '2026-08-01 09:00'),
                ],
            )
            # 档案日期在窗口内、但不在在售快照里：不应被当成新品。
            conn.execute(
                "INSERT INTO products (product_id, title, list_date, status) VALUES ('p-archive', '档案日期新品', '2026-11-01 00:00:00', 'inactive')"
            )
            rows = []
            for day in range(1, 11):
                rows.append((
                    'p-good', f'2026-11-{7 + day:02d}', 150.0 + day * 20, 400.0, 10.0, 15, 300,
                    60, 10, 50.0, 150.0, 12,
                ))
            rows += [
                ('p-new', '2026-11-15', 40.0, 50.0, 0.0, 2, 30, 3, 1, 10.0, 15.0, 2),
                ('p-new', '2026-11-16', 40.0, 50.0, 0.0, 2, 30, 3, 1, 10.0, 15.0, 2),
                ('p-old', '2026-11-10', 500.0, 600.0, 0.0, 20, 400, 80, 10, 20.0, 200.0, 18),
            ]
            conn.executemany(
                '''INSERT INTO daily_data
                   (product_id, date, net_sales, payment_amount, refund_amount, payment_qty,
                    ipv, cart_users, fav_users, ad_spend, gross_profit, buyers)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                rows,
            )
            conn.commit()

    def test_endpoint_returns_layered_new_products_only(self):
        response = self.client.get('/api/products/new-analysis?end=2026-11-17&days=30')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload['ok'])
        data = payload['data']
        ids = {row['product_id'] for row in data['items']}
        self.assertEqual(ids, {'p-good', 'p-new'})
        self.assertNotIn('p-archive', ids)
        self.assertNotIn('p-old', ids)
        summary = data['summary']
        self.assertEqual(summary['new_count'], 2)
        self.assertEqual(summary['potential_count'], 1)
        good = next(row for row in data['items'] if row['product_id'] == 'p-good')
        self.assertEqual(good['tier'], 'S')
        self.assertIsNotNone(good['entry_growth_rate'])
        self.assertEqual(good['observation_bucket'], '15-30')
        self.assertEqual(good['list_source'], 'on_sale_snapshot')
        self.assertGreater(good['promotion']['daily_budget'], 0)
        new = next(row for row in data['items'] if row['product_id'] == 'p-new')
        self.assertEqual(new['tier'], 'B')
        self.assertEqual(new['action'], 'watch')
        self.assertFalse(new['data_sufficient'])

    def test_endpoint_filters_but_keeps_window_summary(self):
        response = self.client.get('/api/products/new-analysis?end=2026-11-17&days=30&tier=S&limit=10')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual([row['product_id'] for row in data['items']], ['p-good'])
        self.assertEqual(data['filtered_count'], 1)
        # 摘要仍描述整个窗口，不能因为筛选而缩水。
        self.assertEqual(data['summary']['new_count'], 2)

    def test_endpoint_category_mode_sock_excludes_non_sock_and_live(self):
        from db import get_db
        with get_db(self.app.config['DATABASE_PATH']) as conn:
            conn.executemany(
                'INSERT INTO on_sale_rows (snapshot_date, product_id, title, up_shelf_date) VALUES (?, ?, ?, ?)',
                [
                    ('2026-11-17', 'p-sock', '测试袜子', '2026-11-10 10:00'),
                    ('2026-11-17', 'p-scarf', '测试围巾', '2026-11-10 10:00'),
                    ('2026-11-17', 'p-live', '直播专享袜子', '2026-11-10 10:00'),
                    ('2026-11-17', 'p-nonstandard', '非标袜子', '2026-11-10 10:00'),
                ],
            )
            conn.executemany(
                'INSERT INTO products (product_id, title, category, shop_label, status) VALUES (?, ?, ?, ?, ?)',
                [
                    ('p-sock', '测试袜子', '女士内衣>短袜/打底袜/丝袜/美腿袜（新）>中筒袜', '标品袜子', 'active'),
                    ('p-scarf', '测试围巾', '服饰配件>围巾/丝巾/披肩', '儿童袜', 'active'),
                    ('p-live', '直播专享袜子', '女士内衣>短袜/打底袜', '直播', 'active'),
                    ('p-nonstandard', '非标袜子', '女士内衣>短袜/打底袜', '非标袜子女', 'active'),
                ],
            )
            conn.commit()
        from unittest.mock import patch
        with patch('api.new_product_analysis_api.SOCK_LABEL', '标品袜子'):
            response = self.client.get('/api/products/new-analysis?end=2026-11-17&days=30&category_mode=sock')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual([row['product_id'] for row in data['items']], ['p-sock'])
        self.assertEqual(data['scope']['mode'], 'sock')

    def test_trend_endpoint_returns_daily_sales_and_units(self):
        response = self.client.get('/api/products/new-analysis/p-good/trend?end=2026-11-17&days=30')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(len(data['series']), 24)
        self.assertEqual(data['data_days'], 10)
        self.assertEqual(data['missing_days'], 14)
        known = [row for row in data['series'] if not row['missing']]
        self.assertEqual(sum(row['net_sales'] for row in known), 2600)
        self.assertEqual(sum(row['payment_qty'] for row in known), 150)
        self.assertEqual(data['window']['start'], '2026-10-25')
        self.assertIn('conversion_rate', known[0])
        self.assertIn('payment_amount', known[0])
        self.assertIn('refund_amount', known[0])
        self.assertTrue(any(row['missing'] for row in data['series']))

    def test_latest_snapshot_is_independent_of_daily_cutoff(self):
        from db import get_db
        with get_db(self.app.config['DATABASE_PATH']) as conn:
            conn.execute("INSERT INTO on_sale_rows(snapshot_date,product_id,title,up_shelf_date) VALUES('2026-11-19','p-fresh','新上架','2026-11-19')")
            conn.commit()
        body = self.client.get('/api/products/new-analysis').get_json()
        data = body['data']
        self.assertEqual(data['window']['end'], '2026-11-19')
        self.assertEqual(data['source']['daily_end'], '2026-11-17')
        self.assertEqual(body['availability'], 'partial')
        fresh = next(row for row in data['items'] if row['product_id'] == 'p-fresh')
        self.assertEqual(fresh['data_status'], 'pending')
        self.assertIsNone(fresh['net_sales'])
        self.assertIsNone(fresh['ad_spend'])
        self.assertIsNone(fresh['score'])
        self.assertEqual(fresh['promotion']['daily_budget'], 0)
        self.assertEqual(fresh['trend']['net_sales'], [None])
        trend = self.client.get('/api/products/new-analysis/p-fresh/trend').get_json()['data']
        self.assertEqual(trend['window']['start'], '2026-11-19')
        self.assertEqual(trend['window']['end'], '2026-11-19')
        self.assertIsNone(trend['series'][0]['net_sales'])
        historical = self.client.get('/api/products/new-analysis?end=2026-11-17').get_json()['data']
        self.assertNotIn('p-fresh', [row['product_id'] for row in historical['items']])

    def test_snapshot_without_any_daily_facts_still_lists_pending_items(self):
        from db import get_db
        with get_db(self.app.config['DATABASE_PATH']) as conn:
            conn.execute('DELETE FROM daily_data')
            conn.commit()
        data = self.client.get('/api/products/new-analysis').get_json()['data']
        self.assertEqual(data['window']['end'], '2026-11-17')
        self.assertIsNone(data['source']['daily_end'])
        self.assertEqual(len(data['items']), 2)
        self.assertTrue(all(row['score'] is None for row in data['items']))

    def test_endpoint_rejects_bad_window(self):
        response = self.client.get('/api/products/new-analysis?days=3')
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')


if __name__ == '__main__':
    unittest.main()