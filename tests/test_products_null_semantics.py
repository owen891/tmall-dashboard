"""零值语义契约：未采集的字段必须是 NULL，真值 0 必须保留 0。

2026-10-19 零值审计（data/dashboard.db 全表扫描）的回归护栏：
- `monthly_data` / `daily_data` 里有一批列从来没有出现过非零值（采集链路没落库），
  它们以前被 `COALESCE(..., 0)` 伪造成"真实的 0"，在商品列表和导出里显示成 `0.00%` / `¥0`。
- 列表接口（`api/products_legacy_api.py`）与导出（`api/data_legacy_api.py`）必须同口径：
  未采集 → NULL（前端渲染 `--`）；分母为 0 的比率 → NULL；真值 0 → 保留 0。
"""

import os
import sys
import unittest
from io import BytesIO

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class ProductNullSemanticsTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from app import create_app
        from db import get_db

        self.tmp = tempfile.TemporaryDirectory(prefix='tmall-null-semantics-')
        self.db = os.path.join(self.tmp.name, 'dashboard.db')
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.db})
        self.client = self.app.test_client()
        with get_db(self.db) as c:
            c.execute('INSERT INTO products (product_id,title,status) VALUES (?,?,?)',
                      ('p-zero', 'Zero', 'active'))
            # 只写入确有数据的列；未采集的列保持 NULL（真实采集链路的形态）。
            c.execute('''INSERT INTO monthly_data
                (product_id, month, payment_amount, refund_amount, ad_spend, visitors, buyers)
                VALUES (?,?,?,?,?,?,?)''',
                      ('p-zero', '2026-04', 1000.0, 100.0, 200.0, 500, 50))
            c.commit()

    def tearDown(self):
        self.tmp.cleanup()

    def _row(self):
        response = self.client.get('/api/products?dim=monthly&period=2026-04')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(len(payload['data']['rows']), 1)
        return payload['data']['rows'][0]

    def test_uncollected_monthly_metrics_stay_null(self):
        """monthly_data 里从未有非零值的列不能被 COALESCE 成 0。"""
        row = self._row()
        for key in ('repurchase_rate', 'cross_sell_qty', 'cross_sell_rate',
                    'guide_potential_ratio', 'paid_ipv', 'organic_ipv',
                    'search_ipv', 'recommend_ipv', 'click_rate', 'industry_ctr',
                    'new_buyers', 'new_buyer_ratio'):
            self.assertIsNone(row.get(key), f'{key} 应为 NULL（未采集），实际 {row.get(key)!r}')

    def test_paid_detail_metrics_stay_null_without_rows(self):
        """paid_detail 是 0 行时，其指标必须"不可得"而不是 0。"""
        row = self._row()
        for key in ('impressions', 'clicks', 'ctr', 'cpc', 'cart_cost', 'cost'):
            self.assertIsNone(row.get(key), f'{key} 应为 NULL（paid_detail 无行），实际 {row.get(key)!r}')

    def test_ratio_with_zero_denominator_is_null(self):
        """分母为 0 时比率无定义：不能返回 0。"""
        from db import get_db
        with get_db(self.db) as c:
            c.execute("UPDATE monthly_data SET payment_amount = 0, refund_amount = 0 WHERE product_id = 'p-zero'")
            c.commit()
        row = self._row()
        self.assertIsNone(row.get('refund_rate'))
        self.assertIsNone(row.get('expense_ratio'))

    def test_real_zero_metrics_are_preserved(self):
        """确有数据的列，真值 0 必须保留 0（不能被一刀切变成 NULL）。"""
        from db import get_db
        with get_db(self.db) as c:
            c.execute('''UPDATE monthly_data
                SET ad_spend = 0, visitors = 0, buyers = 0, payment_amount = 0, refund_amount = 0
                WHERE product_id = 'p-zero' ''')
            c.commit()
        row = self._row()
        self.assertEqual(row.get('ad_spend'), 0)
        self.assertEqual(row.get('visitors'), 0)
        self.assertEqual(row.get('buyers'), 0)

    def test_export_matches_list_null_semantics(self):
        """导出必须与列表同口径：未采集列为空单元格，不是 0。"""
        from openpyxl import load_workbook
        columns = ['product_id', 'repurchase_rate', 'cross_sell_qty',
                   'paid_ipv', 'organic_ipv', 'impressions', 'ctr', 'ad_spend']
        response = self.client.post('/api/export', json={
            'dim': 'monthly', 'period': '2026-04', 'columns': columns,
        })
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.data)).active
        # 表头是中文标签，按请求列顺序与数据列一一对应。
        row = next(sheet.iter_rows(min_row=2, max_row=2, values_only=True))
        values = dict(zip(columns, row))
        for key in ('repurchase_rate', 'cross_sell_qty', 'paid_ipv', 'organic_ipv',
                    'impressions', 'ctr'):
            self.assertIsNone(values.get(key), f'导出 {key} 应为空（未采集），实际 {values.get(key)!r}')
        self.assertEqual(values.get('ad_spend'), 200.0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
