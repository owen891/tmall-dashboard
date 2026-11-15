"""Explicit collector browser selection and listener ownership; never launches UI.

2026-11-03：采集浏览器切到 ego（``"backend": "ego"``）。

    CloakBrowser 固定监听 9223，ego 用 ``--remote-debugging-port=0`` 由 Chrome 协商
    端口，真实端口写在 ``%LOCALAPPDATA%\\ego-lite-linux\\browser.json``，每次重启都
    可能变化。于是这里多两件事：

    * ``resolve_browser()`` 对 ego 后端从 ego 的 state 解析 executable / profile /
      port，而不是要求 data/collector-browser.json 写死这三项；
    * ``--action endpoint`` 输出「当前活着的 CDP 端点」，PS 侧据此注入
      ``TMALL_CDP_PORT``，所有读该环境变量的采集器自动跟着 ego 走。
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


class BrowserConfigurationError(ValueError):
    pass


def _ego_browser():
    """Import collectors/ego_browser without assuming the caller's sys.path."""
    root = Path(__file__).resolve().parents[1]
    for candidate in (root / 'collectors', root):
        text = str(candidate)
        if text not in sys.path:
            sys.path.insert(0, text)
    import ego_browser
    return ego_browser


def resolve_browser(root, *, environ=None):
    env = os.environ if environ is None else environ
    record = Path(root) / 'data/collector-browser.json'
    config = {}
    if record.exists():
        try:
            config = json.loads(record.read_text(encoding='utf-8-sig'))
            if not isinstance(config, dict) or type(config.get('schema_version')) is not int or config['schema_version'] != 1:
                raise ValueError('schema_version must be 1')
            required = {'host', 'port', 'reuse_only'}
            if config.get('backend', 'chrome') == 'chrome':
                required |= {'executable', 'user_data_dir'}
            if not required <= config.keys():
                raise ValueError('missing browser fields')
        except (OSError, ValueError, TypeError) as exc:
            raise BrowserConfigurationError('BROWSER_CONFIG_INVALID') from exc
    elif not (env.get('TMALL_CHROME_PATH') and env.get('TMALL_CHROME_PROFILE')):
        raise BrowserConfigurationError('BROWSER_CONFIG_REQUIRED: explicitly select a browser and profile')
    defaults = {'schema_version': 1, 'backend': 'chrome', 'host': '127.0.0.1', 'port': 9223,
                'reuse_only': True}
    defaults.update(config)
    config = defaults
    if config.get('backend') not in ('chrome', 'ego'):
        raise BrowserConfigurationError('BROWSER_CONFIG_INVALID: backend must be chrome or ego')
    if config['backend'] == 'ego':
        # ego 的 identity 归它自己的 state 文件管：executable / profile / port 从
        # browser.json 取（浏览器没在跑时取上次的值，由 identity 动作报告 EGO_NOT_RUNNING）。
        ego = _ego_browser()
        live = ego.endpoint()
        state = ego.browser_state()
        config['host'] = '127.0.0.1'
        config['reuse_only'] = True
        if live['ok']:
            config['executable'] = live['executable']
            config['user_data_dir'] = live['user_data_dir']
            config['port'] = live['port']
        else:
            # 2026-11-12：browser.json 只在「插件运行时实例」存在，桌面版场景下
            # 常年缺席 —— 以前这里兜成空串，resolve 直接 BROWSER_CONFIG_INVALID，
            # 按需拉起（launch_browser → ego.ensure）永远走不到，9222 没起时
            # 看板链只能整轮 exit 21。桌面版的 exe/profile 是固定路径，直接用
            # app_exe()/app_profile_dir() 兜底；identity 校验用的是同源函数，
            # 拉起后端口以 ego.endpoint() 实测为准。
            config['executable'] = (config.get('executable') or state.get('binary')
                                    or str(ego.app_exe() or ''))
            config['user_data_dir'] = (config.get('user_data_dir') or state.get('profileDir')
                                       or str(ego.app_profile_dir()))
            config['port'] = state.get('port') or config['port']
    for key, name in [('executable', 'TMALL_CHROME_PATH'), ('user_data_dir', 'TMALL_CHROME_PROFILE'),
                      ('host', 'TMALL_CDP_HOST'), ('port', 'TMALL_CDP_PORT')]:
        if name in env and config['backend'] == 'chrome':
            config[key] = env[name]
    if 'TMALL_CHROME_REUSE_ONLY' in env:
        value = env['TMALL_CHROME_REUSE_ONLY']
        if value not in ('0', '1'):
            raise BrowserConfigurationError('BROWSER_CONFIG_INVALID: reuse override must be 0 or 1')
        config['reuse_only'] = value == '1'
    try:
        if type(config['port']) is bool or not str(config['port']).isdigit():
            raise ValueError('port')
        config['port'] = int(config['port'])
        if not 1 <= config['port'] <= 65535 or config['host'] != '127.0.0.1' or type(config['reuse_only']) is not bool:
            raise ValueError('endpoint')
        for name, directory in [('executable', False), ('user_data_dir', True)]:
            value = config.get(name)
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError('path')
            if not (Path(value).is_dir() if directory else Path(value).is_file()):
                raise ValueError('path missing')
    except (ValueError, TypeError, OSError) as exc:
        raise BrowserConfigurationError('BROWSER_CONFIG_INVALID: invalid path or endpoint') from exc
    return {name: config[name] for name in
            ('schema_version', 'backend', 'executable', 'user_data_dir', 'host', 'port', 'reuse_only')}


