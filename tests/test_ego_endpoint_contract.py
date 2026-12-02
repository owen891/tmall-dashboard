"""采集端点契约：ego lite 的端口身份、端口解析优先级、页面内 fetch 的标签选择。

背景（2026-11-03）：采集链从 CloakBrowser（固定 9223）切到 ego lite 桌面版
（``--remote-debugging-port=9222``，有登录态）。切换后暴露出三类只能靠契约测试
守住的坑：

1. 端口不校验身份 —— 任一同机 Chromium 抢占 9222 时整链静默用错 profile；
2. 端口来源不唯一 —— 采集器里残留字面量就会连到旧端口；
3. 页面内 fetch 挑错标签 —— 挑到登录页时错误信息只剩「非 JSON」。

这些测试都不启动浏览器：端口探活、标签枚举、页面 fetch 全部注入。
"""
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(PROJECT_ROOT), str(PROJECT_ROOT / 'collectors')):
    if entry not in sys.path:
        sys.path.append(entry)

pytest.importorskip('browser_fetch', reason='private collectors repo is not installed')
pytest.importorskip('cdp_endpoint', reason='private collectors repo is not installed')
pytest.importorskip('ego_browser', reason='private collectors repo is not installed')

import browser_fetch  # noqa: E402
import cdp_endpoint  # noqa: E402
import ego_browser  # noqa: E402


# ---------- 端口身份 ----------

def test_pid_image_reads_own_process():
    image = ego_browser.pid_image(os.getpid())
    assert image.lower().startswith('python'), image


def test_pid_image_tolerates_missing_pid():
    assert ego_browser.pid_image(0) == ''
    assert ego_browser.pid_image(None) == ''


def test_app_endpoint_rejects_foreign_listener(monkeypatch):
    """9222 被别的 Chromium 占着时必须报 HIJACKED，而不是当成 ego 用。"""
    monkeypatch.setattr(ego_browser, 'app_port', lambda: 9222)
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: True)
    monkeypatch.setattr(ego_browser, 'listener_pid', lambda port: 4242)
    monkeypatch.setattr(ego_browser, 'pid_image', lambda pid: 'msedge.exe')

    live = ego_browser.app_endpoint()

    assert live['ok'] is False
    assert live['code'] == 'EGO_LITE_PORT_HIJACKED'
    assert live['listener'] == 'msedge.exe'
    assert live['port'] == 9222


def test_app_endpoint_accepts_ego_listener(monkeypatch):
    monkeypatch.setattr(ego_browser, 'app_port', lambda: 9222)
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: True)
    monkeypatch.setattr(ego_browser, 'listener_pid', lambda port: 34072)
    monkeypatch.setattr(ego_browser, 'pid_image', lambda pid: 'ego.exe')
    monkeypatch.setattr(ego_browser, 'http_json', lambda url, **kw: {
        'Browser': 'Chrome/156.0.8078.74', 'webSocketDebuggerUrl': 'ws://127.0.0.1:9222/x'})

    live = ego_browser.app_endpoint()

    assert live['ok'] is True
    assert live['code'] == 'EGO_LITE_READY'
    assert live['pid'] == 34072
    assert live['browser'] == 'Chrome/156.0.8078.74'


def test_app_endpoint_reports_missing_port(monkeypatch):
    monkeypatch.setattr(ego_browser, 'app_port', lambda: 9222)
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: False)

    live = ego_browser.app_endpoint()

    assert live['ok'] is False
    assert live['code'] == 'EGO_LITE_NO_DEBUG_PORT'


# ---------- 端口解析优先级 ----------

def test_resolve_port_explicit_reachable_wins(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9333')
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: port == 9333)
    monkeypatch.setattr(ego_browser, 'endpoint', lambda **kw: (_ for _ in ()).throw(
        AssertionError('explicit endpoint must not consult 9222')))
    assert ego_browser.resolve_port() == 9333


def test_resolve_port_explicit_unreachable_raises_without_fallback(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9333')
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: False)
    monkeypatch.setattr(ego_browser, 'endpoint', lambda **kw: (_ for _ in ()).throw(
        AssertionError('explicit endpoint must not consult 9222')))

    with pytest.raises(RuntimeError, match='CDP_ENV_UNREACHABLE'):
        ego_browser.resolve_port()


def test_cdp_endpoint_prefers_live_endpoint(monkeypatch):
    monkeypatch.delenv('TMALL_CDP_PORT', raising=False)
    monkeypatch.setattr(ego_browser, 'resolve_port', lambda ensure_running=False: 9211)
    assert cdp_endpoint.port(0) == 9211


def test_cdp_endpoint_explicit_reachable_never_uses_other_endpoint(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9333')
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: port == 9333)
    monkeypatch.setattr(ego_browser, 'resolve_port', lambda ensure_running=False: 9222)
    assert cdp_endpoint.port(0) == 9333


