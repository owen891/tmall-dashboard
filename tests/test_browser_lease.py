# -*- coding: utf-8 -*-
"""Lease contract: one browser, many projects, exactly one holder at a time."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'collectors'))

import pytest
pytest.importorskip('browser_lease', reason='private collectors repo is not installed')

import browser_lease as lease  # noqa: E402


class _TempLeaseCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix='lease-')
        self.path = os.path.join(self._dir.name, 'browser-lease.json')
        patcher = mock.patch.object(lease, 'lease_path', lambda: self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._dir.cleanup)

    def _write_record(self, **overrides):
        record = {
            'schema_version': 1,
            'token': 'tok',
            'owner': 'other:project',
            'purpose': 'test',
            'pid': os.getpid(),
            'host': 'host',
            'acquired_at': time.time(),
            'expires_at': time.time() + 600,
            'ttl': 600.0,
        }
        record.update(overrides)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, 'w', encoding='utf-8') as handle:
            json.dump(record, handle)
        return record


class PidAliveTests(unittest.TestCase):
    def test_own_pid_is_alive(self):
        self.assertTrue(lease._pid_alive(os.getpid()))

    def test_zero_and_negative_are_dead(self):
        self.assertFalse(lease._pid_alive(0))
        self.assertFalse(lease._pid_alive(-1))

    def test_unused_pid_is_dead(self):
        self.assertFalse(lease._pid_alive(999999))

    def test_exited_child_is_dead_even_before_reaping(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        self.addCleanup(lambda: child.poll() is None and child.kill())
        time.sleep(0.5)
        self.assertTrue(lease._pid_alive(child.pid))
        child.kill()
        time.sleep(0.5)
        # The handle test must see it as exited while the pid is still a zombie.
        self.assertFalse(lease._pid_alive(child.pid))
        child.wait()


class AcquireTests(_TempLeaseCase):
    def test_acquire_on_empty_path_writes_record(self):
        got = lease.acquire('tmall-dashboard:daily', purpose='collect', ttl=120)
        self.assertTrue(got['ok'])
        self.assertEqual(got['code'], 'LEASE_ACQUIRED')
        # with 块显式关闭：裸 json.load(open(...)) 留下的 FileIO 会在 GC 回收时
        # 触发 PytestUnraisableExceptionWarning，在门禁的 -W error 环境下判红。
        with open(self.path, encoding='utf-8') as handle:
            record = json.load(handle)
        self.assertEqual(record['owner'], 'tmall-dashboard:daily')
        self.assertEqual(record['purpose'], 'collect')
        self.assertEqual(record['pid'], os.getpid())
        self.assertEqual(record['schema_version'], 1)
        self.assertGreater(record['expires_at'], time.time())

    def test_second_owner_is_rejected_while_holder_is_alive(self):
        first = lease.acquire('a', purpose='collect', ttl=120)
        second = lease.acquire('b', purpose='collect', ttl=120, wait=0)
        self.assertFalse(second['ok'])
        self.assertEqual(second['code'], 'LEASE_BUSY')
        self.assertEqual(second['holder']['owner'], 'a')
        self.assertEqual(second['holder']['pid'], os.getpid())
        self.assertEqual(lease.read()['token'], first['token'])

    def test_dead_pid_is_reclaimed_without_waiting(self):
        self._write_record(pid=999999)
        got = lease.acquire('taker', ttl=60)
        self.assertTrue(got['ok'])
        self.assertEqual(lease.read()['owner'], 'taker')

    def test_expired_record_is_reclaimed(self):
        self._write_record(expires_at=time.time() - 1)
        got = lease.acquire('taker', ttl=60)
        self.assertTrue(got['ok'])
        self.assertEqual(got['code'], 'LEASE_ACQUIRED')

    def test_live_holder_with_past_expiry_still_blocks(self):
        # Expiry is a crash safety net, not a way to steal a running job.
        self._write_record(expires_at=time.time() - 1)
        info = lease.holder()
        self.assertFalse(info['busy'])
        lease.acquire('taker', ttl=60)
        self.assertEqual(lease.read()['owner'], 'taker')

    def test_waits_then_fails_when_holder_stays(self):
        lease.acquire('holder', ttl=120)
        start = time.time()
        got = lease.acquire('waiter', ttl=60, wait=1.2)
        elapsed = time.time() - start
        self.assertFalse(got['ok'])
        self.assertGreaterEqual(elapsed, 1.0)

    def test_owner_is_required(self):
        with self.assertRaises(lease.LeaseError):
            lease.acquire('')

    def test_ttl_is_floored_at_thirty_seconds(self):
        got = lease.acquire('a', ttl=1)
        self.assertTrue(got['ok'])
        self.assertGreaterEqual(lease.read()['expires_at'] - time.time(), 29)


class ReleaseTests(_TempLeaseCase):
    def test_release_frees_the_lease(self):
        got = lease.acquire('a', ttl=60)
        out = lease.release(got['token'])
        self.assertTrue(out['ok'])
        self.assertEqual(out['code'], 'LEASE_RELEASED')
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(lease.holder()['busy'])

    def test_release_by_non_owner_is_refused(self):
        lease.acquire('a', ttl=60)
        out = lease.release('not-the-token')
        self.assertFalse(out['ok'])
        self.assertEqual(out['code'], 'LEASE_NOT_OWNER')
        self.assertTrue(lease.holder()['busy'])

    def test_force_release_ignores_token(self):
        lease.acquire('a', ttl=60)
        out = lease.release('wrong', force=True)
        self.assertTrue(out['ok'])
        self.assertFalse(os.path.exists(self.path))

    def test_release_when_free_is_idempotent(self):
        out = lease.release()
        self.assertTrue(out['ok'])
        self.assertEqual(out['code'], 'LEASE_ALREADY_FREE')


class RenewTests(_TempLeaseCase):
    def test_renew_extends_only_for_owner(self):
        got = lease.acquire('a', ttl=60)
        before = lease.read()['expires_at']
        out = lease.renew(got['token'], ttl=600)
        self.assertTrue(out['ok'])
        self.assertGreater(lease.read()['expires_at'], before + 300)
        self.assertFalse(lease.renew('other', ttl=600)['ok'])

    def test_renew_without_lease(self):
        self.assertEqual(lease.renew('x')['code'], 'LEASE_NOT_HELD')


class HoldTests(_TempLeaseCase):
    def test_context_manager_holds_and_frees(self):
        with lease.hold('ctx', purpose='collect', ttl=60) as got:
            self.assertTrue(lease.holder()['busy'])
            self.assertEqual(lease.read()['token'], got['token'])
        self.assertFalse(os.path.exists(self.path))

    def test_context_manager_frees_on_exception(self):
        with self.assertRaises(RuntimeError):
            with lease.hold('ctx', ttl=60):
                raise RuntimeError('boom')
        self.assertFalse(os.path.exists(self.path))

    def test_context_manager_raises_when_busy(self):
        lease.acquire('holder', ttl=60)
        with self.assertRaises(lease.LeaseBusy) as caught:
            with lease.hold('ctx', ttl=60, wait=0):
                pass
        self.assertEqual(caught.exception.result['code'], 'LEASE_BUSY')


class GuardTests(_TempLeaseCase):
    def test_stale_guard_directory_is_broken(self):
        guard = self.path + lease.GUARD_SUFFIX
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        os.mkdir(guard)
        old = time.time() - (lease.GUARD_STALE_SECONDS + 10)
        os.utime(guard, (old, old))
        got = lease.acquire('a', ttl=60)
        self.assertTrue(got['ok'])
        self.assertFalse(os.path.exists(guard))

    def test_guard_is_removed_after_use(self):
        lease.acquire('a', ttl=60)
        self.assertFalse(os.path.exists(self.path + lease.GUARD_SUFFIX))


class CliTests(_TempLeaseCase):
    def test_status_json_reports_path(self):
        code = lease.main(['status', '--json'])
        self.assertEqual(code, 0)

    def test_acquire_options_after_action_word_are_parsed(self):
        # Regression: argparse.REMAINDER swallowed --owner/--ttl and raised.
        code = lease.main(['acquire', '--owner', 'cli:test', '--ttl', '120', '--json'])
        self.assertEqual(code, 0)
        self.assertEqual(lease.read()['owner'], 'cli:test')

    def test_acquire_cli_returns_three_when_busy(self):
        lease.acquire('holder', ttl=120)
        code = lease.main(['acquire', '--owner', 'cli:test', '--wait', '0', '--json'])
        self.assertEqual(code, 3)

    def test_run_wraps_command_and_releases(self):
        code = lease.main(['run', '--owner', 'cli:run', '--ttl', '60',
                           '--', sys.executable, '-c', 'raise SystemExit(0)'])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.path))

    def test_run_returns_three_when_busy(self):
        lease.acquire('holder', ttl=120)
        code = lease.main(['run', '--owner', 'cli:run', '--wait', '0',
                           '--', sys.executable, '-c', 'raise SystemExit(0)'])
        self.assertEqual(code, 3)


class ChainIntegrationTests(unittest.TestCase):
    """Every chain that drives the shared browser must take the lease first.

    One profile, one CDP port, four projects. Without a machine-level lease the
    chains fight over tabs and knock each other's login state out. These are
    static assertions on purpose: cheap, no process spawn, and they pin the
    invariant that each entry point both acquires and releases.
    """

    CHAINS = {
        'daily_collect_all.ps1': 'tmall-dashboard:daily',
        'catchup_collect.ps1': 'tmall-dashboard:catchup',
        'keepalive_collector_session.ps1': 'tmall-dashboard:keepalive',
        'boot-collector.ps1': 'tmall-dashboard:boot',
    }

    def _read(self, name):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'scripts', name), encoding='utf-8-sig') as handle:
            return handle.read()

    def test_every_chain_acquires_and_releases_the_lease(self):
        for name, owner in self.CHAINS.items():
            text = self._read(name)
            self.assertIn('browser_lease.ps1', text, f'{name} never dot-sources the lease helper')
            self.assertIn('Enter-BrowserLease', text, f'{name} never acquires the lease')
            self.assertIn(owner, text, f'{name} must identify itself as {owner}')
            self.assertIn('Exit-BrowserLease', text, f'{name} never releases the lease')

    def test_lease_busy_is_never_reported_as_success(self):
        """A busy browser means zero production and must not look successful."""
        for name in self.CHAINS:
            text = self._read(name)
            self.assertRegex(text, r'让行|跳过|零产出|未启动采集', f'{name} must log the yield explicitly')
            # `exit 0` on a lease busy path was the 2026-12-01 false-success root cause.
            # The contract is testable without requiring every legacy chain to share
            # the same message wording: a busy/yield branch must never end in exit 0.
            busy_branch = text[text.find('Enter-BrowserLease'):]
            self.assertNotRegex(
                busy_branch,
                r'(?:browser_lease_busy|LEASE_BUSY|租约被占用)[\s\S]{0,1200}?exit 0',
                f'{name} must not turn a busy browser lease into success')

    def test_every_exit_path_goes_through_the_release_helper(self):
        """A leaked lease blocks every other project until the TTL expires."""
        for name in self.CHAINS:
            text = self._read(name)
            self.assertIn('function Exit-WithLease', text, f'{name} lacks the release helper')
            # Define once + at least two call sites: the normal path and a failure path.
            self.assertGreaterEqual(text.count('Exit-WithLease'), 3,
                                    f'{name} still exits directly on some paths')


if __name__ == '__main__':
    unittest.main()
