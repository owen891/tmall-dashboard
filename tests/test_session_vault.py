"""Regression tests for ``collectors/session_vault.py`` (2026-10-28 login persistence).

Every collection target on this machine authenticates with *session* cookies
(``expires = -1``), and Chrome drops those on exit — which is why every reboot
cost a fresh scan-code login. The vault snapshots those cookies into a
DPAPI-protected file and can rewrite their expiry so the profile keeps them.

These tests are filesystem-only: no CDP connection, no browser, no network.
The DPAPI calls are replaced by an identity function so the suite runs on any
Windows session without touching the real credential store.
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
COLLECTORS_DIR = PROJECT_ROOT / 'collectors'
for entry in (str(PROJECT_ROOT), str(COLLECTORS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import pytest
pytest.importorskip('session_vault', reason='private collectors repo is not installed')

import session_vault as vault  # noqa: E402


def _identity(data):
    return data


def _fake_dpapi(data, unprotect=False):
    """Stand-in for CryptProtectData/CryptUnprotectData.

    The real DPAPI call is bound to the logged-on user; substituting it keeps the
    suite hermetic and lets the vault format be asserted byte for byte.
    """
    return data


class _TempVaultCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        for patcher in (patch.object(vault, 'VAULT_DIR', self.dir),
                        patch.object(vault._secure, 'dpapi', _fake_dpapi)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _cookie(self, name, domain='.taobao.com', expires=-1, value='v'):
        cookie = {'name': name, 'value': value, 'domain': domain, 'path': '/',
                  'secure': True, 'httpOnly': True}
        if expires is not None:
            cookie['expires'] = expires
        return cookie


class ScopeTests(unittest.TestCase):
    def test_suffix_match_includes_subdomains_only(self):
        self.assertTrue(vault._in_scope('.taobao.com', ('taobao.com',)))
        self.assertTrue(vault._in_scope('.sycm.taobao.com', ('taobao.com',)))
        self.assertTrue(vault._in_scope('taobao.com', ('taobao.com',)))
        self.assertFalse(vault._in_scope('.notataobao.com', ('taobao.com',)))
        self.assertFalse(vault._in_scope('.tmall.com', ('taobao.com',)))

    def test_bi_scope_is_ecbis_only(self):
        self.assertTrue(vault._in_scope('.biprodapi.ecbis.cn', vault.DOMAIN_SCOPES['bi']))
        self.assertFalse(vault._in_scope('.taobao.com', vault.DOMAIN_SCOPES['bi']))


class ScrubTests(unittest.TestCase):
    def test_scrub_keeps_replayable_fields_only(self):
        raw = {'name': 'unb', 'value': '1', 'domain': '.taobao.com', 'path': '/',
               'secure': True, 'httpOnly': True, 'expires': -1, 'session': True,
               'size': 3, 'priority': 'Medium', 'sameParty': False,
               'unknownField': 'drop-me'}
        scrubbed = vault._scrub(raw)
        self.assertEqual(scrubbed['name'], 'unb')
        self.assertNotIn('unknownField', scrubbed)
        self.assertNotIn('size', scrubbed)
        # A session cookie has no positive expiry, so none is emitted; restoring
        # it without ``expires`` would make CDP persist it as a session cookie.
        self.assertNotIn('expires', scrubbed)
        self.assertEqual(scrubbed['priority'], 'Medium')

    def test_to_param_omits_non_positive_expiry(self):
        param = vault._to_param(vault._scrub(self._cookie_dict(expires=-1)))
        self.assertNotIn('expires', param)
        param = vault._to_param(vault._scrub(self._cookie_dict(expires=1234)))
        self.assertEqual(param['expires'], 1234)

    def _cookie_dict(self, expires):
        return {'name': 'unb', 'value': '1', 'domain': '.taobao.com',
                'path': '/', 'secure': True, 'httpOnly': True, 'expires': expires}


class VaultRoundTripTests(_TempVaultCase):
    def test_save_then_load_round_trips(self):
        cookie = vault._scrub(self._cookie('unb', value='42'))
        now = time.time()
        path = vault.save_vault('sycm', [cookie], now=now, protect=_identity)
        self.assertTrue(path.exists())
        loaded = vault.load_vault('sycm', unprotect=_identity)
        self.assertEqual(loaded['cookies'], [cookie])
        self.assertAlmostEqual(loaded['exported_at_epoch'], now, places=3)

    def test_plaintext_never_hits_disk(self):
        path = vault.save_vault('sycm', [vault._scrub(self._cookie('unb', value='secret'))],
                                protect=_identity)
        envelope = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(envelope['protection'], 'windows-user-dpapi')
        self.assertNotIn('secret', path.read_text(encoding='utf-8'))

    def test_vault_age_is_seconds_since_export(self):
        now = time.time()
        vault.save_vault('sycm', [vault._scrub(self._cookie('unb'))],
                         now=now - 7200, protect=_identity)
        self.assertAlmostEqual(vault.vault_age('sycm', now=now), 7200, delta=1)

    def test_foreign_envelope_version_is_rejected(self):
        path = self.dir / 'sycm.dpapi.json'
        path.write_text(json.dumps({'version': 99, 'protection': 'windows-user-dpapi',
                                    'payload': ''}), encoding='utf-8')
        with self.assertRaises(vault._secure.SessionBlocked):
            vault.load_vault('sycm', unprotect=_identity)

    def test_unknown_format_protection_is_rejected(self):
        path = self.dir / 'sycm.dpapi.json'
        path.write_text(json.dumps({'version': 1, 'protection': 'plaintext',
                                    'payload': ''}), encoding='utf-8')
        with self.assertRaises(vault._secure.SessionBlocked):
            vault.load_vault('sycm', unprotect=_identity)


class CaptureTests(_TempVaultCase):
    def test_capture_filters_by_scope_and_sorts_expired_out(self):
        now = time.time()
        cookies = [
            self._cookie('unb', domain='.taobao.com'),
            self._cookie('JSESSIONID', domain='.sycm.taobao.com'),
            self._cookie('BI-token', domain='.ecbis.cn'),
            self._cookie('dead', domain='.taobao.com', expires=now - 60),
        ]
        result = vault.capture('sycm', cookies=cookies)
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], 'VAULT_SAVED')
        self.assertEqual(result['cookie_count'], 2)          # taobao + sycm
        self.assertEqual(result['expired_dropped'], 1)
        saved = vault.load_vault('sycm', unprotect=_identity)['cookies']
        self.assertEqual({c['name'] for c in saved}, {'unb', 'JSESSIONID'})

    def test_capture_without_matching_cookies_reports_reason(self):
        result = vault.capture('sycm', cookies=[self._cookie('x', domain='.example.com')])
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'NO_COOKIES_IN_SCOPE')
        self.assertFalse((self.dir / 'sycm.dpapi.json').exists())

    def test_unknown_platform_is_rejected(self):
        self.assertEqual(vault.capture('nope', cookies=[]), 
                         {'ok': False, 'code': 'UNKNOWN_PLATFORM'})


class RestoreTests(_TempVaultCase):
    def test_missing_vault_reports_VAULT_MISSING(self):
        result = vault.restore('sycm', port=1)
        self.assertEqual(result['code'], 'VAULT_MISSING')

    def test_fully_expired_vault_never_opens_a_connection(self):
        now = time.time()
        vault.save_vault('sycm', [self._cookie('unb', expires=now - 10)], protect=_identity)
        result = vault.restore('sycm', port=1)
        self.assertEqual(result['code'], 'VAULT_ALL_EXPIRED')


class HardenSemanticsTests(unittest.TestCase):
    """``harden`` is the part that makes a restart survivable, so pin its rules."""

    def test_only_session_cookies_are_extended(self):
        now = time.time()
        future = now + 100 * 86400
        cookies = [
            {'name': 'unb', 'value': '1', 'domain': '.taobao.com', 'path': '/',
             'expires': -1},
            {'name': 'cna', 'value': '2', 'domain': '.taobao.com', 'path': '/',
             'expires': future},
            {'name': 'gone', 'value': '3', 'domain': '.taobao.com', 'path': '/',
             'expires': now - 60},
        ]
        written = []

        class _FakeCdp:
            def __init__(self, ws):
                pass

            def call(self, method, params=None, timeout=40.0):
                written.extend(params['cookies'])
                return {}

            def close(self):
                pass

        with patch.object(vault, '_Cdp', _FakeCdp), \
                patch.object(vault, '_browser_ws', lambda port: None):
            result = vault.harden('sycm', cookies=cookies, days=30)
        self.assertTrue(result['ok'])
        names = [c['name'] for c in written]
        self.assertEqual(names, ['unb'])          # already-persistent + expired skipped
        self.assertAlmostEqual(written[0]['expires'], now + 30 * 86400, delta=30)


class ProbeMarkerTests(unittest.TestCase):
    def test_every_login_marker_is_a_login_signal(self):
        # A marker list that misses the real redirect silently reports LOGGED_IN.
        for marker in ('login.htm', '/login', '#/login', 'passport.taobao.com'):
            self.assertIn(marker, vault.LOGIN_MARKERS)

    def test_targets_cover_all_scoped_platforms(self):
        self.assertIn('sycm', vault.TARGETS)
        self.assertIn('wanxiangtai', vault.TARGETS)
        for platform, (host, url) in vault.TARGETS.items():
            self.assertIn(host, url, platform)


class _FakeBrowserCdp:
    """Browser-level flatten session: records the sessionId on every call."""

    instances = []

    def __init__(self, ws):
        self.ws = ws
        self.session_id = ''
        self.calls = []
        self.__class__.instances.append(self)

    def call(self, method, params=None, timeout=40.0):
        self.calls.append((method, params, self.session_id))
        if method == 'Target.attachToTarget':
            return {'sessionId': 'SESSION-1'}
        if method == 'Runtime.evaluate':
            return {'result': {'type': 'object', 'value': {
                'href': 'https://sycm.taobao.com/portal/home.htm',
                'text': '生意参谋首页',
            }}}
        return {}

    def close(self):
        pass


class FlattenedProbeTests(unittest.TestCase):
    """Probe must attach through the browser endpoint, not the tab's own socket.

    Measured 2026-10-28: a direct `webSocketDebuggerUrl` connection to a
    backgrounded tab times out without a single frame (10s
    WebSocketTimeoutException, twice), while `Target.attachToTarget` on the
    browser endpoint answers `Runtime.evaluate` in 0.0s. Reaching for the page
    socket therefore reports PROBE_FAILED on a perfectly logged-in tab, which
    the keepalive chain then surfaces as "needs manual login".
    """

    def setUp(self):
        _FakeBrowserCdp.instances = []

    def _run(self, tabs):
        with patch.object(vault, '_http_json', lambda url, timeout=10.0: tabs), \
                patch.object(vault, '_browser_ws', lambda port: object()), \
                patch.object(vault, '_Cdp', _FakeBrowserCdp), \
                patch.object(vault.time, 'sleep', lambda seconds: None):
            return vault.probe('sycm', port=9223)

    def test_probe_attaches_by_target_id_and_reuses_the_session(self):
        result = self._run([{'id': 'TAB-1', 'type': 'page',
                             'url': 'https://sycm.taobao.com/portal/home.htm',
                             'webSocketDebuggerUrl': 'ws://never-used'}])
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['code'], 'LOGGED_IN')
        calls = _FakeBrowserCdp.instances[0].calls
        self.assertEqual(calls[0][0], 'Target.attachToTarget')
        self.assertEqual(calls[0][1], {'targetId': 'TAB-1', 'flatten': True})
        # Runtime.evaluate must go out on the flattened session, else the browser
        # endpoint answers for the wrong target.
        evaluate = next(c for c in calls if c[0] == 'Runtime.evaluate')
        self.assertEqual(evaluate[2], 'SESSION-1')

    def test_probe_reports_probe_failed_when_attach_is_refused(self):
        class _NoSession(_FakeBrowserCdp):
            def call(self, method, params=None, timeout=40.0):
                if method == 'Target.attachToTarget':
                    return {}
                return {}

        with patch.object(vault, '_http_json', lambda url, timeout=10.0:
                          [{'id': 'TAB-1', 'type': 'page',
                            'url': 'https://sycm.taobao.com/portal/home.htm'}]), \
                patch.object(vault, '_browser_ws', lambda port: object()), \
                patch.object(vault, '_Cdp', _NoSession):
            result = vault.probe('sycm', port=9223)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'PROBE_FAILED')

    def test_probe_still_reports_login_required(self):
        class _LoginPage(_FakeBrowserCdp):
            def call(self, method, params=None, timeout=40.0):
                self.calls.append((method, params, self.session_id))
                if method == 'Target.attachToTarget':
                    return {'sessionId': 'SESSION-1'}
                return {'result': {'value': {
                    'href': 'https://sycm.taobao.com/custom/login.htm',
                    'text': '账号登录',
                }}}

        with patch.object(vault, '_http_json', lambda url, timeout=10.0:
                          [{'id': 'TAB-1', 'type': 'page',
                            'url': 'https://sycm.taobao.com/portal/home.htm'}]), \
                patch.object(vault, '_browser_ws', lambda port: object()), \
                patch.object(vault, '_Cdp', _LoginPage):
            result = vault.probe('sycm', port=9223)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'LOGIN_REQUIRED')
        self.assertIn(result['marker'], vault.LOGIN_MARKERS)


if __name__ == '__main__':
    unittest.main()