def test_cdp_endpoint_explicit_unreachable_fails_closed(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9333')
    monkeypatch.setattr(ego_browser, 'cdp_alive', lambda port: False)
    monkeypatch.setattr(ego_browser, 'resolve_port', lambda ensure_running=False: 9222)
    assert cdp_endpoint.port(0) == 0


def test_cdp_endpoint_falls_back_to_default(monkeypatch):
    monkeypatch.delenv('TMALL_CDP_PORT', raising=False)

    def boom(ensure_running=False):
        raise RuntimeError('CDP_UNREACHABLE')

    monkeypatch.setattr(ego_browser, 'resolve_port', boom)
    assert cdp_endpoint.port(0) == 0
    assert cdp_endpoint.port(9222) == 9222


# ---------- 页面内 fetch 的标签选择 ----------

def test_pick_tab_skips_login_and_punish_tabs(monkeypatch):
    tabs = [
        {'id': 'A', 'url': 'https://sycm.taobao.com/custom/login.htm'},
        {'id': 'B', 'url': 'https://sycm.taobao.com/portal/home.htm'},
        {'id': 'C', 'url': 'https://sycm.taobao.com/x?x5secdata=punish'},
    ]
    monkeypatch.setattr(ego_browser, 'page_targets', lambda port: tabs)
    assert browser_fetch._pick_tab(9222, 'sycm.taobao.com') == 'B'


def test_pick_tab_opens_tab_when_only_dead_tabs(monkeypatch):
    tabs = [{'id': 'A', 'url': 'https://sycm.taobao.com/custom/login.htm'}]
    opened = {}

    monkeypatch.setattr(ego_browser, 'page_targets', lambda port: tabs)

    def fake_create(port, url, background=True):
        opened['url'] = url
        return 'NEW'

    monkeypatch.setattr(ego_browser, 'create_tab', fake_create)
    assert browser_fetch._pick_tab(9222, 'sycm.taobao.com',
                                   'https://sycm.taobao.com/portal/home.htm') == 'NEW'
    assert opened['url'] == 'https://sycm.taobao.com/portal/home.htm'


def test_json_via_browser_reports_final_url_on_login_page(monkeypatch):
    monkeypatch.setattr(browser_fetch, 'fetch_text', lambda *a, **kw: (
        200, 'https://sycm.taobao.com/custom/login.htm', '<html>扫码登录</html>'))

    with pytest.raises(RuntimeError) as exc:
        browser_fetch.json_via_browser('https://sycm.taobao.com/x.json', referer=None,
                                       port=9222, retries=0)
    message = str(exc.value)
    assert 'final_url=' in message
    assert '会话已过期' in message


def test_json_via_browser_reports_risk_redirect(monkeypatch):
    monkeypatch.setattr(browser_fetch, 'fetch_text', lambda *a, **kw: (
        200, 'https://error.taobao.com/tbpc/error.html', ''))

    with pytest.raises(RuntimeError) as exc:
        browser_fetch.json_via_browser('https://sycm.taobao.com/x.json', port=9222, retries=0)
    assert '被风控重定向' in str(exc.value)


# ---------- 9333 隔离实例不得触碰 9222 的 ego_space ----------

def test_isolated_auto_login_uses_9333_cdp_without_ego_space(monkeypatch):
    import json
    from types import SimpleNamespace
    import scripts.auto_login_wanxiangtai as auto_login

    calls = []
    fake_ego = SimpleNamespace(
        available=lambda: calls.append('available') or True,
        page_for=lambda url: calls.append(('page_for', url)) or {'target_id': 'USER-WINDOW'},
    )
    monkeypatch.setitem(sys.modules, 'ego_space', fake_ego)
    monkeypatch.setattr(auto_login, 'CDP_PORT', 9333)
    monkeypatch.setattr(auto_login, 'get_browser_ws', lambda: 'ws://127.0.0.1:9333/devtools/browser/fake')

    class FakeWebSocket:
        def __init__(self):
            self.sent = None
            self.closed = False

        def send(self, payload):
            self.sent = json.loads(payload)

        def recv(self):
            return json.dumps({'id': 1, 'result': {'targetId': 'ISOLATED-TAB'}})

        def close(self):
            self.closed = True

    fake_ws = FakeWebSocket()
    monkeypatch.setattr(auto_login.websocket, 'create_connection', lambda *a, **kw: fake_ws)

    assert auto_login.create_tab('https://one.alimama.com/') == 'ISOLATED-TAB'
    assert calls == []
    assert fake_ws.sent['method'] == 'Target.createTarget'
    assert fake_ws.sent['params']['background'] is True
    assert fake_ws.closed is True


def test_fetch_text_9333_stays_on_isolated_cdp(monkeypatch):
    import json
    from types import SimpleNamespace

    ego_calls = []
    fake_ego = SimpleNamespace(
        available=lambda: ego_calls.append('available') or True,
        fetch_text=lambda *a, **kw: ego_calls.append('fetch_text') or (200, 'user-window', '{}'),
    )
    monkeypatch.setitem(sys.modules, 'ego_space', fake_ego)
    seen = {}

    def fake_pick_tab(port, host, referer=None):
        seen['pick'] = (port, host, referer)
        return 'ISOLATED-TAB'

    class FakeCdp:
        def __init__(self, port):
            seen['cdp_port'] = port

        def attach(self, target_id):
            seen['attached'] = target_id
            return self

        def call(self, method, params=None, timeout=None):
            assert method == 'Runtime.evaluate'
            return {'result': {'value': json.dumps({
                'status': 200,
                'url': 'https://sycm.taobao.com/isolated.json',
                'text': '{"ok":true}',
            })}}

    monkeypatch.setattr(browser_fetch, '_pick_tab', fake_pick_tab)
    monkeypatch.setattr(ego_browser, 'Cdp', FakeCdp)

    result = browser_fetch.fetch_text(
        'https://sycm.taobao.com/isolated.json', port=9333, referer='https://sycm.taobao.com/'
    )

    assert result == (200, 'https://sycm.taobao.com/isolated.json', '{"ok":true}')
    assert ego_calls == []
    assert seen['cdp_port'] == 9333
    assert seen['attached'] == 'ISOLATED-TAB'
