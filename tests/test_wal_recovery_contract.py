"""SAFE-01: real SQLite WAL, frozen content and failure-safe managed retention."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from scripts import sqlite_snapshot as snap
from scripts.backup_database import backup_database
from scripts.backup_retention import prune_verified_backups


class WalRecoveryContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.db'
        self.writer = sqlite3.connect(self.source)
        self.addCleanup(self.writer.close)
        self.writer.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;
            CREATE TABLE sentinel(id INTEGER PRIMARY KEY, amount INTEGER, note TEXT);
            INSERT INTO sentinel VALUES(1,100,NULL);
            CREATE TABLE promotion_daily_facts(date TEXT, amount INTEGER);
            INSERT INTO promotion_daily_facts VALUES('2026-10-16',100);
            CREATE TABLE import_batches(id INTEGER PRIMARY KEY, status TEXT);
            INSERT INTO import_batches VALUES(23,'committed');
        ''')
        self.writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.writer.execute("INSERT INTO sentinel VALUES(2,200,'wal')")
        self.writer.commit()

    def test_real_wal_two_rows_recovered_before_and_after_real_migration(self):
        from scripts import production_preflight as preflight
        real = preflight.init_db
        # Use real app schema for migrations; custom sentinel remains invariant.
        # The fixture promotion table deliberately is not the app schema.
        self.writer.execute('DROP TABLE promotion_daily_facts')
        self.writer.execute('DROP TABLE import_batches')
        self.writer.commit()
        observed = []
        def migrate(path):
            with closing(sqlite3.connect(path)) as c:
                observed.append(c.execute('SELECT COUNT(*) FROM sentinel').fetchone()[0])
            real(path)
            with closing(sqlite3.connect(path)) as c:
                observed.append(c.execute('SELECT COUNT(*) FROM sentinel').fetchone()[0])
        with mock.patch.object(preflight, 'init_db', side_effect=migrate):
            result = preflight.run_recovery_drill(self.source)
        self.assertEqual(observed, [2, 2])
        self.assertTrue(result['ok'])
        self.assertEqual(result['manifest']['tables']['sentinel']['rows'], 2)

    def test_manifest_and_backup_remain_same_snapshot_during_concurrent_commit(self):
        original = snap.content_manifest
        committed = False
        def commit_after_manifest(connection, template=None):
            nonlocal committed
            manifest = original(connection, template)
            if not committed:
                committed = True
                self.writer.execute("INSERT INTO sentinel VALUES(3,300,'later')")
                self.writer.commit()
            return manifest
        with mock.patch.object(snap, 'content_manifest', side_effect=commit_after_manifest):
            report = snap.create_snapshot(self.source, self.root / 'frozen.db')
        self.assertEqual(report['manifest']['tables']['sentinel']['rows'], 2)
        self.assertEqual(self.writer.execute('SELECT COUNT(*) FROM sentinel').fetchone()[0], 3)
        self.assertEqual(report['manifest']['tables']['promotion_daily_facts']['dates']['date']['max'], '2026-10-16')
        self.assertEqual(report['manifest']['batch_summary']['import_batches']['rows'], 1)
        self.assertEqual(report['manifest']['tables']['sentinel']['numeric_totals']['amount'], '300')

    def test_missing_row_and_same_count_changed_amount_are_rejected(self):
        for index, sql in enumerate(('DELETE FROM sentinel WHERE id=2',
                                    'UPDATE sentinel SET amount=999 WHERE id=2',
                                    "UPDATE import_batches SET status='failed' WHERE id=23")):
            with self.subTest(sql=sql):
                target = self.root / f'bad-{index}.db'
                report = snap.create_snapshot(self.source, target)
                with closing(sqlite3.connect(target)) as c:
                    c.execute(sql); c.commit()
                with self.assertRaisesRegex(ValueError, 'CONTENT_MISMATCH'):
                    snap.verify_manifest(target, report['manifest'])

    def test_corrupt_snapshot_fails(self):
        target = self.root / 'corrupt.db'
        report = snap.create_snapshot(self.source, target)
        target.write_bytes(b'not a database')
        with self.assertRaises(sqlite3.DatabaseError):
            snap.verify_manifest(target, report['manifest'])

    def test_failed_backup_never_enters_retention(self):
        from scripts import backup_retention
        previous = self.root / 'backups' / 'previous.db'
        backup_database(self.source, previous, prune=False)
        digest = snap.sha256(previous)
        with mock.patch.object(snap, 'verify_manifest', side_effect=ValueError('invalid copy')):
            with mock.patch.object(backup_retention, 'prune_verified_backups') as prune:
                with self.assertRaisesRegex(ValueError, 'invalid copy'):
                    backup_database(self.source, self.root / 'backups' / 'failed.db')
                prune.assert_not_called()
        self.assertEqual(snap.sha256(previous), digest)
        self.assertFalse(snap.sidecar_path(self.root / 'backups' / 'failed.db').exists())

    def test_existing_target_and_source_never_overwritten(self):
        target = self.root / 'existing.db'
        target.write_bytes(b'keep me')
        with self.assertRaises(FileExistsError):
            backup_database(self.source, target)
        self.assertEqual(target.read_bytes(), b'keep me')
        with self.assertRaises(ValueError):
            snap.create_snapshot(self.source, self.source)

    def test_readonly_connection_and_snapshot_leave_source_bytes_unchanged(self):
        before = {p: snap.sha256(p) for p in (self.source, Path(str(self.source) + '-wal'))}
        with closing(snap.readonly(self.source)) as connection:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute('DELETE FROM sentinel')
        snap.create_snapshot(self.source, self.root / 'unchanged.db')
        self.assertEqual(before, {p: snap.sha256(p) for p in before})

    def test_preflight_runtime_also_sees_wal_and_does_not_create_absent_source(self):
        from scripts import production_preflight as preflight
        self.writer.execute('DROP TABLE promotion_daily_facts')
        self.writer.execute('DROP TABLE import_batches')
        self.writer.commit()
        real = preflight.create_app
        counts = []
        def app(config):
            with closing(sqlite3.connect(config['DATABASE_PATH'])) as connection:
                counts.append(connection.execute('SELECT COUNT(*) FROM sentinel').fetchone()[0])
            return real(config)
        with mock.patch.object(preflight, 'create_app', side_effect=app):
            report = preflight.run_preflight(self.source)
        self.assertTrue(report['ok'])
        self.assertEqual(counts, [2])
        absent = self.root / 'absent.db'
        self.assertTrue(preflight.run_preflight(absent)['ok'])
        self.assertFalse(absent.exists())

    def test_schema_loss_before_migration_is_rejected(self):
        self.writer.execute('CREATE INDEX idx_sentinel_amount ON sentinel(amount)')
        self.writer.commit()
        path = self.root / 'schema.db'
        report = snap.create_snapshot(self.source, path)
        with closing(sqlite3.connect(path)) as connection:
            connection.execute('DROP INDEX idx_sentinel_amount'); connection.commit()
        with self.assertRaisesRegex(ValueError, 'SCHEMA_MISMATCH'):
            snap.verify_manifest(path, report['manifest'])

    def test_migration_cannot_silently_change_existing_business_values(self):
        from scripts import production_preflight as preflight
        def mutate(path):
            with closing(sqlite3.connect(path)) as c:
                c.execute('UPDATE sentinel SET amount=0'); c.commit()
        with mock.patch.object(preflight, 'init_db', side_effect=mutate):
            with self.assertRaisesRegex(ValueError, 'CONTENT_MISMATCH'):
                preflight.run_recovery_drill(self.source)
        self.assertEqual(self.writer.execute('SELECT sum(amount) FROM sentinel').fetchone()[0], 300)

    def test_single_generation_capacity_conflict_and_recovery_no_warning(self):
        """2026-11-16 起保留下限由 3 代降为 1 代（config: min_backup_generations）。

        钉住新默认：超出配额的旧代全部裁掉，只留最新一代；容量冲突必须告警，
        且不得波及非本源的 ``unmanaged.db``。
        """
        directory = self.root / 'backups'
        for i in range(4):
            dest = directory / f'{i}.db'
            backup_database(self.source, dest, prune=False)
            os.utime(dest, (1000+i, 1000+i))
        unrelated = directory / 'unmanaged.db'
        unrelated.write_bytes(b'not owned')
        report = {}
        with self.assertLogs('scripts.backup_retention', level='WARNING') as log:
            removed = prune_verified_backups(directory, keep_newest=1, max_total_bytes=1, report=report)
        self.assertEqual(sorted(p.name for p in removed), ['0.db', '1.db', '2.db'])
        self.assertEqual(report['verified_generations'], 1)
        self.assertEqual(report['minimum_generations'], 1)
        self.assertEqual(report['keep_newest'], 1)
        self.assertTrue(report['over_capacity'])
        self.assertIn('BACKUP_CAPACITY_CONFLICT', '\n'.join(log.output))
        self.assertTrue(unrelated.exists())
        self.assertFalse(snap.sidecar_path(directory / '0.db').exists())
        report = {}
        with self.assertNoLogs('scripts.backup_retention', level='WARNING'):
            self.assertEqual(prune_verified_backups(directory, max_total_bytes=10**8, report=report), [])
        self.assertFalse(report['over_capacity'])
        self.assertEqual(report['warnings'], [])

    def test_unverified_or_changed_generation_cannot_authorize_pruning(self):
        directory = self.root / 'backups'
        for i in range(3):
            backup_database(self.source, directory / f'{i}.db', prune=False)
        changed = directory / '1.db'
        with closing(sqlite3.connect(changed)) as c:
            c.execute('UPDATE sentinel SET amount=1000'); c.commit()
        report = {}
        with self.assertLogs('scripts.backup_retention', level='WARNING') as log:
            removed = prune_verified_backups(directory, report=report)
        # 默认只留 1 代：最旧的「已验证」代被裁掉；被改坏的 1.db 既不计入代数，
        # 也绝不会进入可删除候选。
        self.assertEqual([p.name for p in removed], ['0.db'])
        self.assertEqual(report['verified_generations'], 1)
        self.assertIn('UNVERIFIED_BACKUP_RETAINED', '\n'.join(log.output))
        self.assertTrue(changed.exists())
        self.assertTrue((directory / '2.db').exists())

    def test_source_with_former_snapshot_sidecar_is_never_generation_or_deleted(self):
        source_copy = self.root / 'restored-source.db'
        backup_database(self.source, source_copy, prune=False)
        for i in range(3):
            backup_database(source_copy, self.root / f'generation-{i}.db', prune=False)
        report = {}
        # 显式钉住 3 代：本用例只校验「源文件不算一代、绝不被删」，
        # 不让默认保留策略（1 代）改变被观测的代数。
        prune_verified_backups(self.root, source=source_copy, keep_newest=3,
                               max_total_bytes=10**8, report=report)
        self.assertTrue(source_copy.exists())
        self.assertEqual(report['verified_generations'], 3)

    def test_daily_launcher_has_only_one_database_retention_owner(self):
        script = (Path(__file__).resolve().parents[1] / 'scripts/run_daily_backup.ps1').read_text(encoding='utf-8')
        self.assertNotIn('$cutoffDaily', script)
        self.assertNotIn('Remove-Item $backup.FullName', script)
        self.assertIn('备份校验与留存报告: $result', script)

    def test_forged_sidecars_cannot_displace_only_recoverable_generation(self):
        """Independent review P1: hashes of non-SQLite bytes are not evidence."""
        directory = self.root / 'backups'
        valid = directory / 'valid-old.db'
        report = backup_database(self.source, valid, prune=False)
        os.utime(valid, (1000, 1000))
        for i in range(3):
            fake = directory / f'fake-{i}.db'
            fake.write_bytes(b'NOT_SQLITE_but_hash_matches')
            os.utime(fake, (2000+i, 2000+i))
            forged = dict(report, destination=str(fake), destination_sha256=snap.sha256(fake))
            snap.sidecar_path(fake).write_text(json.dumps(forged), encoding='utf-8')
        retention = {}
        with self.assertLogs('scripts.backup_retention', level='WARNING') as log:
            removed = prune_verified_backups(directory, source=self.source, report=retention)
        self.assertEqual(removed, [])
        self.assertTrue(valid.exists())
        self.assertEqual(retention['verified_generations'], 1)
        self.assertIn('UNVERIFIED_BACKUP_RETAINED', '\n'.join(log.output))

    def test_rehashed_changed_values_and_omitted_tables_are_not_verified(self):
        """A matching file SHA cannot conceal business/manifest corruption."""
        directory = self.root / 'backups'
        for i in range(3):
            path = directory / f'{i}.db'
            record = backup_database(self.source, path, prune=False)
            if i == 1:
                with closing(sqlite3.connect(path)) as c:
                    c.execute('UPDATE sentinel SET amount=999'); c.commit()
                record['destination_sha256'] = snap.sha256(path)
            if i == 2:
                # Schema SHA remains correct, but the manifest hides a table.
                del record['manifest']['tables']['sentinel']
            if i:
                snap.sidecar_path(path).write_text(json.dumps(record), encoding='utf-8')
        retention = {}
        with self.assertLogs('scripts.backup_retention', level='WARNING'):
            removed = prune_verified_backups(directory, source=self.source, report=retention)
        self.assertEqual(removed, [])
        self.assertEqual(retention['verified_generations'], 1)
        self.assertEqual(len(list(directory.glob('*.db'))), 3)

    def test_other_source_generations_never_displace_requested_source(self):
        """Independent review P1: one A + three B must not delete sole A."""
        source_b = self.root / 'source-b.db'
        snap.create_snapshot(self.source, source_b)
        directory = self.root / 'backups'
        a = directory / 'a-old.db'
        backup_database(self.source, a, prune=False)
        os.utime(a, (1000, 1000))
        for i in range(3):
            b = directory / f'b-{i}.db'
            backup_database(source_b, b, prune=False)
            os.utime(b, (2000+i, 2000+i))
        retention = {}
        with self.assertLogs('scripts.backup_retention', level='WARNING'):
            # 显式 3 代：本用例校验「跨源不互相顶替」，需要多代配额才能暴露旧缺陷。
            removed = prune_verified_backups(directory, source=self.source,
                                             keep_newest=3, report=retention)
        self.assertEqual(removed, [])
        self.assertTrue(a.exists())
        self.assertEqual(len(list(directory.glob('b-*.db'))), 3)
        self.assertEqual(retention['verified_generations'], 1)
        self.assertEqual(retention['source'], str(self.source))
        # Without a source in a mixed directory, no guessing/deletion is allowed.
        with self.assertLogs('scripts.backup_retention', level='WARNING') as log:
            self.assertEqual(prune_verified_backups(directory), [])
        self.assertIn('BACKUP_SOURCE_SELECTION_REQUIRED', '\n'.join(log.output))

    def test_valid_same_source_rotates_without_touching_other_source(self):
        source_b = self.root / 'source-b.db'
        snap.create_snapshot(self.source, source_b)
        directory = self.root / 'backups'
        other = directory / 'b-only.db'
        backup_database(source_b, other, prune=False)
        os.utime(other, (1000, 1000))
        for i in range(4):
            path = directory / f'a-{i}.db'
            backup_database(self.source, path, prune=False)
            os.utime(path, (2000+i, 2000+i))
        retention = {}
        with self.assertNoLogs('scripts.backup_retention', level='WARNING'):
            # 显式 3 代：本用例校验同源轮转，1 代默认会把 3 份一起裁掉。
            removed = prune_verified_backups(directory, source=self.source,
                                             keep_newest=3, report=retention)
        self.assertEqual([p.name for p in removed], ['a-0.db'])
        self.assertTrue(other.exists())
        self.assertEqual(retention['verified_generations'], 3)


if __name__ == '__main__':
    unittest.main()
