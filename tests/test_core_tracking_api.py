import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# 采集器是独立私有仓库；其模块内部按顶层名 import 同目录模块（cdp_endpoint）。
COLLECTORS_DIR = os.path.join(PROJECT_ROOT, 'collectors')
if os.path.isdir(COLLECTORS_DIR) and COLLECTORS_DIR not in sys.path:
    sys.path.insert(0, COLLECTORS_DIR)

COLLECTORS_AVAILABLE = os.path.isfile(
    os.path.join(COLLECTORS_DIR, 'collect_sycm_item_flow_v6.py')
)


class CoreTrackingApiTests(unittest.TestCase):
    def setUp(self):
        if not COLLECTORS_AVAILABLE:
            self.skipTest('private collectors repo is not installed')
        self.temp = tempfile.TemporaryDirectory(prefix='tmall-dashboard-core-tracking-tests-')
        from app import create_app
        self.path = os.path.join(self.temp.name, 'dashboard.db')
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.path})
        self.client = self.app.test_client()
        self._seed()

    def tearDown(self):
        self.temp.cleanup()

    def _seed(self):
        from db import get_db
        try:
            from collectors.collect_sycm_item_flow_v6 import save_to_db as ensure_flow_schema
        except ImportError:
            self.temp.cleanup()
            self.skipTest('private collectors repo is not installed')
        with get_db(self.path) as conn:
            # 流量来源表由采集器自建（不在 db_migrations 里），测试库需要先建出来。
            # 复用采集器自己的 DDL，避免在这里复制一份 25 列的表结构。
            ensure_flow_schema(conn, {}, '1970-01-01')
            conn.execute("INSERT INTO products (product_id, title, list_date, image_url) "
                         "VALUES ('ct-a', '核心款A', '2026-10-01', 'https://img.alicdn.com/a.jpg')")
            conn.execute("INSERT INTO products (product_id, title, list_date) VALUES ('ct-b', '核心款B', NULL)")
            for date, values in (
                ('2026-10-01', (100, 60, 1000, 100, 400, 200, 10, 20, 50, 0.05)),
                ('2026-10-02', (200, 120, 2000, 0, 800, 400, 20, 40, 60, 0.06)),
            ):
                ipv, search_visitors, payment, refund, gross, profit, buyers, carts, ad_spend, search_cvr = values
                conn.execute(
                    """INSERT INTO daily_data
                       (shop_id, product_id, date, ipv, search_visitors, payment_amount, refund_amount,
                        gross_profit, operating_profit, buyers, cart_users, cart_qty, fav_users,
                        new_payment_buyers, ad_spend, search_conversion, recommend_ipv)
                       VALUES ('default', 'ct-a', ?, ?, ?, ?, ?, ?, ?, ?, ?, 15, 3, 4, ?, ?, NULL)""",
                    (date, ipv, search_visitors, payment, refund, gross, profit, buyers, carts, ad_spend, search_cvr),
                )
            # ct-b 没有任何推广行，用于验证花费回退到商品日报
            conn.execute(
                """INSERT INTO daily_data
                   (shop_id, product_id, date, ipv, search_visitors, payment_amount, refund_amount,
                    gross_profit, operating_profit, buyers, cart_users, ad_spend, search_conversion)
                   VALUES ('default', 'ct-b', '2026-10-01', 50, 30, 500, 0, 200, 100, 5, 10, 80, 0.04)"""
            )
            promo_rows = (
                ('2026-10-01', '全部', 40, 200, 160, 8, 4, 200),
                ('2026-10-02', '全部', 60, 300, 240, 12, 6, 300),
            )
            for date, channel, spend, attributed, direct, carts, new_buyers, clicks in promo_rows:
                conn.execute(
                    """INSERT INTO promotion_daily_facts
                       (shop_id, date, channel, product_id, grain, ad_spend,
                        attributed_payment_amount, direct_payment_amount, cart_adds, new_buyers, clicks)
                       VALUES ('default', ?, ?, 'ct-a', 'product', ?, ?, ?, ?, ?, ?)""",
                    (date, channel, spend, attributed, direct, carts, new_buyers, clicks),
                )
            # 流量来源：手淘推荐是顶层渠道（parent_channel 为空），
            # 直通车/引力魔方是「效果广告」下的二级节点。
            flow_rows = (
                ('2026-10-01', '手淘推荐', None, 1, 45),
                ('2026-10-01', '关键词推广', '效果广告', 2, 197),
                ('2026-10-01', '人群推广', '效果广告', 2, 11),
                ('2026-10-02', '手淘推荐', None, 1, 55),
                ('2026-10-02', '关键词推广', '效果广告', 2, 210),
                ('2026-10-02', '人群推广', '效果广告', 2, 13),
            )
            for stat_date, channel, parent, level, uv in flow_rows:
                conn.execute(
                    """INSERT INTO sycm_item_flow_source_daily
                       (stat_date, item_id, channel_name, parent_channel, level, uv, belong)
                       VALUES (?, 'ct-a', ?, ?, ?, ?, 'farthest')""",
                    (stat_date, channel, parent, level, uv),
                )
            conn.commit()

    # ---- 清单 ----

    def test_products_falls_back_to_auto_mode_when_no_core_tag(self):
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['availability'], 'available')
        data = payload['data']
        self.assertEqual(data['mode'], 'auto')
        self.assertEqual([item['product_id'] for item in data['items']], ['ct-a', 'ct-b'])
        self.assertEqual(data['summary']['count'], 2)
        self.assertEqual(data['summary']['gsv'], 3500.0)
        self.assertTrue(any('核心款' in item for item in payload['limitations']))

    def test_products_prefers_core_tag_over_auto_ranking(self):
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute("INSERT INTO product_tags (product_id, tag) VALUES ('ct-b', '核心款')")
            conn.commit()
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        data = payload['data']
        self.assertEqual(data['mode'], 'tag')
        self.assertEqual([item['product_id'] for item in data['items']], ['ct-b'])

    def test_products_carry_image_and_flow_visitors(self):
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        items = {item['product_id']: item for item in payload['data']['items']}
        self.assertEqual(items['ct-a']['image_url'], 'https://img.alicdn.com/a.jpg')
        self.assertEqual(items['ct-a']['recommend_visitors'], 100)
        self.assertEqual(items['ct-a']['keyword_visitors'], 407)
        self.assertEqual(items['ct-a']['crowd_visitors'], 24)
        # ct-b 没有流量来源行 → 三列都应为 None，而不是 0
        self.assertIsNone(items['ct-b']['recommend_visitors'])
        self.assertIsNone(items['ct-b']['keyword_visitors'])
        self.assertIsNone(items['ct-b']['crowd_visitors'])
        # 迷你趋势是近 7 天成交金额序列
        self.assertEqual(items['ct-a']['trend'], [1000.0, 2000.0])

    def test_products_limit_is_capped_and_invalid_date_rejected(self):
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02&limit=999')
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['filters']['limit'], 30)

        bad = self.client.get('/api/core-tracking/products?start=2026-13-01')
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.get_json()['code'], 'VALIDATION_ERROR')
        bad.close()

    def test_products_reject_reversed_date_range(self):
        """start > end 不能静默返回空清单：用户会以为核心款丢了。"""
        response = self.client.get('/api/core-tracking/products?start=2026-10-05&end=2026-10-01')
        self.assertEqual(response.status_code, 422)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['code'], 'VALIDATION_ERROR')
        self.assertIn('不能晚于', payload['message'])

    def test_products_summary_uses_net_gsv_and_promotion_caliber(self):
        """汇总的投入占比与推广成本必须与单款同口径。

        投入占比分母是净成交（成交金额-退款），加购/拉新成本分母是万相台推广盘的
        加购数/新客数 —— 不能用基础盘的加购人数，否则汇总值比任何一款都低。
        """
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute("INSERT INTO product_tags (product_id, tag) VALUES ('ct-a', '核心款')")
            conn.commit()
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        summary = payload['data']['summary']
        self.assertEqual(summary['gsv'], 3000.0)
        self.assertEqual(summary['net_gsv'], 2900.0)
        # 100 花费 / 2900 净成交
        self.assertEqual(summary['expense_ratio'], 0.0345)
        # 100 花费 / 20 推广加购、/ 10 推广新客
        self.assertEqual(summary['cart_cost'], 5.0)
        self.assertEqual(summary['new_buyer_cost'], 10.0)
        self.assertEqual(summary['ad_cart_rate'], 0.04)

    def test_products_reports_truncation_when_limit_clips_items(self):
        """被截断时必须回报总数，否则用户以为清单就是全部核心款。"""
        response = self.client.get('/api/core-tracking/products?start=2026-10-01&end=2026-10-02&limit=1')
        payload = response.get_json()
        response.close()
        data = payload['data']
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['total_count'], 2)
        self.assertTrue(data['truncated'])

    def test_products_keep_zero_sales_core_products(self):
        """打了标签的核心款即使在区间内零成交也必须出现，否则取消不了标记。"""
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute("INSERT INTO product_tags (product_id, tag) VALUES ('ct-b', '核心款')")
            conn.commit()
        # ct-b 只有 10-01 的数据，这里查 10-02 单日
        response = self.client.get('/api/core-tracking/products?start=2026-10-02&end=2026-10-02')
        payload = response.get_json()
        response.close()
        data = payload['data']
        self.assertEqual(data['mode'], 'tag')
        self.assertEqual([item['product_id'] for item in data['items']], ['ct-b'])
        self.assertEqual(data['items'][0]['gsv'], 0.0)

    # ---- 逐日明细 ----

    def test_daily_metrics_match_sheet_formulas(self):
        response = self.client.get('/api/core-tracking/daily?product_id=ct-a&start=2026-10-01&end=2026-10-02')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['availability'], 'available')
        data = payload['data']
        self.assertEqual(len(data['rows']), 2)
        first = data['rows'][0]
        self.assertEqual(first['date'], '2026-10-01')
        self.assertEqual(first['day_index'], 1)
        self.assertEqual(first['ad_spend'], 40.0)          # channel=全部
        self.assertEqual(first['conversion_rate'], 0.1)
        self.assertEqual(first['cart_rate'], 0.2)
        self.assertEqual(first['average_order_value'], 100.0)
        self.assertEqual(first['uv_value'], 10.0)
        self.assertEqual(first['expense_ratio'], 0.0444)
        self.assertEqual(first['gross_margin'], 0.4)
        self.assertEqual(first['total_roi'], 5.0)
        self.assertEqual(first['direct_roi'], 4.0)
        self.assertEqual(first['ad_cart_rate'], 0.04)
        self.assertEqual(first['cart_cost'], 5.0)
        self.assertEqual(first['new_buyer_cost'], 10.0)
        self.assertEqual(data['rows'][1]['day_index'], 2)

    def test_daily_flow_columns_are_visitors_from_channel_tree(self):
        response = self.client.get('/api/core-tracking/daily?product_id=ct-a&start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        data = payload['data']
        first = data['rows'][0]
        self.assertEqual(first['recommend_visitors'], 45)
        self.assertEqual(first['keyword_visitors'], 197)
        self.assertEqual(first['crowd_visitors'], 11)
        self.assertNotIn('flow_source', data['missing_fields'])
        self.assertEqual(payload['limitations'], [])
        self.assertEqual(data['totals']['recommend_visitors'], 100)
        self.assertEqual(data['totals']['keyword_visitors'], 407)
        self.assertEqual(data['totals']['crowd_visitors'], 24)

    def test_daily_totals_are_consistent(self):
        response = self.client.get('/api/core-tracking/daily?product_id=ct-a&start=2026-10-01&end=2026-10-02')
        data = response.get_json()['data']
        response.close()
        totals = data['totals']
        self.assertEqual(totals['days'], 2)
        self.assertEqual(totals['gsv'], 3000.0)
        self.assertEqual(totals['ad_spend'], 100.0)
        self.assertEqual(totals['refund_amount'], 100.0)
        self.assertEqual(totals['visitors'], 300)
        self.assertEqual(totals['buyers'], 30)
        self.assertEqual(totals['cart_qty'], 30)
        self.assertEqual(totals['fav_users'], 6)
        self.assertEqual(totals['conversion_rate'], 0.1)
        self.assertEqual(totals['average_order_value'], 100.0)
        self.assertEqual(totals['uv_value'], 10.0)
        self.assertEqual(totals['expense_ratio'], 0.0345)
        self.assertEqual(totals['profit_rate'], 0.2)
        self.assertEqual(totals['total_roi'], 5.0)
        self.assertEqual(totals['direct_roi'], 4.0)
        self.assertEqual(totals['cart_cost'], 5.0)
        self.assertEqual(totals['new_buyer_cost'], 10.0)
        # 表尾原来这两列恒为 --：推广加购率按 clicks 加权、毛利率按 Σ毛利/Σ成交金额。
        self.assertEqual(totals['ad_cart_rate'], 0.04)
        self.assertEqual(totals['gross_margin'], 0.4)

    def test_daily_flags_gross_profit_gap(self):
        """毛利率未采集要显式进 missing_fields，页面才能提示而不是只显示 --。"""
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute("UPDATE daily_data SET gross_profit = NULL WHERE date = '2026-10-02'")
            conn.commit()
        response = self.client.get('/api/core-tracking/daily?product_id=ct-a&start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        data = payload['data']
        self.assertIn('gross_profit', data['missing_fields'])
        self.assertIsNone(data['rows'][1]['gross_margin'])
        # 有毛利的那天不受影响，合计仍按 Σ毛利/Σ成交金额 计算
        self.assertEqual(data['rows'][0]['gross_margin'], 0.4)
        self.assertEqual(data['totals']['gross_margin'], 0.1333)

    def test_daily_flags_flow_source_when_partially_missing(self):
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute("DELETE FROM sycm_item_flow_source_daily WHERE stat_date = '2026-10-02'")
            conn.commit()
        response = self.client.get('/api/core-tracking/daily?product_id=ct-a&start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        data = payload['data']
        self.assertIn('flow_source', data['missing_fields'])
        self.assertTrue(any('流量来源' in item for item in payload['limitations']))
        self.assertEqual(data['rows'][0]['recommend_visitors'], 45)
        self.assertIsNone(data['rows'][1]['recommend_visitors'])

    def test_daily_falls_back_to_daily_ad_spend_without_promotion_rows(self):
        response = self.client.get('/api/core-tracking/daily?product_id=ct-b&start=2026-10-01&end=2026-10-01')
        payload = response.get_json()
        data = payload['data']
        response.close()
        row = data['rows'][0]
        self.assertEqual(row['ad_spend'], 80.0)
        self.assertIsNone(row['total_roi'])
        self.assertIsNone(row['cart_cost'])
        self.assertIsNone(row['new_buyer_cost'])
        self.assertIsNone(row['ad_cart_rate'])

    def test_daily_requires_product_id_and_valid_dates(self):
        missing = self.client.get('/api/core-tracking/daily')
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(missing.get_json()['code'], 'VALIDATION_ERROR')
        missing.close()

        bad = self.client.get('/api/core-tracking/daily?product_id=ct-a&end=2026/10/02')
        self.assertEqual(bad.status_code, 422)
        bad.close()

    def test_daily_unknown_product_returns_no_data(self):
        response = self.client.get('/api/core-tracking/daily?product_id=not-exist')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['availability'], 'no-data')
        self.assertEqual(payload['data']['rows'], [])
        self.assertIn('products', payload['data']['missing_inputs'])

    # ---- 选款候选 ----

    def test_candidates_list_every_shop_product_with_image(self):
        """候选不受「核心款」标签限制：没打标签的商品也要能选。"""
        response = self.client.get('/api/core-tracking/candidates?start=2026-10-01&end=2026-10-02')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['availability'], 'available')
        items = payload['data']['items']
        self.assertEqual([item['product_id'] for item in items], ['ct-a', 'ct-b'])
        self.assertEqual(items[0]['image_url'], 'https://img.alicdn.com/a.jpg')
        self.assertIsNone(items[1]['image_url'])
        self.assertEqual(items[0]['gsv'], 3000.0)
        self.assertEqual(items[0]['visitors'], 300)
        self.assertFalse(items[0]['is_core'])
        self.assertEqual(payload['filters']['q'], '')

    def test_candidates_mark_core_tagged_products(self):
        tag = self.client.post('/api/products/batch-tags',
                               json={'product_ids': ['ct-b'], 'tag': '核心款'})
        tag.close()
        response = self.client.get('/api/core-tracking/candidates?start=2026-10-01&end=2026-10-02')
        payload = response.get_json()
        response.close()
        by_id = {item['product_id']: item for item in payload['data']['items']}
        self.assertTrue(by_id['ct-b']['is_core'])
        self.assertFalse(by_id['ct-a']['is_core'])

    def test_candidates_support_keyword_search_and_limit(self):
        by_title = self.client.get('/api/core-tracking/candidates?q=核心款B')
        payload = by_title.get_json()
        by_title.close()
        self.assertEqual([item['product_id'] for item in payload['data']['items']], ['ct-b'])
        self.assertEqual(payload['filters']['q'], '核心款B')

        by_id = self.client.get('/api/core-tracking/candidates?q=ct-a')
        payload = by_id.get_json()
        by_id.close()
        self.assertEqual([item['product_id'] for item in payload['data']['items']], ['ct-a'])

        limited = self.client.get('/api/core-tracking/candidates?limit=1')
        payload = limited.get_json()
        limited.close()
        self.assertEqual(len(payload['data']['items']), 1)

        empty = self.client.get('/api/core-tracking/candidates?q=不存在的商品')
        payload = empty.get_json()
        empty.close()
        self.assertEqual(payload['availability'], 'no-data')
        self.assertEqual(payload['data']['items'], [])
        self.assertTrue(payload['limitations'])

    def test_candidates_reject_invalid_date_and_limit(self):
        bad_date = self.client.get('/api/core-tracking/candidates?start=2026-13-01')
        self.assertEqual(bad_date.status_code, 422)
        self.assertEqual(bad_date.get_json()['code'], 'VALIDATION_ERROR')
        bad_date.close()

        bad_limit = self.client.get('/api/core-tracking/candidates?limit=abc')
        self.assertEqual(bad_limit.status_code, 422)
        bad_limit.close()


if __name__ == '__main__':
    unittest.main()


