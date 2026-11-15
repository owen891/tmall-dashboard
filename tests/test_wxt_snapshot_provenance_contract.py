"""Minimal native-schema fixtures: no app factory, migration, browser or network."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from services.collector_run_service import stage_source_snapshot


class WxtSnapshotProvenanceContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='wxt-snapshot-contract-')
        self.addCleanup(self.temp.cleanup)
        self.db = str(Path(self.temp.name) / 'fixture.sqlite')
        self.run = 'run-A'
        self.primary_batch = self.run + ':' + 'a' * 32
        self.creative_batch = self.run + ':' + 'b' * 32
        self.product_batch = self.run + ':' + 'c' * 32
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript('''
                CREATE TABLE collector_runs(id TEXT PRIMARY KEY,shop_id TEXT,source_key TEXT);
                CREATE TABLE import_batches(id TEXT PRIMARY KEY,shop_id TEXT,source_type TEXT,
                    source_hash TEXT,status TEXT,total_rows INTEGER,valid_rows INTEGER,invalid_rows INTEGER);
                CREATE TABLE collector_checkpoints(run_id TEXT,unit_type TEXT,unit_key TEXT,
                    page_no INTEGER,status TEXT,row_count INTEGER);
                CREATE TABLE collector_data_staging(id INTEGER PRIMARY KEY,source_key TEXT,
                    batch_id TEXT,unit_type TEXT,unit_key TEXT,payload_json TEXT,status TEXT,
                    quality_message TEXT,published_at TEXT);
                CREATE TABLE promotion_daily_facts(shop_id TEXT,date TEXT,channel TEXT,
                    campaign_id TEXT,unit_id TEXT,product_id TEXT,ad_spend REAL,clicks INTEGER,
                    source_batch_id TEXT,grain TEXT,
                    PRIMARY KEY(shop_id,date,channel,campaign_id,unit_id,product_id));
                CREATE TABLE promotion_creative_daily(shop_id TEXT,date TEXT,channel TEXT,
                    creative_id TEXT,product_id TEXT,campaign_id TEXT,ad_spend REAL,clicks INTEGER,
                    source_batch_id TEXT,PRIMARY KEY(shop_id,date,channel,creative_id));
            ''')
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('INSERT INTO collector_runs VALUES (?,?,?)', (self.run, 'shop', 'wanxiangtai'))
            for batch, source_hash in [(self.primary_batch, '1' * 64),
                                       (self.creative_batch, '2' * 64), (self.product_batch, '3' * 64)]:
                conn.execute('INSERT INTO import_batches VALUES (?,?,?,?,?,?,?,?)',
                             (batch, 'shop', 'wanxiangtai_api', source_hash, 'completed', 2, 2, 0))
            for day in ['2026-10-16', '2026-10-17']:
                primary = dict(date=day, channel='search', campaign_id='c', unit_id='',
                               product_id='', grain='campaign', ad_spend=1, clicks=0)
                product = dict(date=day, channel='search', campaign_id='', unit_id='',
                               product_id='same', grain='product', ad_spend=1, clicks=0)
                creative = dict(date=day, channel='search', creative_id='cr', product_id='same',
                                campaign_id='c', ad_spend=1, clicks=0)
                conn.execute('INSERT INTO promotion_daily_facts VALUES (?,?,?,?,?,?,?,?,?,?)',
                             ('shop', day, 'search', 'c', '', '', 1, 0, self.primary_batch, 'campaign'))
                conn.execute('INSERT INTO promotion_daily_facts VALUES (?,?,?,?,?,?,?,?,?,?)',
                             ('shop', day, 'search', '', '', 'same', 1, 0, self.product_batch, 'product'))
                conn.execute('INSERT INTO promotion_creative_daily VALUES (?,?,?,?,?,?,?,?,?)',
                             ('shop', day, 'search', 'cr', 'same', 'c', 1, 0, self.creative_batch))
                for batch, payload in [(self.primary_batch, primary), (self.creative_batch, creative),
                                       (self.product_batch, product)]:
                    conn.execute('''INSERT INTO collector_data_staging
                        (source_key,batch_id,unit_type,unit_key,payload_json,status)
                        VALUES ('wanxiangtai',?,'row',?,?,'published')''',
                                 (batch, day, json.dumps(payload)))
                for report in ['campaign', 'item_promotion', 'creative']:
                    conn.execute("INSERT INTO collector_checkpoints VALUES (?,'report',?,NULL,'succeeded',1)",
                                 (self.run, report + ':' + day))
            conn.execute('''INSERT INTO collector_data_staging
                (source_key,batch_id,unit_type,unit_key,payload_json,status)
                VALUES ('wanxiangtai',?,'row','audit-before','{}','published')''', (self.run,))
            conn.commit()

    def execute(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def staging(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute('SELECT * FROM collector_data_staging ORDER BY id').fetchall()

    def snapshot(self, no_window=False):
        return stage_source_snapshot(
            self.run, 'wanxiangtai', 'promotion_daily_facts', 'date', db_path=self.db,
            window_start=None if no_window else '2026-10-16',
            window_end=None if no_window else '2026-10-17',
            expected_rows=None if no_window else 4,
            required_fields=['date', 'channel', 'ad_spend', 'clicks'],
        )

    def assert_rejected_without_replacing_audit(self, no_window=False):
        before = self.staging()
        self.assertEqual(self.snapshot(no_window)['status'], 'rejected')
        self.assertEqual(self.staging(), before)

    def test_composite_identity_keeps_same_product_on_two_dates(self):
        self.assertEqual(self.snapshot()['status'], 'published')
        keys = [json.loads(row[4]) for row in self.staging() if row[2] == self.run]
        self.assertCountEqual(keys, [
            ['promotion_daily_facts', ['shop', day, 'search', campaign, '', product]]
            for day in ['2026-10-16', '2026-10-17']
            for campaign, product in [('c', ''), ('', 'same')]
        ])

    def test_primary_value_changed_without_changing_batch_is_rejected(self):
        self.execute('UPDATE promotion_daily_facts SET ad_spend=999')
        self.assert_rejected_without_replacing_audit()

    def test_creative_only_change_is_rejected(self):
        self.execute('UPDATE promotion_creative_daily SET ad_spend=999')
        self.assert_rejected_without_replacing_audit()

    def test_different_source_hash_cannot_claim_this_runs_raw(self):
        foreign = 'run-B:' + 'c' * 32
        self.execute('INSERT INTO import_batches VALUES (?,?,?,?,?,?,?,?)',
                     (foreign, 'shop', 'wanxiangtai_api', '4' * 64, 'completed', 2, 2, 0))
        self.execute('UPDATE promotion_daily_facts SET source_batch_id=?', (foreign,))
        self.assert_rejected_without_replacing_audit()

    def test_same_hash_foreign_run_preserves_current_content(self):
        foreign = 'run-B:' + 'c' * 32
        self.execute('INSERT INTO import_batches VALUES (?,?,?,?,?,?,?,?)',
                     (foreign, 'shop', 'wanxiangtai_api', '1' * 64, 'completed', 2, 2, 0))
        self.execute("UPDATE promotion_daily_facts SET source_batch_id=? WHERE grain='campaign'", (foreign,))
        self.assertEqual(self.snapshot()['status'], 'published')

    def test_missing_creative_row_is_rejected(self):
        self.execute("DELETE FROM promotion_creative_daily WHERE date='2026-10-16'")
        self.assert_rejected_without_replacing_audit()

    def test_missing_native_evidence_is_rejected(self):
        self.execute('DELETE FROM collector_data_staging WHERE batch_id<>?', (self.run,))
        self.assert_rejected_without_replacing_audit()

    def test_nested_run_prefix_is_not_native_ownership(self):
        nested = self.run + ':nested:' + 'd' * 32
        self.execute('UPDATE import_batches SET id=? WHERE id=?', (nested, self.primary_batch))
        self.execute('UPDATE collector_data_staging SET batch_id=? WHERE batch_id=?',
                     (nested, self.primary_batch))
        self.assert_rejected_without_replacing_audit()

    def test_no_window_cannot_reuse_stale_published_snapshot(self):
        self.execute("UPDATE promotion_creative_daily SET clicks=999 WHERE date='2026-10-17'")
        self.assert_rejected_without_replacing_audit(no_window=True)

    def test_paired_creative_evidence_and_formal_deletion_is_rejected(self):
        self.execute("DELETE FROM promotion_creative_daily WHERE date='2026-10-16'")
        self.execute('DELETE FROM collector_data_staging WHERE batch_id=? AND unit_key=?',
                     (self.creative_batch, '2026-10-16'))
        self.assert_rejected_without_replacing_audit()

    def test_entire_creative_cohort_deletion_is_rejected_by_checkpoint(self):
        self.execute('DELETE FROM promotion_creative_daily')
        self.execute('DELETE FROM collector_data_staging WHERE batch_id=?', (self.creative_batch,))
        self.execute('DELETE FROM import_batches WHERE id=?', (self.creative_batch,))
        self.assert_rejected_without_replacing_audit()

    def test_missing_report_checkpoint_is_rejected(self):
        self.execute("DELETE FROM collector_checkpoints WHERE unit_key='creative:2026-10-17'")
        self.assert_rejected_without_replacing_audit()

    def test_duplicate_native_payload_cannot_hide_deleted_creative(self):
        self.execute('''UPDATE collector_data_staging SET payload_json=(
            SELECT payload_json FROM collector_data_staging WHERE batch_id=? AND unit_key=?)
            WHERE batch_id=? AND unit_key=?''',
                     (self.creative_batch, '2026-10-16', self.creative_batch, '2026-10-17'))
        self.execute("DELETE FROM promotion_creative_daily WHERE date='2026-10-17'")
        self.assert_rejected_without_replacing_audit()

    def test_disjoint_report_cohorts_cannot_be_unioned_into_one_success(self):
        batch = self.run + ':' + 'd' * 32
        payload = dict(date='2026-10-17', channel='search', creative_id='new', product_id='same',
                       campaign_id='c', ad_spend=1, clicks=0)
        self.execute('INSERT INTO import_batches VALUES (?,?,?,?,?,?,?,?)',
                     (batch, 'shop', 'wanxiangtai_api', '4' * 64, 'completed', 1, 1, 0))
        self.execute('''INSERT INTO collector_data_staging
            (source_key,batch_id,unit_type,unit_key,payload_json,status)
            VALUES ('wanxiangtai',?,'row','new',?,'published')''', (batch, json.dumps(payload)))
        self.execute('INSERT INTO promotion_creative_daily VALUES (?,?,?,?,?,?,?,?,?)',
                     ('shop', '2026-10-17', 'search', 'new', 'same', 'c', 1, 0, batch))
        self.assert_rejected_without_replacing_audit()


if __name__ == '__main__':
    unittest.main()
