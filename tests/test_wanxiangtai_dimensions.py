"""万相台关键词/人群/地域维度事实的解析与导入契约。"""
import os
import tempfile
import unittest

from app import create_app
from db import get_db
from services.wanxiangtai_service import WanxiangtaiService


BASE_ROW = {
    'date': '2026-11-14',
    'charge': 12.5,
    'adPv': 100,
    'click': 10,
    'alipayInshopAmt': 30,
    'alipayInshopNum': 2,
    'campaignId': 'campaign-1',
    'adgroupId': 'unit-1',
    'promotionId': 'product-1',
}


class WanxiangtaiDimensionParseTests(unittest.TestCase):
    def test_keyword_report_preserves_bidword_identity(self):
        row = dict(BASE_ROW, bidwordId='word-1', bidwordName='测试关键词')
        parsed = WanxiangtaiService.parse_report_payload(
            {'data': {'list': [row]}}, 'bidword', 'day', '2026-11-14', '2026-11-14')

        self.assertEqual(parsed['facts'], [])
        self.assertEqual(len(parsed['keywords']), 1)
        keyword = parsed['keywords'][0]
        self.assertEqual(keyword['bidword_id'], 'word-1')
        self.assertEqual(keyword['bidword_name'], '测试关键词')
        self.assertEqual(keyword['campaign_id'], 'campaign-1')
        self.assertEqual(keyword['unit_id'], 'unit-1')
        self.assertEqual(keyword['product_id'], 'product-1')
        self.assertEqual(keyword['ad_spend'], 12.5)
        self.assertEqual(keyword['attributed_payment_amount'], 30.0)
        self.assertEqual(keyword['impressions'], 100)

    def test_crowd_report_preserves_crowd_identity(self):
        row = dict(BASE_ROW, crowdId='crowd-1', crowdName='测试人群')
        parsed = WanxiangtaiService.parse_report_payload(
            {'data': {'list': [row]}}, 'crowd', 'day', '2026-11-14', '2026-11-14')

        self.assertEqual(parsed['facts'], [])
        self.assertEqual(len(parsed['crowds']), 1)
        crowd = parsed['crowds'][0]
        self.assertEqual(crowd['crowd_id'], 'crowd-1')
        self.assertEqual(crowd['crowd_name'], '测试人群')
        self.assertEqual(crowd['campaign_id'], 'campaign-1')
        self.assertEqual(crowd['ad_spend'], 12.5)

    def test_area_report_preserves_province_and_skips_summary_row(self):
        rows = [
            dict(BASE_ROW, province='浙江'),
            dict(BASE_ROW, province='合计'),
        ]
        parsed = WanxiangtaiService.parse_report_payload(
            {'data': {'list': rows}}, 'area', 'day', '2026-11-14', '2026-11-14')

        self.assertEqual(parsed['facts'], [])
        self.assertEqual(len(parsed['areas']), 1)
        area = parsed['areas'][0]
        self.assertEqual(area['province'], '浙江')
        self.assertEqual(area['ad_spend'], 12.5)

    def test_dimension_row_without_identity_is_dropped(self):
        parsed = WanxiangtaiService.parse_report_payload(
            {'data': {'list': [dict(BASE_ROW)]}}, 'bidword', 'day',
            '2026-11-14', '2026-11-14')
        self.assertEqual(parsed['keywords'], [])


class WanxiangtaiDimensionImportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='wanxiangtai-dimension-')
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.temp_dir.name, 'dashboard.db'),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _import(self, report_type, row):
        return self.client.post('/api/wanxiangtai/import', json={
            'payload': {'data': {'list': [row]}},
            'report_type': report_type,
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })

    def test_dimension_imports_land_in_own_tables_and_never_main_facts(self):
        cases = [
            ('bidword', dict(BASE_ROW, bidwordId='word-1', bidwordName='测试关键词'),
             'promotion_keyword_daily'),
            ('crowd', dict(BASE_ROW, crowdId='crowd-1', crowdName='测试人群'),
             'promotion_crowd_daily'),
            ('area', dict(BASE_ROW, province='浙江'), 'promotion_area_daily'),
        ]
        for report_type, row, table in cases:
            with self.subTest(report_type=report_type):
                response = self._import(report_type, row)
                self.assertEqual(response.status_code, 201, response.get_json())
                body = response.get_json()['data']
                self.assertEqual(body['target'], table)
                self.assertEqual(body['inserted'], 1)
                self.assertEqual(body['total_rows'], 1)

        with self.app.app_context():
            with get_db() as conn:
                self.assertEqual(conn.execute(
                    'SELECT COUNT(*) FROM promotion_daily_facts').fetchone()[0], 0)
                self.assertEqual(tuple(conn.execute(
                    'SELECT bidword_id, bidword_name, ad_spend FROM promotion_keyword_daily'
                ).fetchone()), ('word-1', '测试关键词', 12.5))
                self.assertEqual(tuple(conn.execute(
                    'SELECT crowd_id, crowd_name, ad_spend FROM promotion_crowd_daily'
                ).fetchone()), ('crowd-1', '测试人群', 12.5))
                self.assertEqual(tuple(conn.execute(
                    'SELECT province, ad_spend FROM promotion_area_daily'
                ).fetchone()), ('浙江', 12.5))

    def test_reimport_updates_same_dimension_row_without_duplicate(self):
        row = dict(BASE_ROW, bidwordId='word-1', bidwordName='旧名称')
        first = self._import('bidword', row)
        self.assertEqual(first.status_code, 201, first.get_json())

        row['charge'] = 20
        row['bidwordName'] = '新名称'
        second = self._import('bidword', row)
        self.assertEqual(second.status_code, 201, second.get_json())
        self.assertEqual(second.get_json()['data']['inserted'], 1)

        with self.app.app_context():
            with get_db() as conn:
                count = conn.execute(
                    'SELECT COUNT(*) FROM promotion_keyword_daily').fetchone()[0]
                row_data = tuple(conn.execute(
                    'SELECT bidword_name, ad_spend FROM promotion_keyword_daily'
                ).fetchone())
        self.assertEqual(count, 1)
        self.assertEqual(row_data, ('新名称', 20.0))

    def test_dimension_import_allows_missing_impressions(self):
        row = dict(BASE_ROW, bidwordId='word-no-pv', bidwordName='无展现词')
        row.pop('adPv', None)
        response = self._import('bidword', row)
        self.assertEqual(response.status_code, 201, response.get_json())
        with self.app.app_context():
            with get_db() as conn:
                value = conn.execute(
                    'SELECT impressions FROM promotion_keyword_daily'
                ).fetchone()[0]
        self.assertIsNone(value)

    def test_preview_exposes_dimension_rows(self):
        row = dict(BASE_ROW, bidwordId='word-1', bidwordName='测试关键词')
        response = self.client.post('/api/wanxiangtai/preview', json={
            'payload': {'data': {'list': [row]}},
            'report_type': 'bidword',
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })
        self.assertEqual(response.status_code, 200)
        body = response.get_json()['data']
        self.assertEqual(body['row_count'], 1)
        self.assertEqual(body['rows'][0]['bidword_id'], 'word-1')


if __name__ == '__main__':
    unittest.main()

class WanxiangtaiDimensionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='wanxiangtai-dimension-api-')
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.temp_dir.name, 'dashboard.db'),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_dimension_api_returns_rows_and_summary(self):
        rows = [
            dict(BASE_ROW, bidwordId='word-1', bidwordName='词一', charge=10),
            dict(BASE_ROW, bidwordId='word-2', bidwordName='词二', charge=20,
                 alipayInshopAmt=40),
        ]
        response = self.client.post('/api/wanxiangtai/import', json={
            'payload': {'data': {'list': rows}},
            'report_type': 'bidword',
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })
        self.assertEqual(response.status_code, 201, response.get_json())

        response = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&sort=ad_spend&order=desc')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['dimension'], 'keyword')
        self.assertEqual(data['total'], 2)
        self.assertEqual([row['dimension_id'] for row in data['rows']], ['word-2', 'word-1'])
        self.assertEqual(data['summary']['ad_spend'], 30.0)
        self.assertEqual(data['summary']['attributed_payment_amount'], 70.0)
        self.assertAlmostEqual(data['summary']['roi'], 70.0 / 30.0, places=6)

        page_two = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&page=2&page_size=1'
            '&sort=ad_spend&order=desc')
        self.assertEqual(page_two.status_code, 200)
        page_data = page_two.get_json()['data']
        self.assertEqual(page_data['total'], 2)
        self.assertEqual(len(page_data['rows']), 1)
        self.assertEqual(page_data['rows'][0]['dimension_id'], 'word-1')

        roi_sorted = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&sort=roi&order=desc')
        self.assertEqual(roi_sorted.status_code, 200)
        roi_rows = roi_sorted.get_json()['data']['rows']
        self.assertEqual(roi_rows[0]['dimension_id'], 'word-1')
        self.assertAlmostEqual(roi_rows[0]['roi'], 3.0, places=6)

    def test_category_filter_applies_to_keyword_rows(self):
        row = dict(BASE_ROW, bidwordId='word-1', bidwordName='品类词')
        response = self.client.post('/api/wanxiangtai/import', json={
            'payload': {'data': {'list': [row]}},
            'report_type': 'bidword',
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        with self.app.app_context():
            from db import get_db
            with get_db() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO products (product_id, title, shop_label) "
                    "VALUES ('product-1', '测试商品', '品类A')"
                )
                conn.commit()

        matched = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&category_mode=%E5%93%81%E7%B1%BBA')
        self.assertEqual(matched.status_code, 200)
        self.assertEqual(matched.get_json()['data']['total'], 1)

        missed = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&category_mode=%E5%93%81%E7%B1%BBB')
        self.assertEqual(missed.status_code, 200)
        self.assertEqual(missed.get_json()['data']['total'], 0)

    def test_unit_dimension_reads_existing_unit_grain(self):
        row = dict(BASE_ROW, adgroupId='unit-1', campaignId='campaign-1',
                   promotionId='product-1')
        response = self.client.post('/api/wanxiangtai/import', json={
            'payload': {'data': {'list': [row]}},
            'report_type': 'unit',
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        response = self.client.get(
            '/api/promotion/dimensions?dimension=unit'
            '&start=2026-11-14&end=2026-11-14')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['rows'][0]['dimension_id'], 'unit-1')

    def test_dimension_api_rejects_bad_pagination(self):
        response = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&page=abc')
        self.assertEqual(response.status_code, 422)
        self.assertIn('page', response.get_json()['message'])

    def test_dimension_api_rejects_unknown_dimension(self):
        response = self.client.get(
            '/api/promotion/dimensions?dimension=unknown'
            '&start=2026-11-14&end=2026-11-14')
        self.assertEqual(response.status_code, 422)
        self.assertIn('不支持的维度', response.get_json()['message'])

    def test_dimension_api_zero_only_and_search(self):
        rows = [
            dict(BASE_ROW, bidwordId='word-1', bidwordName='有成交词',
                 charge=10, alipayInshopAmt=20),
            dict(BASE_ROW, bidwordId='word-2', bidwordName='零成交词',
                 charge=20, alipayInshopAmt=0),
        ]
        response = self.client.post('/api/wanxiangtai/import', json={
            'payload': {'data': {'list': rows}},
            'report_type': 'bidword',
            'split_type': 'day',
            'start_date': '2026-11-14',
            'end_date': '2026-11-14',
        })
        self.assertEqual(response.status_code, 201, response.get_json())

        response = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&zero_only=1')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['rows'][0]['dimension_id'], 'word-2')

        response = self.client.get(
            '/api/promotion/dimensions?dimension=keyword'
            '&start=2026-11-14&end=2026-11-14&search=有成交')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['rows'][0]['dimension_id'], 'word-1')
