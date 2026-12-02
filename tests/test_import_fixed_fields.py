import os
import sqlite3
import tempfile
import unittest


class ImportFixedFieldsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tmall-fixed-fields-')
        self.db_path = os.path.join(self.tmp.name, 'fixed.db')
        from app import create_app
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': self.db_path,
            'IMPORT_SCAN_ALLOWED_ROOTS': [self.tmp.name],
        })
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()
        self.tmp.cleanup()

    def _preview(self, filename, text, source_type='auto', fixed_fields=None):
        from services.import_service import import_service
        return import_service.preview(
            filename, text.encode('utf-8-sig'), source_type, fixed_fields=fixed_fields,
        )

    def _rows(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in connection.execute(
                'SELECT channel, campaign_id, unit_id, product_id, grain, ad_spend, attributed_payment_amount '
                'FROM promotion_daily_facts ORDER BY channel, campaign_id'
            )]
        finally:
            connection.close()

    def test_auto_campaign_report_uses_fixed_channel(self):
        from services.import_service import import_service
        preview = self._preview(
            'taoke_campaign.csv',
            '日期,计划ID,花费,总成交金额\n2026-11-14,P1,100,500\n',
            fixed_fields={'channel': '淘宝联盟'},
        )
        self.assertEqual(preview['source_type'], 'promotion_campaign_day')
        self.assertEqual(preview['required_unmapped'], [])
        self.assertEqual(preview['fixed_fields'], {'channel': '淘宝联盟'})
        self.assertEqual(preview['valid_rows'], 1)
        import_service.confirm(preview['id'], preview['mapping'])
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['channel'], '淘宝联盟')
        self.assertEqual(rows[0]['campaign_id'], 'P1')
        self.assertEqual(rows[0]['grain'], 'campaign')

    def test_auto_product_report_uses_fixed_channel(self):
        from services.import_service import import_service
        preview = self._preview(
            'taoke_product.csv',
            '日期,商品ID,花费,总成交金额\n2026-11-14,123,100,500\n',
            fixed_fields={'channel': '淘宝联盟'},
        )
        self.assertEqual(preview['source_type'], 'promotion_product_day')
        self.assertEqual(preview['required_unmapped'], [])
        import_service.confirm(preview['id'], preview['mapping'])
        rows = self._rows()
        self.assertEqual(rows[0]['channel'], '淘宝联盟')
        self.assertEqual(rows[0]['product_id'], '123')
        self.assertEqual(rows[0]['grain'], 'product')

    def test_auto_channel_report_without_ids_uses_fixed_channel(self):
        from services.import_service import import_service
        preview = self._preview(
            'taoke_channel.csv',
            '日期,花费,总成交金额\n2026-11-14,100,500\n',
            fixed_fields={'channel': '淘宝联盟'},
        )
        self.assertEqual(preview['source_type'], 'promotion_channel_day')
        self.assertEqual(preview['required_unmapped'], [])
        import_service.confirm(preview['id'], preview['mapping'])
        rows = self._rows()
        self.assertEqual(rows[0]['channel'], '淘宝联盟')
        self.assertEqual(rows[0]['grain'], 'channel')

    def test_confirm_reloads_persisted_fixed_fields(self):
        from services.import_service import import_service
        preview = self._preview(
            'taoke_reload.csv',
            '日期,花费,总成交金额\n2026-11-14,100,500\n',
            fixed_fields={'channel': '淘宝联盟'},
        )
        import_service.previews.clear()
        import_service.confirm(preview['id'], preview['mapping'])
        rows = self._rows()
        self.assertEqual(rows[0]['channel'], '淘宝联盟')

    def test_unknown_fixed_field_is_rejected(self):
        from services.import_service import ImportValidationError
        with self.assertRaises(ImportValidationError):
            self._preview(
                'bad.csv',
                '日期,花费,总成交金额\n2026-11-14,100,500\n',
                fixed_fields={'campaign_id': 'P1'},
            )

    def test_fixed_field_not_allowed_for_store_report_is_rejected(self):
        from services.import_service import ImportValidationError
        with self.assertRaises(ImportValidationError):
            self._preview(
                'store.csv',
                '日期,支付金额,成功退款金额,商品访客数,支付买家数\n2026-11-14,1000,20,500,30\n',
                source_type='store_day',
                fixed_fields={'channel': '淘宝联盟'},
            )
    def test_existing_import_tables_receive_fixed_fields_column(self):
        from db import init_db
        old_db = os.path.join(self.tmp.name, 'old-schema.db')
        connection = sqlite3.connect(old_db)
        connection.executescript("""
            CREATE TABLE import_previews (
                id TEXT PRIMARY KEY, source_type TEXT NOT NULL,
                source_filename TEXT NOT NULL, source_hash TEXT NOT NULL,
                content BLOB NOT NULL, mapping_json TEXT NOT NULL,
                quality_summary TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE import_scan_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_name TEXT NOT NULL,
                folder_path TEXT NOT NULL, file_pattern TEXT NOT NULL DEFAULT '*',
                source_type TEXT NOT NULL DEFAULT 'auto',
                mapping_template_json TEXT NOT NULL DEFAULT '{}',
                cron_expr TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'active', last_run TEXT, next_run TEXT,
                lease_token TEXT, lease_until TEXT, last_error TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        connection.commit()
        connection.close()
        init_db(old_db)
        connection = sqlite3.connect(old_db)
        try:
            preview_columns = {row[1] for row in connection.execute('PRAGMA table_info(import_previews)')}
            job_columns = {row[1] for row in connection.execute('PRAGMA table_info(import_scan_jobs)')}
        finally:
            connection.close()
        self.assertIn('fixed_fields_json', preview_columns)
        self.assertIn('fixed_fields_json', job_columns)