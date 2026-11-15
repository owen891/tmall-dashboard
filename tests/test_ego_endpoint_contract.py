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

def test_cdp_endpoint_prefers_live_endpoint(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9999')
    monkeypatch.setattr(ego_browser, 'resolve_port', lambda ensure_running=False: 9211)
    assert cdp_endpoint.port(0) == 9211


def test_cdp_endpoint_falls_back_to_env(monkeypatch):
    monkeypatch.setenv('TMALL_CDP_PORT', '9250')

    def boom(ensure_running=False):
        raise RuntimeError('CDP_UNREACHABLE')

    monkeypatch.setattr(ego_browser, 'resolve_port', boom)
    assert cdp_endpoint.port(0) == 9250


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
