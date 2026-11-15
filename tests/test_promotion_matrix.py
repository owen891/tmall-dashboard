"""推广矩阵（/promotion-matrix）的口径测试。

钉住这个页面唯一关心的事：**新老品在各渠道投得怎么样，哪个单品该放大、哪个该收**。
所以测试只覆盖 5 条判定链：

- 新老品按 list_date 60 天切分（与新品看板同口径）；
- 商品×渠道事实 = 创意明细 + 计划 1:1 归因，同一渠道不重复计数；
- 基准 ROI 由本页同一份事实自算（不借别的页面的渠道 ROI）；
- 小基数保护优先于倍数比较（花费 < 100 或成交 < 500 不出结论）；
- 覆盖率把「多商品计划未归因」显式暴露，而不是让明细冒充全量。
"""
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class PromotionMatrixTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='tmall-dashboard-promotion-matrix-')
        from app import create_app
        from db import get_db, get_shop_id
        from services.promotion_matrix_service import promotion_matrix_service

        self.service = promotion_matrix_service
        self.path = os.path.join(self.temp_dir.name, 'dashboard.db')
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.path})
        self.client = self.app.test_client()
        with self.app.app_context():
            shop_id = get_shop_id()
        with get_db(self.path) as conn:
            conn.executescript(f'''
                INSERT INTO products (product_id, title, image_url, list_date, shop_label) VALUES
                    ('pnew', '演示新品凉感袜', 'https://cdn.example.com/pnew.jpg', '2026-04-10', '标品袜子'),
                    ('pold', '演示老品纯棉袜', '', '2025-06-01', '标品袜子');

                -- 商品 × 渠道明细（创意口径）：关键词 / 人群 / 店铺直达
                INSERT INTO promotion_creative_daily
                    (shop_id, date, channel, creative_id, product_id, ad_spend,
                     attributed_payment_amount, impressions, clicks, payment_buyers,
                     cart_adds, new_buyers, direct_payment_amount)
                VALUES
                    ('{shop_id}', '2026-04-05', '关键词推广', 'cr1', 'pnew', 200, 1000, 1000, 100, 10, 20, 8, 300),
                    ('{shop_id}', '2026-04-06', '关键词推广', 'cr2', 'pold', 300,  300,  900,  30,  3,  6, 1, 100),
                    ('{shop_id}', '2026-04-07', '人群推广',   'cr3', 'pold', 100,  300,  500,  20,  2,  4, 1,  50),
                    -- 未登记在 products 里的商品 → stage=unknown，且花费 < 100 → 不判定
                    ('{shop_id}', '2026-04-08', '店铺直达',   'cr4', 'psmall', 50, 200, 300, 10, 1, 2, 0,  20);

                -- 计划粒度事实：一个 1:1 全站计划（应补全），一个多商品计划（不得摊到单品）
                INSERT INTO promotion_daily_facts
                    (date, channel, campaign_id, campaign_name, grain,
                     ad_spend, attributed_payment_amount, impressions, clicks, payment_buyers)
                VALUES
                    ('2026-04-09', '货品全站推广', 'c_full',  '全站_单商品_控成本', 'campaign', 400, 1600, 2000, 200, 20),
                    ('2026-04-09', '货品全站推广', 'c_multi', '全站_多商品_控成本', 'campaign', 1000, 5000, 8000, 800, 80);

                INSERT INTO promotion_campaign_items
                    (shop_id, campaign_id, product_id, campaign_name, product_name, image_url, channel)
                VALUES
                    ('{shop_id}', 'c_full', 'pnew', '全站_单商品_控成本', '演示新品凉感袜', '', '货品全站推广'),
                    ('{shop_id}', 'c_multi', 'pnew', '全站_多商品_控成本', '演示新品凉感袜', '', '货品全站推广'),
                    ('{shop_id}', 'c_multi', 'pold', '全站_多商品_控成本', '演示老品纯棉袜', '', '货品全站推广');

                -- 账单口径分母（商品粒度合计）
                INSERT INTO promotion_daily_facts
                    (date, channel, product_id, grain, ad_spend, attributed_payment_amount)
                VALUES
                    ('2026-04-05', '全部', 'pnew', 'product', 700, 3200),
                    ('2026-04-06', '全部', 'pold', 'product', 500,  900);

                -- 链接销售（费比分母）
                INSERT INTO daily_data (shop_id, product_id, date, payment_amount, refund_amount) VALUES
                    ('{shop_id}', 'pnew', '2026-04-05', 4000, 400),
                    ('{shop_id}', 'pold', '2026-04-06', 1000,   0);
            ''')
            conn.commit()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _matrix(self, start='2026-04-01', end='2026-04-30'):
        with self.app.app_context():
            return self.service.matrix(start, end)

    def _products(self, payload):
        return {row['product_id']: row for row in payload['products']}

    def _channels(self, payload):
        return {row['channel']: row for row in payload['channels']}

    def _groups(self, payload):
        return {row['key']: row for row in payload['groups']}

    def test_new_and_old_products_split_on_the_60_day_window(self):
        payload = self._matrix()
        self.assertEqual(payload['availability'], 'available')
        # 2026-04-30 往前 60 天 = 2026-03-01，与新品看板同口径
        self.assertEqual(payload['window']['window_days'], 60)
        self.assertEqual(payload['window']['new_cutoff'], '2026-03-01')

        products = self._products(payload)
        self.assertEqual(products['pnew']['stage'], 'new')
        self.assertEqual(products['pnew']['stage_label'], '新品')
        self.assertEqual(products['pold']['stage'], 'old')
        self.assertEqual(products['psmall']['stage'], 'unknown')

        groups = self._groups(payload)
        self.assertEqual(groups['new']['product_count'], 1)
        self.assertEqual(groups['old']['product_count'], 1)
        self.assertEqual(groups['unknown']['product_count'], 1)
        self.assertEqual([group['key'] for group in payload['groups']], ['new', 'old', 'unknown'])

    def test_verdict_compares_roi_with_same_channel_baseline(self):
        products = self._products(self._matrix())
        # pnew: 600 花费 / 2600 成交 → ROI 4.33，基准 3.53 → 1.23 倍
        self.assertEqual(products['pnew']['verdict'], 'scale')
        self.assertIn('1.23 倍', products['pnew']['verdict_reason'])
        # pold: 400 / 600 → ROI 1.50，基准 2.70 → 0.56 倍
        self.assertEqual(products['pold']['verdict'], 'optimize')
        self.assertIn('0.56 倍', products['pold']['verdict_reason'])
        # psmall: 花费 50 < 100，小基数保护优先，不给倍数结论
        self.assertEqual(products['psmall']['verdict'], 'insufficient')
        self.assertEqual(products['psmall']['verdict_reason'], '样本不足，暂不判定')
        self.assertEqual(
            self._matrix()['totals']['verdict_counts'],
            {'scale': 1, 'steady': 0, 'optimize': 1, 'insufficient': 1},
        )

    def test_attribution_fills_uncovered_channels_without_double_counting(self):
        payload = self._matrix()
        channels = self._channels(payload)
        # 全站只含 1:1 计划的 400；多商品计划的 1000 不得摊到单品
        self.assertAlmostEqual(channels['全站']['ad_spend'], 400.0, places=6)
        self.assertAlmostEqual(channels['全站']['attributed_payment'], 1600.0, places=6)
        self.assertAlmostEqual(channels['关键词']['ad_spend'], 500.0, places=6)
        self.assertAlmostEqual(channels['人群']['ad_spend'], 100.0, places=6)
        self.assertAlmostEqual(channels['其他']['ad_spend'], 50.0, places=6)

        # 基准 ROI 由本页事实自算：成交 / 花费
        self.assertAlmostEqual(payload['baseline']['全站'], 4.0, places=6)
        self.assertAlmostEqual(payload['baseline']['关键词'], 2.6, places=6)
        self.assertAlmostEqual(payload['baseline']['人群'], 3.0, places=6)
        self.assertAlmostEqual(payload['baseline']['其他'], 4.0, places=6)

        # 单品合计 = 创意明细 + 补全，没有重复计入
        products = self._products(payload)
        self.assertAlmostEqual(products['pnew']['ad_spend'], 600.0, places=6)
        self.assertAlmostEqual(products['pnew']['attributed_payment'], 2600.0, places=6)
        self.assertEqual([row['channel'] for row in products['pnew']['channels']], ['全站', '关键词'])

    def test_coverage_exposes_unattributed_share_against_bill_totals(self):
        coverage = self._matrix()['coverage']
        self.assertAlmostEqual(coverage['bill_spend'], 1200.0, places=2)
        self.assertAlmostEqual(coverage['covered_spend'], 1050.0, places=2)
        self.assertAlmostEqual(coverage['spend_coverage'], 0.875, places=4)
        self.assertAlmostEqual(coverage['payment_coverage'], 0.8293, places=4)
        self.assertAlmostEqual(coverage['unattributed_spend'], 150.0, places=2)

        groups = self._groups(self._matrix())
        # 费比分母用同批商品的链接净销售额（pnew 4000-400）
        self.assertAlmostEqual(groups['new']['totals']['link_net_sales'], 3600.0, places=6)
        self.assertAlmostEqual(groups['new']['totals']['expense_ratio'], 0.166667, places=6)
        self.assertAlmostEqual(groups['old']['totals']['expense_ratio'], 0.4, places=6)
        self.assertIsNone(groups['unknown']['totals']['expense_ratio'])

    def test_period_without_product_facts_reports_no_data(self):
        payload = self._matrix('2025-01-01', '2025-01-31')
        self.assertEqual(payload['availability'], 'no-data')
        self.assertEqual(payload['products'], [])
        self.assertEqual(payload['groups'], [])
        self.assertEqual(payload['limitations'][0], '当前范围没有可归因到商品的推广花费')

    def test_api_rejects_invalid_period(self):
        missing = self.client.get('/api/promotion/matrix?start=2026-04-01')
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(missing.get_json()['code'], 'VALIDATION_ERROR')

        invalid = self.client.get('/api/promotion/matrix?start=2026-04-31&end=2026-05-01')
        self.assertEqual(invalid.status_code, 422)

        reversed_period = self.client.get('/api/promotion/matrix?start=2026-05-01&end=2026-04-01')
        self.assertEqual(reversed_period.status_code, 422)

    def test_api_marks_partial_evidence_when_coverage_is_below_full(self):
        response = self.client.get('/api/promotion/matrix?start=2026-04-01&end=2026-04-30')
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['availability'], 'available')
        # 覆盖率 0.875 < 0.95 → 页面必须标 partial，不能装作全量
        self.assertEqual(body['evidence_level'], 'partial')
        self.assertEqual(body['data']['totals']['product_count'], 3)
        self.assertEqual(
            {(row['product_id'], row['stage']) for row in body['data']['products']},
            {('pnew', 'new'), ('pold', 'old'), ('psmall', 'unknown')},
        )


if __name__ == '__main__':
    unittest.main()
