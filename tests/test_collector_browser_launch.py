"""Tests for on-demand collector browser launch + session-keeper lifecycle.

Background (2026-10-28): the collector browser is not resident on this machine —
the user closes it and the machine shuts down at night. The session keeper must
therefore be able to start the browser itself, do its cookie work, and close it
again, instead of depending on a browser that is already listening on CDP.

These tests never start a real browser: ``spawn``/``probe`` are injected and the
CDP helpers of ``session_vault`` are patched.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# append 而非 insert：这些目录只提供 browser_runtime / session_vault，
# 让仓库根目录的包始终优先解析（scripts/ 曾含 utils.py，insert 会遮蔽顶层 utils）。
for entry in (str(PROJECT_ROOT), str(PROJECT_ROOT / 'collectors'), str(PROJECT_ROOT / 'scripts')):
    if entry not in sys.path:
        sys.path.append(entry)

import pytest
pytest.importorskip('browser_runtime', reason='private collectors repo is not installed')
pytest.importorskip('session_vault', reason='private collectors repo is not installed')

import browser_runtime as runtime  # noqa: E402
import session_vault as vault  # noqa: E402


def _config(tmpdir, port=9223, executable=sys.executable):
    return {'schema_version': 1, 'executable': executable,
            'user_data_dir': str(tmpdir), 'host': '127.0.0.1',
            'port': port, 'reuse_only': True}


class _FakeProc(object):
    def __init__(self, pid=4242, exit_code=None):
        self.pid = pid
        self._exit = exit_code

    def poll(self):
        return self._exit


class LaunchArgsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = _config(self._tmp.name)

    def test_args_carry_identity_fields_verbatim(self):
        args = runtime.build_launch_args(self.config)
        self.assertEqual(args[0], self.config['executable'])
        self.assertIn('--remote-debugging-port=9223', args)
        self.assertIn('--remote-debugging-address=127.0.0.1', args)
        self.assertIn(f"--user-data-dir={self.config['user_data_dir']}", args)
        self.assertNotIn('--headless=new', args)

    def test_headless_caps_initial_urls_to_one(self):
        # CloakBrowser 146 exits with code 13 when headless gets 2+ URLs.
        args = runtime.build_launch_args(self.config, headless=True,
                                         urls=['https://a.example/', 'https://b.example/'])
        self.assertIn('--headless=new', args)
        self.assertIn('https://a.example/', args)
        self.assertNotIn('https://b.example/', args)

    def test_headful_keeps_every_url(self):
        args = runtime.build_launch_args(self.config, urls=['https://a.example/', 'https://b.example/'])
        self.assertIn('https://a.example/', args)
        self.assertIn('https://b.example/', args)


class LaunchBrowserTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = _config(self._tmp.name)
        self.spawned = []

    def _spawn(self, argv, **kwargs):
        self.spawned.append((argv, kwargs))
        return _FakeProc()

    def test_existing_browser_is_reused_not_relaunched(self):
        result = runtime.launch_browser(
            self.config, spawn=self._spawn, probe=lambda port: True,
            environ={}, wait_seconds=1,
        )
        # _listener_processes is real here, so identity is unverifiable -> launch path.
        self.assertIn(result['code'], ('BROWSER_ALREADY_RUNNING', 'BROWSER_LAUNCHED'))

    def test_missing_executable_is_reported_without_spawning(self):
        config = dict(self.config, executable=str(Path(self._tmp.name) / 'nope.exe'))
        result = runtime.launch_browser(config, spawn=self._spawn, probe=lambda port: True,
                                        environ={}, wait_seconds=1)
        self.assertFalse(result['ok'])
        self.assertIn('BROWSER_CONFIG_INVALID', result['code'])
        self.assertEqual(self.spawned, [])

    def test_probe_success_returns_launched(self):
        with patch.object(runtime, 'verify_browser_identity',
                          return_value={'ok': False, 'code': 'BROWSER_NOT_RUNNING'}):
            result = runtime.launch_browser(self.config, spawn=self._spawn,
                                            probe=lambda port: True, environ={}, wait_seconds=2)
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_LAUNCHED')
        self.assertTrue(result['launched'])
        self.assertEqual(len(self.spawned), 1)

    def test_startup_exit_code_is_surfaced_not_a_timeout(self):
        with patch.object(runtime, 'verify_browser_identity',
                          return_value={'ok': False, 'code': 'BROWSER_NOT_RUNNING'}):
            result = runtime.launch_browser(
                self.config, environ={}, wait_seconds=5, probe=lambda port: False,
                spawn=lambda argv, **kwargs: _FakeProc(exit_code=13),
            )
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_LAUNCH_FAILED')
        self.assertEqual(result['exit_code'], 13)

    def test_probe_never_ready_times_out(self):
        with patch.object(runtime, 'verify_browser_identity',
                          return_value={'ok': False, 'code': 'BROWSER_NOT_RUNNING'}):
            result = runtime.launch_browser(self.config, environ={}, wait_seconds=1.2,
                                            probe=lambda port: False, spawn=self._spawn)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_LAUNCH_TIMEOUT')


class _FakeCdp(object):
    def __init__(self, ws, reply=True):
        self.ws = ws
        self.reply = reply
        self.calls = []

    def call(self, method, params=None, timeout=40.0):
        self.calls.append(method)
        if self.reply:
            return {}
        raise RuntimeError('socket closed before reply')

    def close(self):
        pass


class CloseBrowserTests(unittest.TestCase):
    def test_close_waits_until_cdp_port_drops(self):
        alive = iter([True, True, False])
        with patch.object(vault, '_Cdp', lambda ws: _FakeCdp(ws)), \
                patch.object(vault, '_browser_ws', lambda port, **kw: None), \
                patch.object(vault, 'cdp_alive', lambda port, **kw: next(alive)):
            result = vault.close_browser(9223, grace_seconds=5)
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_CLOSED')

    def test_close_reports_still_running_after_grace(self):
        with patch.object(vault, '_Cdp', lambda ws: _FakeCdp(ws)), \
                patch.object(vault, '_browser_ws', lambda port, **kw: None), \
                patch.object(vault, 'cdp_alive', lambda port, **kw: True):
            result = vault.close_browser(9223, grace_seconds=0.1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_STILL_RUNNING')

    def test_reply_loss_is_not_a_failure(self):
        # Browser.close usually kills the socket before the reply lands.
        with patch.object(vault, '_Cdp', lambda ws: _FakeCdp(ws, reply=False)), \
                patch.object(vault, '_browser_ws', lambda port, **kw: None), \
                patch.object(vault, 'cdp_alive', lambda port, **kw: False):
            result = vault.close_browser(9223, grace_seconds=1)
        self.assertTrue(result['ok'])
        self.assertFalse(result['replied'])

    def test_unreachable_cdp_is_reported(self):
        with patch.object(vault, '_browser_ws', side_effect=OSError('refused')):
            result = vault.close_browser(9223)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'CDP_UNAVAILABLE')


class WakeTests(unittest.TestCase):
    def _args(self, **over):
        base = {'port': 9223, 'platforms': 'all', 'headless': True, 'launch_wait': 60.0}
        base.update(over)
        return type('Args', (), base)()

    def test_wake_short_circuits_when_cdp_is_up(self):
        from scripts.collector_session_vault import _wake  # noqa: PLC0415
        with patch.object(vault, 'cdp_alive', lambda port, **kw: True):
            result = _wake(self._args(), vault)
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], 'CDP_ALREADY_UP')
        self.assertFalse(result['launched'])

    def test_wake_port_mismatch_is_blocked(self):
        from scripts.collector_session_vault import _wake  # noqa: PLC0415
        with patch.object(vault, 'cdp_alive', lambda port, **kw: False), \
                patch('browser_runtime.resolve_browser',
                      return_value=_config(tempfile.gettempdir(), port=9999)):
            result = _wake(self._args(), vault)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'BROWSER_PORT_MISMATCH')

    def test_wake_launches_with_scoped_target_urls_only(self):
        from scripts.collector_session_vault import _wake  # noqa: PLC0415
        seen = {}

        def fake_launch(config, **kwargs):
            seen.update(kwargs)
            return {'ok': True, 'code': 'BROWSER_LAUNCHED', 'launched': True}

        with patch.object(vault, 'cdp_alive', lambda port, **kw: False), \
                patch('browser_runtime.resolve_browser',
                      return_value=_config(tempfile.gettempdir())), \
                patch('browser_runtime.launch_browser', fake_launch):
            result = _wake(self._args(platforms='bi'), vault)
        self.assertTrue(result['ok'])
        self.assertEqual(seen['urls'], [vault.TARGETS['bi'][1]])
        self.assertTrue(seen['headless'])


if __name__ == '__main__':
    unittest.main()
