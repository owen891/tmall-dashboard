import os
import sqlite3
import tempfile
import unittest


REPORT_FOLDERS = (
    'store_day__store_daily',
    'product_day__product_daily',
    'promotion_channel_day__paid_scene',
    'promotion_unit_day__paid_item',
    'promotion_channel_day__paid_content',
    'promotion_channel_day__taoke_overview',
)


class DownloadHelperPresetServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tmall-helper-preset-')
        self.root = os.path.join(self.tmp.name, 'tmall_data')
        for folder in REPORT_FOLDERS:
            os.makedirs(os.path.join(self.root, folder))
        from app import create_app
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.tmp.name, 'dashboard.db'),
            'IMPORT_SCAN_ALLOWED_ROOTS': [self.root],
        })
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()
        self.tmp.cleanup()

    def test_discover_finds_all_six_report_folders(self):
        from services.download_helper_preset_service import DownloadHelperPresetService
        discovered = DownloadHelperPresetService.discover(self.root)
        self.assertEqual(discovered['available_count'], 6)
        self.assertEqual(discovered['missing'], [])
        self.assertEqual(
            [item['source_type'] for item in discovered['reports']],
            ['store_day', 'product_day', 'auto', 'promotion_product_day', 'auto', 'auto'],
        )

    def test_apply_is_idempotent_and_keeps_taoke_channel(self):
        from services.download_helper_preset_service import DownloadHelperPresetService
        from services.import_scan_service import ImportScanService

        first = DownloadHelperPresetService.apply({'root_path': self.root, 'shop_id': 'default'})
        self.assertEqual(first['created'], 6)
        self.assertEqual(first['updated'], 0)
        self.assertEqual(first['skipped'], 0)

        jobs = ImportScanService.list_jobs('default')
        self.assertEqual(len(jobs), 6)
        paid_item = next(job for job in jobs if job['task_name'].endswith('商品推广报表'))
        self.assertEqual(paid_item['source_type'], 'promotion_product_day')
        self.assertEqual(paid_item['fixed_fields'], {'channel': '全部'})
        taoke = next(job for job in jobs if job['task_name'].endswith('淘宝联盟推广概览'))
        self.assertEqual(taoke['source_type'], 'auto')
        self.assertEqual(taoke['fixed_fields'], {'channel': '淘宝联盟'})

        second = DownloadHelperPresetService.apply({'root_path': self.root, 'shop_id': 'default'})
        self.assertEqual(second['created'], 0)
        self.assertEqual(second['updated'], 0)
        self.assertEqual(second['skipped'], 6)
        self.assertEqual(len(ImportScanService.list_jobs('default')), 6)

        third = DownloadHelperPresetService.apply(
            {'root_path': self.root, 'shop_id': 'default', 'cron_expr': '0 * * * *'},
        )
        self.assertEqual(third['updated'], 6)
        jobs = ImportScanService.list_jobs('default')
        self.assertTrue(all(job['cron_expr'] == '0 * * * *' for job in jobs))
        paid_item = next(job for job in jobs if job['task_name'].endswith('商品推广报表'))
        self.assertEqual(paid_item['source_type'], 'promotion_product_day')
        self.assertEqual(paid_item['fixed_fields'], {'channel': '全部'})
        taoke = next(job for job in jobs if job['task_name'].endswith('淘宝联盟推广概览'))
        self.assertEqual(taoke['fixed_fields'], {'channel': '淘宝联盟'})

    def test_apply_can_target_one_report_and_reports_missing_folders(self):
        from services.download_helper_preset_service import DownloadHelperPresetService
        from services.import_scan_service import ImportScanService

        os.rmdir(os.path.join(self.root, 'promotion_channel_day__paid_content'))
        result = DownloadHelperPresetService.apply(
            {'root_path': self.root, 'reports': ['store_daily'], 'shop_id': 'default'},
        )
        self.assertEqual(result['created'], 1)
        self.assertIn('paid_content', result['missing'])
        jobs = ImportScanService.list_jobs('default')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['source_type'], 'store_day')

    def test_outside_allowed_root_is_reported_per_report(self):
        from services.download_helper_preset_service import DownloadHelperPresetService
        outside = os.path.join(self.tmp.name, 'outside')
        for folder in REPORT_FOLDERS:
            os.makedirs(os.path.join(outside, folder))
        result = DownloadHelperPresetService.apply({'root_path': outside, 'shop_id': 'default'})
        self.assertEqual(result['created'], 0)
        self.assertEqual(len(result['errors']), 6)
        self.assertEqual(result['errors'][0]['error']['code'], 'SCAN_FOLDER_NOT_ALLOWED')
    def test_auto_scan_job_imports_taoke_file_end_to_end(self):
        from services.download_helper_preset_service import DownloadHelperPresetService
        from services.import_scan_service import ImportScanService

        result = DownloadHelperPresetService.apply(
            {'root_path': self.root, 'shop_id': 'default', 'reports': ['taoke_overview']},
        )
        self.assertEqual(result['created'], 1)
        job = ImportScanService.list_jobs('default')[0]
        folder = os.path.join(self.root, 'promotion_channel_day__taoke_overview')
        with open(os.path.join(folder, 'taoke.csv'), 'w', encoding='utf-8-sig') as handle:
            handle.write('日期,计划ID,花费,总成交金额\n2026-11-14,P1,100,500\n')

        run = ImportScanService.run_job_once(job['id'], force=True)

        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['imported_count'], 1)
        connection = sqlite3.connect(os.path.join(self.tmp.name, 'dashboard.db'))
        connection.row_factory = sqlite3.Row
        try:
            rows = [dict(row) for row in connection.execute(
                'SELECT channel, campaign_id, grain, ad_spend, attributed_payment_amount '
                'FROM promotion_daily_facts'
            )]
        finally:
            connection.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['channel'], '淘宝联盟')
        self.assertEqual(rows[0]['campaign_id'], 'P1')
        self.assertEqual(rows[0]['grain'], 'campaign')
