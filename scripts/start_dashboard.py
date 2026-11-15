# -*- coding: utf-8 -*-
"""Start the dashboard server with deployment env read as Unicode.

Windows 上经 PowerShell / Start-Process 传递的中文环境变量会被按 ANSI 解码，
`TMALL_CATEGORY_LABEL`（如「标品袜子」）到达进程时已是乱码，品类筛选随之归零
（sock 模式匹配不到任何 shop_label）。这里直接从 HKCU\\Environment 以 Unicode
读取再写入 os.environ，全程不经过控制台代码页。

用法：
    python scripts/start_dashboard.py            # 前台
    python scripts/start_dashboard.py --port 5000
    start /b pythonw scripts/start_dashboard.py  # 后台
"""
import argparse
import os
from pathlib import Path
import runpy
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PREFIX = 'TMALL'


def load_deployment_env(prefix=ENV_PREFIX):
    """Copy TMALL* values from the user registry into os.environ as real str."""
    try:
        import winreg
    except ImportError:  # non-Windows: rely on the inherited environment
        return {}
    loaded = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
            index = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if name.startswith(prefix) and value:
                    os.environ[name] = value
                    loaded[name] = value
    except OSError:
        return {}
    return loaded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=5000)
    args = parser.parse_args(argv)
    load_deployment_env()
    os.chdir(PROJECT_ROOT)
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    sys.argv = ['start_dev_server.py', '--port', str(args.port)]
    runpy.run_path(str(PROJECT_ROOT / 'scripts' / 'start_dev_server.py'), run_name='__main__')
    return 0


if __name__ == '__main__':
    sys.exit(main())