def _listener_processes(config):
    if os.name != 'nt':
        raise RuntimeError('BROWSER_IDENTITY_UNSUPPORTED')
    # Only the validated numeric port enters this script. Never echo command lines.
    script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
              "$ErrorActionPreference='Stop'; $rows=@(); "
              f"$listeners=@(Get-NetTCPConnection -State Listen -LocalPort {config['port']} -ErrorAction SilentlyContinue); "
              "foreach($listener in $listeners) { "
              "$p=Get-CimInstance Win32_Process -Filter ('ProcessId=' + $listener.OwningProcess); "
              "$rows += @{address=$listener.LocalAddress;pid=$listener.OwningProcess;"
              "executable=$p.ExecutablePath;command_line=$p.CommandLine} }; "
              "ConvertTo-Json -InputObject @($rows) -Compress")
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('BROWSER_IDENTITY_QUERY_FAILED')
    return json.loads(result.stdout)


def verify_browser_identity(config, *, process_probe=None):
    """Match listener address AND owner executable/profile, not merely CDP text."""
    if config.get('backend') == 'ego':
        # ego 自己就是权威：桌面版 ego lite（9222）与插件运行时（协商端口）都由
        # ego_browser.endpoint() 判定「谁活着、pid 多少、profile 在哪」。不再拿
        # --user-data-dir 去比对监听进程 —— ego lite 的 profile 是它自己传的，
        # 比对只会把「正在跑的正确实例」判成 mismatch（实测 BROWSER_PROFILE_MISMATCH）。
        live = _ego_browser().endpoint()
        if not live['ok']:
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_NOT_RUNNING',
                    'backend': 'ego', 'detail': live.get('code')}
        return {'ok': True, 'status': 'ready', 'code': 'BROWSER_IDENTITY_VERIFIED',
                'pid': live.get('pid'), 'backend': live.get('backend') or 'ego',
                'port': live.get('port'), 'executable': live.get('executable')}
    try:
        rows = (process_probe or _listener_processes)(config)
        if not isinstance(rows, list):
            raise ValueError('invalid listener inventory')
        if not rows:
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_NOT_RUNNING'}
        matches = [row for row in rows if row.get('address') == config['host']]
        if len(matches) != 1:
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_LISTENER_MISMATCH'}
        owner = matches[0]
        command = owner.get('command_line') or ''
        profile = re.search(r'(?:^|\s)--user-data-dir(?:=|\s+)(?:"([^"]+)"|([^\s]+))', command)
        actual_profile = (profile.group(1) or profile.group(2)) if profile else ''
        norm = lambda value: os.path.normcase(os.path.abspath(value))
        if not owner.get('executable') or norm(owner['executable']) != norm(config['executable']):
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_EXECUTABLE_MISMATCH'}
        if not actual_profile or norm(actual_profile) != norm(config['user_data_dir']):
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_PROFILE_MISMATCH'}
        return {'ok': True, 'status': 'ready', 'code': 'BROWSER_IDENTITY_VERIFIED', 'pid': owner['pid'],
                'backend': config.get('backend', 'chrome'), 'port': config['port']}
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired):
        return {'ok': False, 'status': 'unknown', 'code': 'BROWSER_IDENTITY_UNKNOWN'}


