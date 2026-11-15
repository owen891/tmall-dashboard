#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把脚本采集链的一次运行写进 collector_runs。

为什么需要这个（2026-10-29）
---------------------------
collector_runs 是 /api/collect/health 判断「这个源最近怎么样」的唯一依据
（api/collect_api.py:559 用 last_run.status，:470-489 用它算 consecutive_failures）。
但全仓只有 services/collector_run_service.create_run() 一处 INSERT，而它只被
API 链（POST /api/collect/trigger）调用。

脚本主链 run_daily_collect.ps1 每天 09:00 跑、并把数据写进事实表，却从不写
collector_runs。实测后果：collector_runs 最新一条停在 2026-10-18，
而 10-29 的采集是正常的。看板于是把 10-14~10-18 的历史失败当成当前状态，
显示 degraded / 「生意参谋-店铺流量 连续失败 6 次」，而 check_collect_gaps
同时报告近 7 日无缺口 —— 两边长期互相矛盾，真正的告警被假警淹没。

本工具由 run_daily_collect.ps1 在「每个采集器跑完之后」调用一次，
为本次运行建一条 collector_runs 记录（或复用调用方传入的 run_id）。

用法：
    python scripts/record_run.py --source sycm_flow --status succeeded \
        --start 2026-10-28 --end 2026-10-28 --run-id <uuid> --detail "..."

状态取值必须落在 collector_run_service 认识的集合里，否则 health 的
「终态集合」判断会漏掉它，run 会一直算在 active 里。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 采集器脚本名 → DATA_SOURCES 的 source_key。health / catalog 只认 source_key。
SCRIPT_TO_SOURCE = {
    'collect_overview_full': 'bi_daily',
    'export_bi_wide': 'bi_wide',
    'aggregate_monthly': 'bi_monthly',
    'collect_sycm_flow': 'sycm_flow',
    'collect_sycm_item_flow_v6': 'sycm_item_flow',
    'collect_sycm_market': 'sycm_market',
    'collect_wanxiangtai_dims_v4': 'wanxiangtai',
}

# 脚本链只有成败两态，映射到 run 状态机里的合法取值。
STATUS_MAP = {
    'succeeded': 'succeeded',
    'failed': 'failed',
    'timed_out': 'failed',
    'error': 'failed',
    'skipped': 'cancelled',
}


def resolve_source(value: str) -> str:
    """接受 source_key 或采集器脚本名（含 .py），统一转成 source_key。"""
    raw = (value or '').strip()
    if not raw:
        raise SystemExit('RECORD_RUN_INVALID: empty source')
    name = raw[:-3] if raw.endswith('.py') else raw
    return SCRIPT_TO_SOURCE.get(name, name)


def resolve_shop_id(explicit: str, db_path: str) -> str:
    """确定 shop_id。health 的逐源判定带 shop_id 过滤，写错了 run 就查不到。

    优先级：显式参数 → TMALL_SHOP_ID 环境变量 → 库里 daily_data 的实际 shop_id。
    最后一跳很重要：本机的 TMALL_SHOP_ID 环境变量是空的，而事实表里全是
    3828498662；旧代码 fallback 到 'default' 会写出一条永远匹配不上的孤儿 run。
    """
    if explicit.strip():
        return explicit.strip()
    env_value = (os.environ.get('TMALL_SHOP_ID') or os.environ.get('TMALL_LEGACY_SHOP_ID') or '').strip()
    if env_value:
        return env_value
    try:
        import sqlite3
        conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=10)
        try:
            row = conn.execute('SELECT shop_id FROM daily_data GROUP BY shop_id '
                               'ORDER BY COUNT(*) DESC LIMIT 1').fetchone()
            if row and row[0]:
                return str(row[0])
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - 兜底失败不阻断记录
        pass
    return 'default'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='把脚本采集链的运行结果写进 collector_runs')
    parser.add_argument('--source', required=True, help='source_key 或采集器脚本名')
    parser.add_argument('--status', required=True, choices=sorted(STATUS_MAP))
    parser.add_argument('--run-id', default='', help='调用方的 run_id；留空则按 source 生成')
    parser.add_argument('--shop-id', default='', help='默认取 TMALL_SHOP_ID，再退到库里实际值')
    parser.add_argument('--start', default='', help='业务窗口开始 YYYY-MM-DD')
    parser.add_argument('--end', default='', help='业务窗口结束 YYYY-MM-DD')
    parser.add_argument('--detail', default='', help='失败原因/补充说明')
    parser.add_argument('--row-count', type=int, default=None, help='本次写入行数（可选）')
    parser.add_argument('--db', default='', help='数据库路径，默认 data/dashboard.db')
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args(argv)

    source_key = resolve_source(args.source)
    status = STATUS_MAP[args.status]
    db_path = args.db or os.environ.get('TMALL_DB_PATH') or str(PROJECT_ROOT / 'data' / 'dashboard.db')
    shop_id = resolve_shop_id(args.shop_id, db_path)

    try:
        from services.collector_run_service import create_run, update_run
    except Exception as exc:  # noqa: BLE001 - 记录失败不能影响采集
        print(f'[record_run][WARN] 无法导入 collector_run_service: {exc}', file=sys.stderr)
        return 1

    # 脚本链每次批调用都会传同一个 $RunId（run_daily_collect 的批次 run），
    # 但 collector_runs 的主键由 create_run 生成。调用方的 id 存进 stats.chain_run_id，
    # 既不冲突也不丢关联。
    base = args.run_id.strip()

    try:
        run_id = create_run(
            source_key, shop_id, db_path=db_path, mode='script',
            window_start=args.start or None, window_end=(args.end or args.start) or None,
            requested_by='daily_collect_all.ps1',
        )
        stats = {'chain': 'run_daily_collect'}
        if base:
            stats['chain_run_id'] = base
        if args.row_count is not None:
            stats['row_count'] = args.row_count
        update_run(
            run_id, status='running', db_path=db_path,
            worker_id=f'pid={os.getpid()}',
        )
        update_run(
            run_id, status=status, db_path=db_path,
            error_code=None if status == 'succeeded' else 'SCRIPT_CHAIN_' + args.status.upper(),
            error_message=(args.detail or '')[:2000],
            stats=stats,
        )
    except Exception as exc:  # noqa: BLE001
        print(f'[record_run][WARN] 写入 collector_runs 失败: {exc}', file=sys.stderr)
        return 1

    if not args.quiet:
        print(json.dumps({
            'ok': True, 'run_id': run_id, 'source_key': source_key, 'status': status,
        }, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
