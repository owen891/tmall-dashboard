"""商品×计划关系视图的只读契约。"""
import os
import tempfile
import unittest

from app import create_app
from db import get_db


class PromotionRelationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='promotion-relations-')
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.temp_dir.name, 'dashboard.db'),
        })
        self.client = self.app.test_client()
        with self.app.app_context():
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO products (product_id, title, shop_label) "
                    "VALUES ('p1', '商品一', '品类A')"
                )
                conn.execute(
                    "INSERT INTO promotion_campaign_items "
                    "(shop_id, campaign_id, product_id, campaign_name, product_name, channel) "
                    "VALUES ('default', 'c1', 'p1', '计划一', '商品一', '搜索推广')"
                )
                conn.execute(
                    "INSERT INTO promotion_daily_facts "
                    "(shop_id, date, channel, campaign_id, unit_id, product_id, grain, "
                    " campaign_name, ad_spend, attributed_payment_amount, impressions, "
                    " clicks, payment_buyers, source_batch_id) "
                    "VALUES ('default', '2026-11-14', '搜索推广', 'c1', '', '', 'campaign', "
                    " '计划一', 10, 20, 100, 5, 1, 'seed')"
                )
                conn.commit()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_relation_pairs_return_product_campaign_metrics(self):
        response = self.client.get(
            '/api/promotion/relations?start=2026-11-14&end=2026-11-14')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['total'], 1)
        row = data['rows'][0]
        self.assertEqual(row['product_id'], 'p1')
        self.assertEqual(row['campaign_id'], 'c1')
        self.assertEqual(row['ad_spend'], 10.0)
        self.assertEqual(row['attributed_payment_amount'], 20.0)
        self.assertAlmostEqual(row['roi'], 2.0, places=6)
        self.assertEqual(data['summary']['roi'], 2.0)

    def test_relation_search_and_category_filter(self):
        matched = self.client.get(
            '/api/promotion/relations?start=2026-11-14&end=2026-11-14'
            '&search=%E8%AE%A1%E5%88%92%E4%B8%80')
        self.assertEqual(matched.status_code, 200)
        self.assertEqual(matched.get_json()['data']['total'], 1)

        missed = self.client.get(
            '/api/promotion/relations?start=2026-11-14&end=2026-11-14'
            '&search=%E4%B8%8D%E5%AD%98%E5%9C%A8')
        self.assertEqual(missed.status_code, 200)
        self.assertEqual(missed.get_json()['data']['total'], 0)

        category = self.client.get(
            '/api/promotion/relations?start=2026-11-14&end=2026-11-14'
            '&category_mode=%E5%93%81%E7%B1%BBA')
        self.assertEqual(category.status_code, 200)
        self.assertEqual(category.get_json()['data']['total'], 1)

    def test_multi_product_campaign_summary_is_deduped_by_campaign(self):
        with self.app.app_context():
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO products (product_id, title, shop_label) "
                    "VALUES ('p2', '商品二', '品类A')"
                )
                conn.execute(
                    "INSERT INTO promotion_campaign_items "
                    "(shop_id, campaign_id, product_id, campaign_name, product_name, channel) "
                    "VALUES ('default', 'c1', 'p2', '计划一', '商品二', '搜索推广')"
                )
                conn.commit()
        response = self.client.get(
            '/api/promotion/relations?start=2026-11-14&end=2026-11-14')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['total'], 2)
        self.assertTrue(all(row['ad_spend'] == 10.0 for row in data['rows']))
        self.assertTrue(all(row['campaign_product_count'] == 2 for row in data['rows']))
        # 计划花费在两个商品行重复展示，但合计必须按计划去重，不能变成 20。
        self.assertEqual(data['summary']['ad_spend'], 10.0)
        self.assertEqual(data['summary']['attributed_payment_amount'], 20.0)

    def test_relation_requires_date_range(self):
        response = self.client.get('/api/promotion/relations?start=2026-11-14')
        self.assertEqual(response.status_code, 422)


if __name__ == '__main__':
    unittest.main()