def require_browser_identity(config):
    result = verify_browser_identity(config)
    if not result['ok']:
        raise BrowserConfigurationError(result['code'])
    return result


# Detach from the parent console so a browser started by a scheduled task is not
# recycled when the launching PowerShell/Python process exits.
_DETACHED = 0x00000008 | 0x00000200


def _display_layout():
    """Import collectors/display_layout without assuming the caller's sys.path."""
    import sys
    root = Path(__file__).resolve().parents[1]
    for candidate in (root / 'collectors', root):
        text = str(candidate)
        if text not in sys.path:
            sys.path.insert(0, text)
    import display_layout
    return display_layout


def window_args(width=1440, height=1000):
    """Window geometry on the non-primary monitor; empty when nothing is known.

    The owner works on the primary display, so automation must not open there.
    Failing to enumerate monitors is not fatal — Chrome then uses its default.
    """
    try:
        return _display_layout().window_args(width, height)
    except Exception:  # noqa: BLE001 - display probing must never break a launch
        return []


# Far outside every real desktop: a headful window parked here is invisible but
# still a normal window (not the headless shell), which is the "semi-headless"
# fallback the owner asked for when a site needs real window bookkeeping.
_OFFSCREEN_POSITION = '--window-position=-24000,-24000'


def _place_window(pid, *, attempts=3, settle=0.25):
    """Nudge a freshly launched headful window onto the automation monitor.

    Chromium writes the remembered bounds back after ``ShowWindow(SW_RESTORE)``,
    so one ``SetWindowPos`` is silently reverted (measured: asked 2048,-250
    1440x912, got 2048,-344 1440x912). ``display_layout._set_rect`` retries, but
    it needs a real pid; ``pid`` here is the launcher's direct child, which is the
    right window owner for a normal launch.
    """
    if not pid:
        return {'ok': False, 'code': 'PLACEMENT_NO_PID'}
    layout = _display_layout()
    area = layout.secondary_work_area()
    if area is None:
        return {'ok': False, 'code': 'PLACEMENT_NO_MONITOR'}
    cells = layout.placement()
    rect = cells['rect']
    target = layout._Rect((rect['x'], rect['y'], rect['x'] + rect['width'], rect['y'] + rect['height']))
    moved = []
    for window in layout.windows():
        if window['pid'] != int(pid) or layout._is_iconic(window['hwnd']):
            continue
        if layout._inside(window['rect'], area):
            continue
        if layout._set_rect(window['hwnd'], target, restore=True, settle=settle, attempts=attempts):
            moved.append(window['hwnd'])
    return {'ok': True, 'code': 'WINDOW_PLACED' if moved else 'ALREADY_PLACED',
            'moved': moved, 'rect': rect}


def build_launch_args(config, *, headless=False, urls=(), offscreen=False):
    """Chrome argv for an on-demand collector instance (identity fields verbatim).

    Three launch shapes, headless first (owner requirement 2026-10-28: run
    collection headless/hidden, pop a window only when a human is needed):

    * ``headless=True`` — ``--headless=new``. Measured on CloakBrowser 146: UA
      has no ``HeadlessChrome`` marker, page-level CDP answers, ``createTarget``
      works, Ali anti-bot does not punish it. Accepts exactly one initial URL;
      two or more exit with code 13 before the DevTools port opens (1 url OK,
      2 urls FAIL, headful 2 urls OK). Extra tabs are opened afterwards with
      ``Target.createTarget`` instead of argv.
    * ``offscreen=True`` — headful but parked off every monitor. Use only when
      headless itself is refused; note the page becomes ``document.hidden``,
      so timers/rAF get throttled.
    * neither — a normal window on the secondary monitor.
    """
    args = [
        config['executable'],
        f"--remote-debugging-address={config['host']}",
        f"--remote-debugging-port={config['port']}",
        f"--remote-allow-origins=http://{config['host']}:{config['port']}",
        f"--user-data-dir={config['user_data_dir']}",
        '--no-first-run',
        '--no-default-browser-check',
    ]
    if headless:
        args += ['--headless=new', '--disable-gpu', '--hide-crash-restore-bubble']
        urls = list(urls)[:1]
    elif offscreen:
        args += [_OFFSCREEN_POSITION, '--window-size=1440,1000', '--hide-crash-restore-bubble']
    else:
        # A visible collector window belongs on the secondary monitor; without a
        # secondary it falls back to the primary work area, then to Chrome default.
        args += window_args() or ['--window-size=1440,1000']
    return args + [url for url in urls if url]


