"""孤儿快照清理的契约：只删「无 sidecar + 够旧 + 匹配前缀」的预写快照。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Only the repository root goes on sys.path. (Historically adding `scripts/`
# shadowed the top-level `utils` package via `scripts/utils.py`; that module was
# renamed to `scripts/import_cleaners.py` on 2026-10-29, so the hazard is gone —
# the narrow sys.path is kept as the minimal-scope convention.)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.cleanup_stale_snapshots import find_orphans, cleanup  # noqa: E402

NOW = 1_800_000_000.0
HOUR = 3600.0


class _TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _make(self, name, *, age_hours=12.0, size=1024, sidecar=False):
        path = self.dir / name
        path.write_bytes(b'\0' * size)
        stamp = NOW - age_hours * HOUR
        os.utime(path, (stamp, stamp))
        if sidecar:
            side = Path(str(path) + '.manifest.json')
            side.write_text('{}', encoding='utf-8')
            os.utime(side, (stamp, stamp))
        return path


class FindOrphansTests(_TempDirCase):
    def test_snapshot_without_sidecar_and_old_enough_is_an_orphan(self):
        path = self._make('aggregate-store-daily-20261028-104039.db')
        orphans = find_orphans(self.dir, now=NOW)
        self.assertEqual([item['path'] for item in orphans], [path])

    def test_snapshot_with_sidecar_is_never_touched(self):
        # Verified generations belong to prune_verified_backups(); deleting them
        # here would bypass SAFE-01.
        self._make('aggregate-store-daily-20261027-151342.db', sidecar=True)
        self.assertEqual(find_orphans(self.dir, now=NOW), [])

    def test_recent_snapshot_is_left_alone(self):
        # A snapshot may still be being written; age is the only signal that
        # separates "in progress" from "abandoned by a killed task".
        self._make('aggregate-store-daily-20261028-121500.db', age_hours=1.0)
        self.assertEqual(find_orphans(self.dir, now=NOW), [])

    def test_non_snapshot_prefixes_are_out_of_scope(self):
        self._make('dashboard-daily-20261028-090000.db')
        self.assertEqual(find_orphans(self.dir, now=NOW), [])

    def test_source_database_is_protected_even_without_sidecar(self):
        path = self._make('aggregate-store-daily-20261028-104039.db')
        self.assertEqual(find_orphans(self.dir, now=NOW, source=path), [])

    def test_wal_and_shm_are_counted_and_removed_with_the_snapshot(self):
        path = self._make('aggregate-store-daily-20261028-104039.db', size=2048)
        wal = Path(str(path) + '-wal')
        wal.write_bytes(b'\0' * 512)
        stamp = NOW - 12 * HOUR
        os.utime(wal, (stamp, stamp))
        orphans = find_orphans(self.dir, now=NOW)
        self.assertEqual(len(orphans), 1)
        self.assertEqual(orphans[0]['size_bytes'], 2560)
        self.assertEqual([p.name for p in orphans[0]['companions']], [path.name + '-wal'])

    def test_missing_directory_returns_empty(self):
        self.assertEqual(find_orphans(self.dir / 'nope', now=NOW), [])


class CleanupTests(_TempDirCase):
    def test_dry_run_reports_without_deleting(self):
        path = self._make('aggregate-store-daily-20261028-104039.db')
        result = cleanup(self.dir, now=NOW, apply=False)
        self.assertTrue(path.exists())
        self.assertEqual(len(result['orphans']), 1)
        self.assertEqual(result['removed'], [])
        self.assertEqual(result['reclaimed_bytes'], 0)
        self.assertGreater(result['planned_bytes'], 0)

    def test_apply_deletes_only_the_orphan(self):
        orphan = self._make('aggregate-store-daily-20261028-104039.db')
        keep = self._make('aggregate-store-daily-20261027-151342.db', sidecar=True)
        result = cleanup(self.dir, now=NOW, apply=True)
        self.assertFalse(orphan.exists())
        self.assertTrue(keep.exists())
        self.assertTrue(Path(str(keep) + '.manifest.json').exists())
        self.assertEqual([p.name for p in result['removed']],
                         ['aggregate-store-daily-20261028-104039.db'])
        self.assertGreater(result['reclaimed_bytes'], 0)

    def test_apply_removes_companion_wal_files(self):
        path = self._make('aggregate-store-daily-20261028-104039.db')
        wal = Path(str(path) + '-wal')
        wal.write_bytes(b'\0' * 16)
        os.utime(wal, (NOW - 12 * HOUR, NOW - 12 * HOUR))
        cleanup(self.dir, now=NOW, apply=True)
        self.assertFalse(path.exists())
        self.assertFalse(wal.exists())

    def test_custom_pattern_is_honoured(self):
        self._make('import-backup-20261028.db')
        result = cleanup(self.dir, pattern='import-backup-*.db', now=NOW, apply=True)
        self.assertEqual(len(result['removed']), 1)

    def test_age_threshold_is_configurable(self):
        self._make('aggregate-store-daily-20261028-121500.db', age_hours=1.0)
        self.assertEqual(find_orphans(self.dir, now=NOW), [])
        self.assertEqual(len(find_orphans(self.dir, older_than_hours=0.5, now=NOW)), 1)


if __name__ == '__main__':
    unittest.main()
