import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ProductDetailDrillContractTests(unittest.TestCase):
    def read(self, relative_path):
        with open(os.path.join(ROOT, relative_path), encoding='utf-8') as handle:
            return handle.read()

    def test_runtime_math_matches_detail_api_formulas(self):
        result = subprocess.run(
            ['node', os.path.join(ROOT, 'tests/frontend/product_detail_drill_runtime.cjs'), '--root', ROOT],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('OK 9 drilldown contracts', result.stdout)

    def test_live_reads_nested_daily_trend_and_period_buttons(self):
        live = self.read('frontend/ui_demo/assets/product-detail-live.js')
        self.assertIn("detailPayload?.data?.daily_trend", live)
        self.assertNotIn('detailPayload && detailPayload.daily_trend', live)
        self.assertIn("[data-drill-period] [data-period]", live)
        self.assertIn('Drill.metricValue', live)
        self.assertIn('Drill.aggregate', live)
        self.assertIn('Drill.summarize', live)
        self.assertIn("operating_profit: '利润(支付预估)'", live)

    def test_modal_has_single_empty_state_and_no_min_width_scroll(self):
        page = self.read('frontend/ui_demo/pages/product-detail.html')
        self.assertIn('data-drill-empty', page)
        self.assertIn('data-drill-context', page)
        self.assertIn('role="tab"', page)
        self.assertIn('.drill-modal__table{width:100%;min-width:0;', page)
        self.assertIn('.drill-modal__stats[hidden]', page)
        self.assertIn('data-table-controls="false"', page)
        self.assertIn('echarts-custom.min.js', page)
        self.assertLess(page.index('product-detail-drill.js'), page.index('product-detail-live.js'))

    def test_table_controls_honour_embedded_table_opt_out(self):
        controls = self.read('frontend/ui_demo/assets/table-controls.js')
        self.assertIn("if (table.dataset.tableControls === 'false') return false;", controls)


if __name__ == '__main__':
    unittest.main()