def launch_browser(config, *, headless=False, urls=(), wait_seconds=90,
                   environ=None, spawn=None, probe=None, offscreen=False):
    """Start the configured browser if it is not already up; wait for CDP.

    The caller owns the lifetime: nothing here closes the instance, because the
    same function serves both the 09:00 collection (window must stay open) and
    the background session keeper (closes it again after flushing cookies).
    """
    env = os.environ if environ is None else environ
    identity = verify_browser_identity(config)
    if identity['ok']:
        return {'ok': True, 'code': 'BROWSER_ALREADY_RUNNING', 'pid': identity.get('pid'),
                'launched': False}
    if config.get('backend') == 'ego':
        # ego 的启动方式由它自己的 launch() 决定（端口协商、profile、class 都是它管），
        # 这里只负责「拉起来 + 把标签页补齐」，不再拼 argv。
        ego = _ego_browser()
        started = ego.ensure(timeout=wait_seconds, open_window=not headless)
        if not started.get('ok'):
            return {'ok': False, 'status': 'blocked', 'code': started.get('code', 'BROWSER_LAUNCH_FAILED'),
                    'backend': 'ego', 'detail': started.get('detail') or started.get('error')}
        port = started.get('port')
        opened, failed = [], []
        for url in [u for u in urls if u]:
            result = ego.create_tab(port, url, background=True) if port else {'ok': False, 'code': 'NO_PORT'}
            (opened if result.get('ok') else failed).append(url)
        out = {'ok': True, 'code': 'BROWSER_LAUNCHED', 'pid': started.get('pid'), 'launched': True,
               'backend': 'ego', 'port': port, 'headless': bool(headless),
               'mode': 'headless' if headless else 'headed', 'tabs': opened}
        if failed:
            out['tabs_failed'] = failed
        return out
    probe = probe or _cdp_probe
    if not Path(config['executable']).is_file():
        return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_CONFIG_INVALID: missing executable'}
    argv = build_launch_args(config, headless=headless, urls=urls, offscreen=offscreen)
    runner = spawn or subprocess.Popen
    kwargs = {'close_fds': True, 'stdin': subprocess.DEVNULL,
              'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    if os.name == 'nt':
        kwargs['creationflags'] = _DETACHED
    try:
        proc = runner(argv, **kwargs)
    except OSError as exc:
        return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_LAUNCH_FAILED',
                'error': str(exc)[:200]}
    deadline = time.time() + max(1.0, float(wait_seconds))
    while time.time() < deadline:
        if probe(config['port']):
            launched = {'ok': True, 'code': 'BROWSER_LAUNCHED', 'pid': getattr(proc, 'pid', None),
                        'launched': True, 'headless': bool(headless), 'offscreen': bool(offscreen),
                        'mode': 'headless' if headless else ('offscreen' if offscreen else 'headed')}
            if not headless:
                # Chromium restores the previous session's bounds and silently drops a
                # single SetWindowPos; the window ends up partially off the target
                # monitor (measured: 1440x912 asked, 2048,-344 applied). Nudge it onto
                # the automation monitor once CDP is up, and report what happened.
                try:
                    launched['placement'] = _place_window(getattr(proc, 'pid', None))
                except Exception as exc:  # noqa: BLE001 - placement must never fail a launch
                    launched['placement'] = {'ok': False, 'code': 'PLACEMENT_SKIPPED',
                                             'error': str(exc)[:160]}
            return launched
        rc = getattr(proc, 'poll', lambda: None)()
        if rc is not None:
            # Chrome handed the launch off to an instance already owning this
            # profile (exit 21) or died on startup: report the code, not a timeout.
            return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_LAUNCH_FAILED',
                    'exit_code': rc, 'pid': getattr(proc, 'pid', None),
                    'hint': 'profile in use by another instance, or startup aborted'}
        time.sleep(1.0)
    return {'ok': False, 'status': 'blocked', 'code': 'BROWSER_LAUNCH_TIMEOUT',
            'pid': getattr(proc, 'pid', None), 'seconds': wait_seconds}


