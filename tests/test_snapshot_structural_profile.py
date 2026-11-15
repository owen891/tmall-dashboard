"""Structural snapshot profile: cheap fingerprint for databases too big to hash.

2026-10-28 measured on the 22GB production database: per-row ``content_manifest``
hashing never finished, ``PRAGMA integrity_check`` exceeded 7 minutes and
``quick_check`` exceeded 3 minutes, so a pre-write rollback point could never
finish inside a scheduled task. These tests pin the replacement profile: what it
detects, what it deliberately does not, and how ``auto`` picks it.
"""
from contextlib import closing
import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import sqlite_snapshot as snap
from scripts.backup_database import backup_database


def _fixture(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''
            CREATE TABLE sentinel(id INTEGER PRIMARY KEY, amount INTEGER, note TEXT);
            INSERT INTO sentinel VALUES(1,100,NULL);
            INSERT INTO sentinel VALUES(2,200,'b');
            CREATE TABLE promotion_daily_facts(date TEXT, payment_amount REAL);
            INSERT INTO promotion_daily_facts VALUES('2026-10-16',100.0);
            INSERT INTO promotion_daily_facts VALUES('2026-10-17',200.0);
            CREATE TABLE import_batches(id INTEGER PRIMARY KEY, status TEXT);
            INSERT INTO import_batches VALUES(23,'committed');
        ''')
        db.commit()


class _StructuralCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.db'
        _fixture(self.source)

    def _mutate(self, sql):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute(sql)
            db.commit()


class StructuralManifestTests(_StructuralCase):
    def test_fingerprint_shape_and_version(self):
        with closing(snap.readonly(self.source)) as db:
            manifest = snap.structural_manifest(db)
        self.assertEqual(manifest['version'], 2)
        self.assertEqual(manifest['profile'], 'structural')
        self.assertEqual(
            sorted(manifest['header']),
            ['freelist_count', 'page_count', 'page_size', 'schema_version'])
        self.assertEqual(manifest['tables']['sentinel']['rows'], 2)
        self.assertEqual(manifest['tables']['sentinel']['numeric_totals'], {'amount': '300'})
        self.assertEqual(manifest['tables']['promotion_daily_facts']['dates']['date'],
                         {'min': '2026-10-16', 'max': '2026-10-17'})
        self.assertIn('import_batches', manifest['batch_summary'])
        self.assertNotIn('sha256', manifest['tables']['sentinel'])

    def test_float_money_columns_are_summed_not_stringified(self):
        with closing(snap.readonly(self.source)) as db:
            manifest = snap.structural_manifest(db)
        totals = manifest['tables']['promotion_daily_facts']['numeric_totals']
        self.assertEqual(totals['payment_amount'], '300.0')

    def test_schema_digest_tracks_ddl(self):
        with closing(snap.readonly(self.source)) as db:
            before = snap.structural_manifest(db)['schema_sha256']
        self._mutate('CREATE INDEX idx_sentinel_note ON sentinel(note)')
        with closing(snap.readonly(self.source)) as db:
            self.assertNotEqual(before, snap.structural_manifest(db)['schema_sha256'])


class VerifyStructuralTests(_StructuralCase):
    def _snapshot(self, name='copy.db'):
        destination = self.root / name
        report = snap.create_snapshot(self.source, destination, profile='structural')
        return destination, report

    def test_clean_copy_verifies(self):
        destination, report = self._snapshot()
        self.assertEqual(report['profile'], 'structural')
        self.assertEqual(report['integrity'], 'structural')
        result = snap.verify_structural(destination, report['manifest'])
        self.assertTrue(result['content_matches'])

    def test_missing_row_is_rejected(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('DELETE FROM sentinel WHERE id=2')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, report['manifest'])
        self.assertIn('SNAPSHOT_STRUCTURE_MISMATCH', str(raised.exception))
        self.assertIn('sentinel', str(raised.exception))

    def test_same_row_count_with_drifted_amount_is_rejected(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('UPDATE sentinel SET amount=999 WHERE id=2')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, report['manifest'])
        self.assertIn('sentinel', str(raised.exception))

    def test_same_amount_with_changed_text_is_not_detected(self):
        """Documented blind spot of the structural profile."""
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute("UPDATE sentinel SET note='tampered' WHERE id=2")
            db.commit()
        snap.verify_structural(destination, report['manifest'])

    def test_truncated_file_fails_loudly(self):
        destination, report = self._snapshot()
        size = destination.stat().st_size
        with destination.open('r+b') as handle:
            handle.truncate(size // 2)
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            snap.verify_structural(destination, report['manifest'])

    def test_header_mismatch_is_rejected(self):
        destination, report = self._snapshot()
        tampered = dict(report['manifest'])
        tampered['header'] = dict(tampered['header'], page_count=1)
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, tampered)
        self.assertIn('header', str(raised.exception))

    def test_schema_mismatch_is_rejected_without_allow_schema_changes(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('CREATE INDEX idx_extra ON sentinel(note)')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, report['manifest'])
        self.assertIn('SNAPSHOT_SCHEMA_MISMATCH', str(raised.exception))

    def test_allow_schema_changes_compares_only_business_evidence(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('CREATE INDEX idx_extra ON sentinel(note)')
            db.execute('ALTER TABLE sentinel ADD COLUMN extra TEXT')
            db.commit()
        snap.verify_structural(destination, report['manifest'], allow_schema_changes=True)

    def test_allow_schema_changes_still_rejects_value_drift(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('ALTER TABLE sentinel ADD COLUMN extra TEXT')
            db.execute('UPDATE sentinel SET amount=1 WHERE id=2')
            db.commit()
        with self.assertRaises(ValueError):
            snap.verify_structural(destination, report['manifest'], allow_schema_changes=True)

    def test_missing_table_is_reported_when_allow_schema_changes(self):
        destination, report = self._snapshot()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('DROP TABLE import_batches')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, report['manifest'], allow_schema_changes=True)
        self.assertIn('import_batches', str(raised.exception))


class LegacySidecarAdoptionTests(_StructuralCase):
    """Version 1 sidecars re-verified through the structural profile.

    Legacy generations carry the per-value manifest (no ``header`` block, an extra
    per-table ``sha256``, and Python-``Decimal`` totals). Re-deriving that costs a
    full-table Python hash plus ``integrity_check`` on the 22GB database, so
    retention adopts the structural profile above the size threshold. These tests
    pin what survives that switch and what does not.
    """

    def _v1(self, name='v1.db'):
        report = snap.create_snapshot(self.source, self.root / name, profile='full')
        self.assertEqual(report['manifest']['version'], 1)
        self.assertNotIn('header', report['manifest'])
        return Path(report['destination']), report['manifest']

    def test_legacy_manifest_verifies_structurally(self):
        destination, manifest = self._v1()
        result = snap.verify_structural(destination, manifest)
        self.assertTrue(result['content_matches'])
        self.assertEqual(result['integrity'], 'structural')

    def test_legacy_manifest_still_rejects_row_loss(self):
        destination, manifest = self._v1()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('DELETE FROM sentinel WHERE id=2')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, manifest)
        self.assertIn('sentinel', str(raised.exception))

    def test_legacy_manifest_still_rejects_amount_drift(self):
        destination, manifest = self._v1()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('UPDATE sentinel SET amount=1 WHERE id=2')
            db.commit()
        with self.assertRaises(ValueError):
            snap.verify_structural(destination, manifest)

    def test_float_accumulation_drift_is_tolerated(self):
        """Decimal accumulation vs SQLite SUM() differ past the last bit."""
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        drifted['tables']['sentinel']['numeric_totals']['amount'] = '300.0000000000001'
        snap.verify_structural(destination, drifted)

    def test_large_total_drift_is_still_rejected(self):
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        drifted['tables']['sentinel']['numeric_totals']['amount'] = '301'
        with self.assertRaises(ValueError):
            snap.verify_structural(destination, drifted)

    def test_manifest_omitting_a_table_is_rejected(self):
        destination, manifest = self._v1()
        trimmed = copy.deepcopy(manifest)
        del trimmed['tables']['sentinel']
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, trimmed)
        self.assertIn('sentinel', str(raised.exception))

    def test_totals_extra_key_from_sqlite_coercion_is_tolerated(self):
        """SUM() coerces TEXT-stored digits; the v1 writer skipped non-numerics."""
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        del drifted['tables']['promotion_daily_facts']['numeric_totals']['payment_amount']
        snap.verify_structural(destination, drifted)

    def test_totals_missing_key_from_empty_table_is_tolerated(self):
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        drifted['tables']['promotion_daily_facts']['numeric_totals'] = {}
        snap.verify_structural(destination, drifted)

    def test_totals_absent_value_is_still_rejected(self):
        """Relaxing keys must not turn a recorded total into an untyped match."""
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        drifted['tables']['sentinel']['numeric_totals']['amount'] = '900'
        with self.assertRaises(ValueError):
            snap.verify_structural(destination, drifted)

    def test_recorded_total_missing_from_copy_is_rejected(self):
        destination, manifest = self._v1()
        drifted = copy.deepcopy(manifest)
        drifted['tables']['sentinel']['numeric_totals']['turnover'] = '0'
        with self.assertRaises(ValueError):
            snap.verify_structural(destination, drifted)

    def test_extra_column_still_rejected_under_allow_schema_changes(self):
        destination, manifest = self._v1()
        with closing(sqlite3.connect(destination)) as db:
            db.execute('ALTER TABLE sentinel ADD COLUMN turnover REAL DEFAULT 0')
            db.commit()
        with self.assertRaises(ValueError) as raised:
            snap.verify_structural(destination, manifest)
        self.assertIn('SNAPSHOT_SCHEMA_MISMATCH', str(raised.exception))


class ResolveProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_explicit_profiles_pass_through(self):
        target = self.root / 'x.db'
        target.write_bytes(b'')
        self.assertEqual(snap.resolve_profile('full', target), 'full')
        self.assertEqual(snap.resolve_profile('structural', target), 'structural')

    def test_auto_uses_full_below_threshold(self):
        target = self.root / 'small.db'
        target.write_bytes(b'0' * 1024)
        self.assertEqual(snap.resolve_profile('auto', target), 'full')

    def test_auto_uses_structural_above_threshold(self):
        target = self.root / 'big.db'
        with target.open('wb') as handle:
            handle.truncate(snap.FULL_PROFILE_MAX_BYTES + 1)
        self.assertEqual(snap.resolve_profile('auto', target), 'structural')

    def test_missing_file_falls_back_to_full(self):
        self.assertEqual(snap.resolve_profile('auto', self.root / 'absent.db'), 'full')

    def test_unknown_profile_rejected_by_create_snapshot(self):
        with self.assertRaises(ValueError):
            snap.create_snapshot(self.root / 'absent.db', self.root / 'out.db',
                                 profile='turbo')


class AutoProfileIntegrationTests(_StructuralCase):
    def test_small_source_still_gets_strict_full_profile(self):
        report = snap.create_snapshot(self.source, self.root / 'auto.db')
        self.assertEqual(report['profile'], 'full')
        self.assertEqual(report['integrity'], 'ok')
        self.assertEqual(report['manifest']['version'], 1)

    def test_forced_structural_on_small_source_still_verifies(self):
        report = snap.create_snapshot(self.source, self.root / 'auto.db', profile='structural')
        self.assertEqual(report['manifest']['version'], 2)
        self.assertTrue(snap.verify_structural(report['destination'],
                                               report['manifest'])['content_matches'])

    def test_backup_database_forwards_profile(self):
        report = backup_database(self.source, self.root / 'backup.db',
                                 prune=False, profile='structural')
        self.assertEqual(report['profile'], 'structural')
        self.assertEqual(report['manifest']['version'], 2)
        self.assertTrue(Path(str(self.root / 'backup.db') + '.manifest.json').is_file())

    def test_structural_snapshot_never_enters_retention_when_prune_false(self):
        with mock.patch.object(snap, 'verify_manifest',
                               side_effect=AssertionError('full profile not expected')):
            report = backup_database(self.source, self.root / 'noprune.db',
                                     prune=False, profile='structural')
        self.assertTrue(report['ok'])
        self.assertEqual(report['pruned'], [])


if __name__ == '__main__':
    unittest.main()
