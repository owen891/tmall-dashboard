"""CLI wrapper for ``collectors/session_vault.py`` (capture / restore / status / verify).

Background (2026-10-28): every collection target on this machine authenticates
with *session* cookies only, and Chrome deletes session cookies on exit. The
vault snapshots them while a session is live and writes them back after the
browser restarts, so a reboot no longer costs a fresh scan-code login.

The script never logs in and never navigates a tab unless ``verify --navigate``
is passed; it only moves cookies in and out of the encrypted vault.

Usage:
    python scripts/collector_session_vault.py status   [--platforms all]
    python scripts/collector_session_vault.py capture  [--platforms all]
    python scripts/collector_session_vault.py restore  [--platforms all]
    python scripts/collector_session_vault.py verify   [--platforms all] [--navigate]

Exit codes:
    0  every requested platform is fine
    22 at least one platform needs a human login
    21 browser/CDP or vault unreadable
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_COLLECTORS_DIR = os.environ.get('TMALL_COLLECTORS_DIR',
                                os.path.join(_PROJECT_ROOT, 'collectors'))
if _COLLECTORS_DIR not in sys.path:
    sys.path.insert(0, _COLLECTORS_DIR)

ALL_PLATFORMS = ('sycm', 'wanxiangtai', 'bi')


def _platforms(raw: str) -> list:
    if raw.strip() in ('', 'all'):
        return list(ALL_PLATFORMS)
    return [p.strip() for p in raw.split(',') if p.strip()]


def _module():
    import session_vault  # noqa: PLC0415 - resolved after sys.path setup
    return session_vault


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Collector login-state vault')
    parser.add_argument('action',
                        choices=('status', 'capture', 'restore', 'verify', 'harden', 'keepalive'))
    parser.add_argument('--platforms', default='all')
    parser.add_argument('--port', type=int, default=int(os.environ.get('TMALL_CDP_PORT', '0') or 0),
                        help='CDP port; 0 = ask browser_runtime for the live endpoint (ego rotates ports)')
    parser.add_argument('--days', type=int, default=30,
                        help='harden/keepalive: session cookie expiry to write back')
    parser.add_argument('--navigate', action='store_true',
                        help='verify/keepalive: reload the target URL in its tab before checking')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--wake', action='store_true',
                        help='keepalive: start the collector browser when CDP is down')
    parser.add_argument('--close', action='store_true',
                        help='keepalive: close the browser afterwards if this run started it')
    parser.add_argument('--headless', action='store_true',
                        help='wake: launch without a visible window')
    parser.add_argument('--mode', choices=('auto', 'headless', 'offscreen', 'headed'), default='auto',
                        help='wake: auto follows the escalation state in data/browser-mode.json')
    parser.add_argument('--launch-wait', type=float, default=90.0,
                        help='wake: seconds to wait for CDP after launching')
    parser.add_argument('--escalate-minutes', type=float, default=120.0,
                        help='keepalive: minutes to keep a visible window after a login is needed')
    parser.add_argument('--no-escalate', action='store_true',
                        help='keepalive: never switch the next launch to a visible window')
    args = parser.parse_args(argv)
    args.port = _live_port(args.port)

    try:
        vault = _module()
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({'ok': False, 'code': 'VAULT_IMPORT_FAILED', 'error': str(exc)[:200]}))
        return 21

    if args.action == 'keepalive':
        return _keepalive(vault, args)

    results, failed = {}, 0
    for platform in _platforms(args.platforms):
        try:
            if args.action == 'capture':
                item = vault.capture(platform, args.port)
            elif args.action == 'restore':
                item = vault.restore(platform, args.port)
            elif args.action == 'harden':
                item = vault.harden(platform, args.port, days=args.days)
            elif args.action == 'verify':
                item = vault.probe(platform, args.port, navigate=args.navigate)
            else:
                item = _status(vault, platform, args.port)
        except Exception as exc:  # noqa: BLE001 - one platform must not abort the rest
            item = {'ok': False, 'code': 'ACTION_FAILED', 'platform': platform,
                    'error': str(exc)[:200]}
        results[platform] = item
        if not item.get('ok'):
            failed += 1

    payload = {'ok': failed == 0, 'action': args.action, 'platforms': results}
    print(json.dumps(payload, ensure_ascii=not args.json, indent=None if args.json else 2))
    if failed == 0:
        return 0
    return 22 if any(v.get('code') in ('LOGIN_REQUIRED', 'VAULT_MISSING', 'VAULT_ALL_EXPIRED')
                     for v in results.values()) else 21


def _runtime():
    """browser_runtime lives beside this script; import it after sys.path setup."""
    _scripts_dir = os.path.dirname(os.path.abspath(__file__))
    if _scripts_dir not in sys.path:
        sys.path.insert(0, _scripts_dir)
    import browser_runtime  # noqa: PLC0415
    return browser_runtime


def _live_port(requested: int) -> int:
    """Port to talk to right now.

    ego runs Chrome with ``--remote-debugging-port=0``, so the real port changes on
    every restart and a value passed in from PowerShell (or left over in the
    environment) goes stale. ``requested <= 0`` therefore means "ask
    browser_runtime", which resolves the live ego endpoint or the configured
    CloakBrowser port.
    """
    if int(requested or 0) > 0:
        return int(requested)
    try:
        return int(_runtime().resolve_browser(_PROJECT_ROOT).get('port') or 0)
    except Exception:  # noqa: BLE001 - a broken config must surface as port 0, not a traceback
        return 0


def _mode(vault):
    """collectors/browser_mode.py - escalation state shared with the PS1 wrappers."""
    import browser_mode  # noqa: PLC0415 - sys.path already carries collectors/
    return browser_mode


def _backend():
    """Resolved browser backend ('ego' | 'chrome'); 解析失败按 chrome 处理。"""
    try:
        return str(_runtime().resolve_browser(_PROJECT_ROOT).get('backend') or 'chrome')
    except Exception:  # noqa: BLE001 - 配置坏了不该在这里炸，交给后面的 wake 报错
        return 'chrome'


def _launch_plan(args, vault):
    """Resolve the requested mode onto headless/offscreen flags.

    ``--headless`` keeps its old meaning (force headless); the default ``auto``
    follows the escalation state so a pending manual login keeps a window open
    until somebody handles it.
    """
    if args.headless:
        return {'mode': 'headless', 'headless': True, 'offscreen': False, 'reason': 'cli-headless'}
    try:
        return _mode(vault).launch_flags(_PROJECT_ROOT)
    except Exception as exc:  # noqa: BLE001 - a broken state file must not block a wake
        return {'mode': 'headless', 'headless': True, 'offscreen': False,
                'reason': 'mode-state-unavailable', 'error': str(exc)[:120]}


def _wake(args, vault):
    """Bring CDP up when nothing is listening, so the keeper no longer needs a resident browser."""
    live = _live_port(args.port)
    if live and vault.cdp_alive(live):
        args.port = live
        return {'ok': True, 'code': 'CDP_ALREADY_UP', 'launched': False, 'port': live}
    try:
        runtime = _runtime()
        config = runtime.resolve_browser(_PROJECT_ROOT)
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'code': 'BROWSER_CONFIG_INVALID', 'error': str(exc)[:200]}
    # 只有固定端口的后端（CloakBrowser）才要求「配置端口 == 请求端口」；ego 的端口
    # 是启动之后才协商出来的，拿旧端口比会永远 BROWSER_PORT_MISMATCH。
    if config.get('backend', 'chrome') != 'ego' and int(config['port']) != int(args.port):
        return {'ok': False, 'code': 'BROWSER_PORT_MISMATCH',
                'config_port': config['port'], 'requested_port': args.port}
    plan = _launch_plan(args, vault)
    targets = [vault.TARGETS[p][1] for p in _platforms(args.platforms) if p in vault.TARGETS]
    result = runtime.launch_browser(config, headless=plan['headless'],
                                    offscreen=plan.get('offscreen', False),
                                    urls=targets, wait_seconds=args.launch_wait)
    result.setdefault('launched', False)
    result['mode_plan'] = plan
    # 拉起后端口可能已经变了：后续 capture/restore/probe 必须用新端口。
    live = _live_port(0)
    if live:
        args.port = live
        result['port'] = live
    return result


def _keepalive(vault, args) -> int:
    """One pass of the session keeper: prove login, harden cookies, re-snapshot vault.

    Order matters. ``probe`` decides whether the session is still live; hardening
    only happens for a live session (a dead one must keep its LOGIN_REQUIRED state
    instead of being papered over with stale cookies), and the vault is written
    last so it always holds the freshest values the server just accepted.
    """
    out = {'ok': True, 'action': 'keepalive', 'platforms': {}}
    wake = None
    started_here = False
    if args.wake:
        wake = _wake(args, vault)
        started_here = bool(wake.get('launched'))
        out['wake'] = wake
        if not wake.get('ok'):
            out['ok'] = False
            out['code'] = wake.get('code')
            out['need_manual_login'] = []
            print(json.dumps(out, ensure_ascii=not args.json, indent=None if args.json else 2))
            return 21
    elif not vault.cdp_alive(args.port):
        out['ok'] = False
        out['code'] = 'CDP_UNAVAILABLE'
        out['need_manual_login'] = []
        print(json.dumps(out, ensure_ascii=not args.json, indent=None if args.json else 2))
        return 21

    need_login = []
    if started_here:
        # Fresh process we just started: the profile may be empty or have lost the
        # session, and there is nothing newer in memory to overwrite, so seeding the
        # vault back is safe *only* in this case (never into a live session the
        # user has been using: that would push stale cookie2 over a fresh one).
        try:
            out['restore'] = {p: vault.restore(p, args.port)
                              for p in _platforms(args.platforms)}
        except Exception as exc:  # noqa: BLE001
            out['restore'] = {'ok': False, 'code': 'RESTORE_FAILED', 'error': str(exc)[:200]}
    try:
        for platform in _platforms(args.platforms):
            item = {'ok': False, 'platform': platform}
            try:
                live = vault.probe(platform, args.port, navigate=args.navigate)
                item['login'] = live.get('code')
                if not live.get('ok'):
                    item['code'] = live.get('code')
                    need_login.append(platform)
                    out['platforms'][platform] = item
                    out['ok'] = False
                    continue
                item['harden'] = vault.harden(platform, args.port, days=args.days)
                item['capture'] = vault.capture(platform, args.port)
                if platform == 'bi':
                    item['bi_store'] = vault.refresh_bi_store(args.port)
                item['ok'] = bool(item['harden'].get('ok') and item['capture'].get('ok'))
                item['code'] = 'KEEPALIVE_OK' if item['ok'] else 'KEEPALIVE_PARTIAL'
            except Exception as exc:  # noqa: BLE001
                item['code'] = 'ACTION_FAILED'
                item['error'] = str(exc)[:200]
            if not item['ok']:
                out['ok'] = False
            out['platforms'][platform] = item
    finally:
        # Only close what this run started: a browser the human or the 09:00
        # collection opened must survive, it is being used for something else.
        # A run that found a dead session must also leave its window open --
        # closing it right after escalating to a visible window would take the
        # login page away before anybody could scan the code.
        if args.close and started_here:
            if need_login:
                out['close'] = {'ok': True, 'code': 'CLOSE_SKIPPED_NEEDS_HUMAN',
                                'kept_open_for': list(need_login)}
            else:
                out['close'] = vault.close_browser(args.port)

    out['need_manual_login'] = need_login
    # Headless-first policy: a platform that cannot be proven logged in means a
    # human has to scan a code. Escalate the *next* launch to a visible window for
    # a bounded window so it does not flip back to headless before anyone notices,
    # and drop back to headless as soon as every platform is proven live again.
    if not args.no_escalate:
        try:
            mode = _mode(vault)
            backend = _backend()
            if backend == 'ego':
                # ego lite 本身就是用户看得见的窗口，没有「无头→有头」可升级。
                # 以前这里会写一条 120 分钟的 headed 粘滞，实际什么也改变不了，
                # 只是让下一轮 keeper 以为要等人工。
                out['escalation'] = {'ok': True, 'code': 'ESCALATION_NOT_APPLICABLE',
                                     'backend': backend,
                                     'reason': 'ego 窗口一直可见，无需升级模式'}
            elif need_login:
                out['escalation'] = mode.escalate('login-required:' + ','.join(need_login),
                                                  minutes=args.escalate_minutes)
            elif out.get('ok'):
                out['escalation'] = mode.reset('all-platforms-logged-in')
        except Exception as exc:  # noqa: BLE001
            out['escalation'] = {'ok': False, 'code': 'MODE_STATE_FAILED', 'error': str(exc)[:160]}
    # A headless process cannot show a login page. If this run started the browser
    # headless and a human is now needed, hand over a visible window on the first
    # failing platform instead of leaving an invisible one behind.
    if need_login and started_here and not args.no_escalate and _backend() != 'ego':
        plan = (out.get('wake') or {}).get('mode_plan') or {}
        if plan.get('headless'):
            out['handover'] = _handover_to_headed(vault, args, need_login[0])
    print(json.dumps(out, ensure_ascii=not args.json, indent=None if args.json else 2))
    if not need_login:
        return 0
    return 22


def _handover_to_headed(vault, args, platform: str) -> dict:
    """Close the invisible process and reopen a visible one on the login page."""
    try:
        closed = vault.close_browser(args.port)
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'code': 'HANDOVER_CLOSE_FAILED', 'error': str(exc)[:200]}
    if not closed.get('ok'):
        # Still shutting down; relaunching now would collide on the profile lock.
        return {'ok': False, 'code': 'HANDOVER_DEFERRED', 'close': closed,
                'hint': '下一次保活会以可见窗口拉起'}
    try:
        runtime = _runtime()
        config = runtime.resolve_browser(_PROJECT_ROOT)
        target = vault.TARGETS.get(platform, (None, vault.TARGETS['sycm'][1]))[1]
        relaunched = runtime.launch_browser(config, headless=False, urls=[target],
                                            wait_seconds=args.launch_wait)
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'code': 'HANDOVER_LAUNCH_FAILED', 'error': str(exc)[:200]}
    relaunched['platform'] = platform
    relaunched['url'] = vault.TARGETS.get(platform, (None, ''))[1]
    return relaunched


def _status(vault, platform: str, port: int) -> dict:
    item = {'ok': False, 'platform': platform}
    try:
        item['vault_age_hours'] = round(vault.vault_age(platform) / 3600, 1)
        item['vault_cookies'] = len(vault.load_vault(platform)['cookies'])
    except FileNotFoundError:
        item['code'] = 'VAULT_MISSING'
        return item
    except Exception as exc:  # noqa: BLE001
        item['code'] = 'VAULT_UNREADABLE'
        item['error'] = str(exc)[:200]
        return item
    live = vault.probe(platform, port)
    item['code'] = live.get('code')
    item['href'] = live.get('href')
    item['ok'] = bool(live.get('ok'))
    return item


if __name__ == '__main__':
    sys.exit(main())