def _cdp_probe(port, timeout=2.0):
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(f'http://127.0.0.1:{port}/json/version', timeout=timeout).read()
        return True
    except Exception:  # noqa: BLE001
        return False


def _browser_mode():
    """Import collectors/browser_mode without assuming the caller's sys.path."""
    import sys
    root = Path(__file__).resolve().parents[1]
    for candidate in (root / 'collectors', root):
        text = str(candidate)
        if text not in sys.path:
            sys.path.insert(0, text)
    import browser_mode
    return browser_mode


def resolve_launch_mode(requested='auto', *, root=None):
    """Map a requested mode onto ``(headless, offscreen)`` launch flags.

    ``auto`` honours the escalation state file, so an unresolved login pops a
    real window until its window expires — and every other run stays headless.
    """
    if requested == 'headless':
        return {'mode': 'headless', 'headless': True, 'offscreen': False, 'reason': 'explicit'}
    if requested == 'offscreen':
        return {'mode': 'offscreen', 'headless': False, 'offscreen': True, 'reason': 'explicit'}
    if requested == 'headed':
        return {'mode': 'headed', 'headless': False, 'offscreen': False, 'reason': 'explicit'}
    try:
        decision = _browser_mode().launch_flags(root)
    except Exception:  # noqa: BLE001 - a broken state file must not block a launch
        return {'mode': 'headless', 'headless': True, 'offscreen': False, 'reason': 'mode-state-unavailable'}
    decision.setdefault('headless', decision.get('mode') == 'headless')
    decision.setdefault('offscreen', decision.get('mode') == 'offscreen')
    return decision


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--action', choices=['config', 'identity', 'launch', 'mode', 'endpoint'],
                        default='config')
    parser.add_argument('--headless', action='store_true',
                        help='launch: start without a visible window (session keeper)')
    parser.add_argument('--offscreen', action='store_true',
                        help='launch: headful window parked outside every monitor')
    parser.add_argument('--mode', choices=['auto', 'headless', 'offscreen', 'headed'], default='auto',
                        help='launch: auto follows collectors/browser_mode.py escalation state')
    parser.add_argument('--wait-seconds', type=float, default=90.0)
    parser.add_argument('--url', action='append', default=[])
    args = parser.parse_args(argv)
    try:
        config = resolve_browser(args.root)
        if args.action == 'config':
            result = {'ok': True, 'config': config}
        elif args.action == 'endpoint':
            # 唯一一处「当前该连哪个 CDP 端口」的裁决：ego 端口每次重启都变，
            # PS 侧靠这个动作把 TMALL_CDP_PORT 注入给所有采集器。
            if config.get('backend') == 'ego':
                live = _ego_browser().endpoint()
                result = dict(live)
                result['backend'] = live.get('backend') or 'ego'
                if not live['ok']:
                    result.setdefault('code', 'BROWSER_NOT_RUNNING')
            else:
                identity = verify_browser_identity(config)
                result = {'ok': identity['ok'], 'backend': 'chrome', 'host': config['host'],
                          'port': config['port'], 'executable': config['executable'],
                          'user_data_dir': config['user_data_dir'],
                          'pid': identity.get('pid'), 'code': identity['code']}
        elif args.action == 'mode':
            result = {'ok': True, 'root': str(args.root)}
            result.update(resolve_launch_mode(args.mode, root=args.root))
        elif args.action == 'launch':
            plan = resolve_launch_mode(args.mode, root=args.root)
            headless = bool(args.headless) or plan['headless']
            offscreen = bool(args.offscreen) or (not headless and plan['offscreen'])
            result = launch_browser(config, headless=headless, offscreen=offscreen, urls=args.url,
                                    wait_seconds=args.wait_seconds)
            result['mode_plan'] = plan
        else:
            result = verify_browser_identity(config)
    except BrowserConfigurationError as exc:
        result = {'ok': False, 'status': 'blocked', 'code': str(exc)}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['ok'] else 21


if __name__ == '__main__':
    raise SystemExit(main())
