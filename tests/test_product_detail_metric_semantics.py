import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class ProductDetailMetricSemanticsTests(unittest.TestCase):
    def read(self, relative_path):
        with open(os.path.join(PROJECT_ROOT, relative_path), encoding='utf-8') as handle:
            return handle.read()

    def test_cost_structure_exposes_net_sales_for_the_profit_formula(self):
        from app import create_app
        from db import get_db
        with tempfile.TemporaryDirectory(prefix='tmall-dashboard-cost-formula-') as temp:
            path = os.path.join(temp, 'dashboard.db')
            app = create_app({'TESTING': True, 'DATABASE_PATH': path})
            client = app.test_client()
            with get_db(path) as conn:
                conn.execute("INSERT INTO products (product_id,title) VALUES ('cost-a','成本商品')")
                conn.execute(
                    """INSERT INTO daily_data
                       (product_id,date,payment_amount,refund_amount,ipv,buyers,ad_spend,
                        product_cost,sales_cost,custom_cost,logistics_cost,other_cost,
                        platform_fee,after_sales_loss,operating_profit)
                       VALUES ('cost-a','2026-11-01',100,10,50,5,9,20,10,30,5,0,3,4,22)"""
                )
                conn.commit()
            response = client.get('/api/products/cost-a/detail')
            self.assertEqual(response.status_code, 200)
            data = response.get_json()['data']
            response.close()
            structure = data['summary']['cost_structure']
            self.assertEqual(structure['net_sales'], 90.0)
            self.assertEqual(structure['operating_profit'], 22.0)

    def test_cost_structure_uses_five_buckets_and_separates_reference_buckets(self):
        live = self.read('frontend/ui_demo/assets/product-detail-live.js')
        self.assertIn('净销售额 ${money(netSales)}', live)
        self.assertIn('参考（不重复计入）', live)
        self.assertIn('源表取整差额', live)
        self.assertIn('平台花费', live)
        self.assertIn('售后损耗', live)
        self.assertIn('推广花费(账单)', live)

    def test_search_status_is_partial_when_click_rate_is_missing(self):
        live = self.read('frontend/ui_demo/assets/product-detail-live.js')
        self.assertIn('presentSearchFields', live)
        self.assertIn("missingSearchFields.length ? 'partial' : 'available'", live)
        self.assertIn('缺少：${missingSearchFields.join', live)

    def test_evidence_level_is_scoped_to_daily_facts(self):
        live = self.read('frontend/ui_demo/assets/product-detail-live.js')
        self.assertIn('日度事实证据等级', live)
        self.assertIn('页面其他主题', live)
        self.assertIn('本等级不覆盖这些主题', live)

    def test_promotion_metrics_are_labelled_as_plan_scope(self):
        page = self.read('frontend/ui_demo/pages/product-detail.html')
        live = self.read('frontend/ui_demo/assets/product-detail-live.js')
        for marker in ('计划整体花费', '计划整体成交', '计划整体 ROI', '计划整体点击转化率', 'data-product-promotion-scope'):
            self.assertIn(marker, page)
        self.assertIn('以上为计划整体口径', live)
        self.assertIn('本商品账单推广花费', live)


if __name__ == '__main__':
    unittest.main()
