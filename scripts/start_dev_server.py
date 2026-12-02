"""Compatibility entry point for the single loopback dashboard service.

The historical script name is retained for tasks and desktop tooling. The server
is Waitress (not Flask's development server). Bind before creating the app so a
second launch fails without initializing or migrating another database.
"""
import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import socket
import threading
import time
import traceback

PROJECT_ROOT = str(Path(os.environ.get('TMALL_PROJECT_ROOT') or Path(__file__).resolve().parents[1]).resolve())
LOG_PATH = str(Path(os.environ.get('TMALL_LOG_DIR') or Path(PROJECT_ROOT) / 'logs') / 'dev-server.log')

# 每个请求都在 Waitress 线程里同步跑 SQLite 查询。threads=4 时，一个全表统计
# 接口（页面能力目录 / 采集健康）就能把整站排满队列：2026-11-15 生产日志里
# 43% 的请求超过 2s，连 163 字节的 /api/version 都平均 3.1s。SQLite 的 WAL
# 允许多读并发，16 个线程才能兜住页面并行的 8 个请求。
WORKER_THREADS = 16
# 生命周期缓存保温间隔（秒）；命中缓存时只是一次指纹查询。
LIFECYCLE_WARM_INTERVAL_SECONDS = 120


def _port(value):
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError('port must be between 1 and 65535')
    return number


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Run the loopback dashboard with Waitress')
    parser.add_argument('--port', type=_port, default=5000)
    return parser.parse_args(argv)


def bind_listener(port):
    """Own a real IPv4 socket; Windows SO_REUSEADDR alone allows dual bind."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen(128)
        return listener
    except BaseException:
        listener.close()
        raise


def serve(app_factory, port, log):
    from waitress import create_server
    from waitress.task import ThreadedTaskDispatcher
    application = None

    def dispatch(environ, start_response):
        # No event loop runs until application initialization has completed.
        if application is None:
            raise RuntimeError('application is not initialized')
        return application(environ, start_response)

    # Real bind is the singleton gate: never probe/release/rebind a port.
    listener = bind_listener(port)
    server = None
    dispatcher = ThreadedTaskDispatcher()
    socket_map = {}
    try:
        server = create_server(dispatch, sockets=[listener], map=socket_map,
                               _dispatcher=dispatcher, threads=WORKER_THREADS,
                               clear_untrusted_proxy_headers=True)
        application = app_factory()
        dispatcher.set_thread_count(WORKER_THREADS)
        # 能力目录预热：build_catalog 要对 19 个数据域 × 35 张表做全表扫描
        # （25GB 生产库上冷约 8.5s、热约 1.2s），前端每个页面加载都会请求
        # 能力目录。在服务可用后后台构建一次，首个访问者不必承担冷启动延迟。
        # 放在启动脚本而不是 create_app：工厂层起线程会在 Windows 上持住
        # SQLite 连接，测试销毁临时库目录时因文件锁报 WinError 32。
        def _prewarm_catalog(app=application):
            try:
                from services.data_capability_service import build_catalog
                build_catalog(app.config['DATABASE_PATH'])
                print(json.dumps({'event': 'capability_catalog_prewarmed',
                                  'time': datetime.now().astimezone().isoformat()},
                                 ensure_ascii=False), file=log, flush=True)
            except Exception:
                print(json.dumps({'event': 'capability_catalog_prewarm_failed',
                                  'time': datetime.now().astimezone().isoformat()},
                                 ensure_ascii=False), file=log, flush=True)
        threading.Thread(target=_prewarm_catalog, name='capability-prewarm', daemon=True).start()

        # 生命周期 / 复盘保温：一次全量评估要读 111 万行 daily_data（冷 8~11s），
        # 而结果只随导入或人工改阶段变化。这里每 120 秒调一次 list()：
        # 命中缓存时只做一次指纹查询（毫秒级），指纹变了才在后台重算，
        # 于是「导入后第一次打开页面」不再由用户承担冷启动。
        def _keep_lifecycle_warm(app=application):
            from datetime import date as _date
            from services.lifecycle_service import lifecycle_service
            from services.period_matrix import build_metrics_matrix
            announced = False
            while True:
                warmed = []
                try:
                    with app.app_context():
                        lifecycle_service.list()
                        warmed.append('lifecycle')
                        # 指标矩阵 8 期各算一次汇总（首月冷约 9s）。矩阵行按单期
                        # 缓存，相邻月份 8 期里 7 期重叠 —— 所以顺序预热「本月 +
                        # 前两个月」只需 9s + 1.2s + 1.2s，用户翻近三个月直接命中。
                        from services.period_parsing import resolve_period
                        key = _date.today().strftime('%Y-%m')
                        for _ in range(3):
                            build_metrics_matrix('month', key, limit=8)
                            key = resolve_period('month', key)['prev_key']
                        warmed.append('matrix')
                    if not announced:
                        announced = True
                        print(json.dumps({'event': 'lifecycle_cache_prewarmed',
                                          'warmed': warmed,
                                          'time': datetime.now().astimezone().isoformat()},
                                         ensure_ascii=False), file=log, flush=True)
                except Exception:
                    print(json.dumps({'event': 'lifecycle_prewarm_failed',
                                      'time': datetime.now().astimezone().isoformat()},
                                     ensure_ascii=False), file=log, flush=True)
                time.sleep(LIFECYCLE_WARM_INTERVAL_SECONDS)
        threading.Thread(target=_keep_lifecycle_warm, name='lifecycle-warm', daemon=True).start()
        print(json.dumps({
            'event': 'dashboard_ready', 'server': 'waitress',
            'pid': os.getpid(), 'host': '127.0.0.1', 'port': port,
            'python': sys.executable,
            'database_path': str(Path(application.config['DATABASE_PATH']).resolve()),
            'time': datetime.now().astimezone().isoformat(),
        }, ensure_ascii=False), file=log, flush=True)
        server.run()
    finally:
        # Also cover app initialization failures and explicit shutdowns.
        try:
            dispatcher.shutdown()
        finally:
            try:
                try:
                    if server is not None:
                        server.close()
                finally:
                    # Close partial constructor resources and accepted channels,
                    # including when run/shutdown/server.close itself fails.
                    with ExitStack() as cleanup:
                        for channel in list(socket_map.values()):
                            cleanup.callback(channel.close)
            finally:
                listener.close()
    return 0


def main(argv=None):
    args = parse_args(argv)
    os.chdir(PROJECT_ROOT)
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)
    Path(LOG_PATH).parent.mkdir(parents=True, exist_ok=True)
    os.environ['TMALL_PORT'] = str(args.port)
    with open(LOG_PATH, 'a', encoding='utf-8', buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                from app import create_app
                return serve(create_app, args.port, log)
            except KeyboardInterrupt:
                return 0
            except Exception:
                traceback.print_exc(file=log)
                return 1


if __name__ == '__main__':
    sys.exit(main())
