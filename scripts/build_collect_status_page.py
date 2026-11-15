#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""采集总览状态页：把四层防线的真实状态汇到一个页面。

为什么单独做一个（2026-10-29）
------------------------------
现有 frontend/ui_demo/pages/data-collection.html 读的是 /api/collect/status
和 /api/collect/health，但它只能看到「API 链」的运行态。脚本主链（计划任务驱动）
的运行在 2026-10-29 之前完全不进 collector_runs，于是那个页面长期显示 degraded，
与实际数据齐全（check_collect_gaps 报近 7 日无缺口）矛盾。

本页把四个来源合并展示，每个来源各自独立判断，不做加权平均：
  1. 数据完整性  —— scripts/check_collect_gaps.py 的结果（事实表到底齐不齐）
  2. 运行记录    —— collector_runs 最近一次真实运行（脚本链现已写入）
  3. 兜底结论    —— E:\\skill-dianshang\\data\\fallback_report.json（18:30 脚本层）
  4. 工单        —— E:\\skill-dianshang\\data\\needs_model.md（模型层是否需要介入）

输出一个静态 HTML，可直接双击打开，也可由 Flask 服务托管。
只读：不写任何业务表。

用法：
    python scripts/build_collect_status_page.py
    python scripts/build_collect_status_page.py --out docs/collect-status.html
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FALLBACK_DIR = Path(r'E:\skill-dianshang\data')


def _ro_connect(db_path):
    return sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=20)


def read_gap_check(python, db_path, days=3):
    """跑只读缺口检查，返回逐日结果。失败返回 error 字段，不伪造结论。"""
    script = PROJECT_ROOT / 'scripts' / 'check_collect_gaps.py'
    if not script.exists():
        return {'ok': False, 'error': 'check_collect_gaps.py 不存在'}
    try:
        out = subprocess.run(
            [python, str(script), '--days', str(days), '--json'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=180, cwd=str(PROJECT_ROOT),
        )
        raw = (out.stdout or '').strip()
        start = raw.find('{')
        if start < 0:
            return {'ok': False, 'error': (raw or out.stderr or '无输出')[:500]}
        data = json.loads(raw[start:])
        return {'ok': True, 'data': data}
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'error': str(exc)[:500]}


def read_runs(db_path, limit_days=3):
    """读 collector_runs 最近记录，按源汇总。"""
    try:
        conn = _ro_connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                '''SELECT source_key, status, mode, started_at, finished_at,
                          error_code, error_message, created_at
                   FROM collector_runs
                   WHERE created_at >= datetime('now', ?)
                   ORDER BY created_at DESC''',
                (f'-{limit_days} days',),
            ).fetchall()
            latest = {}
            for r in rows:
                key = r['source_key']
                if key not in latest:
                    latest[key] = dict(r)
            total = conn.execute('SELECT COUNT(*) FROM collector_runs').fetchone()[0]
            return {'ok': True, 'latest': latest, 'total': total, 'recent_count': len(rows)}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'error': str(exc)[:300], 'latest': {}}


def read_fallback():
    path = FALLBACK_DIR / 'fallback_report.json'
    if not path.exists():
        return {'ok': False, 'error': '尚未生成（18:30 兜底任务还没跑过）'}
    try:
        return {'ok': True, 'data': json.loads(path.read_text(encoding='utf-8'))}
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'error': str(exc)[:300]}


def read_ticket():
    path = FALLBACK_DIR / 'needs_model.md'
    if not path.exists():
        return {'exists': False}
    try:
        return {'exists': True, 'text': path.read_text(encoding='utf-8')[:4000]}
    except Exception as exc:  # noqa: BLE001
        return {'exists': True, 'text': f'读取失败: {exc}'}


def read_tasks():
    """读计划任务最近状态。只在 Windows + pwsh 可用时执行。"""
    # 注意：LastRunTime 在从未运行过的任务上是 DateTime.MinValue，
    # 直接 .ToString() 在某些环境里会抛 'cannot call a method on a null-valued expression'。
    # 这里用字符串插值 + 显式判空，全程不调用方法。
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop';"
        "$out=@();"
        "Get-ScheduledTask -ErrorAction SilentlyContinue | "
        "Where-Object { $_.TaskName -like 'SkillDianshang-*' -or $_.TaskName -like 'TmallDashboard-*' } | "
        "ForEach-Object {"
        "  $i = $_ | Get-ScheduledTaskInfo;"
        "  $last = if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) { \"$($i.LastRunTime)\" } else { '' };"
        "  $next = if ($i.NextRunTime -and $i.NextRunTime.Year -gt 2000) { \"$($i.NextRunTime)\" } else { '' };"
        "  $out += [PSCustomObject]@{ name=$_.TaskName; state=[string]$_.State;"
        "      last=$last; result=$i.LastTaskResult; next=$next }"
        "};"
        "ConvertTo-Json -InputObject @($out) -Compress"
    )
    try:
        out = subprocess.run(['pwsh', '-NoProfile', '-Command', script],
                             capture_output=True, text=True, encoding='utf-8',
                             errors='replace', timeout=90)
        raw = (out.stdout or '').strip()
        if not raw:
            return {'ok': False, 'error': (out.stderr or '无输出')[:400], 'tasks': []}
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return {'ok': True, 'tasks': data}
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'error': str(exc)[:400], 'tasks': []}


def _esc(value):
    return html.escape('' if value is None else str(value))


def _badge(text, tone='neutral'):
    return f'<span class="badge {tone}">{_esc(text)}</span>'


def build_html(*, gaps, runs, fallback, ticket, tasks, db_path):
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # ---- 总览判定：数据完整性优先，因为那是业务的最终事实 ----
    if gaps.get('ok'):
        miss = gaps['data'].get('missing_sources') or []
        agg = gaps['data'].get('aggregate_needed')
        if not miss and not agg:
            headline, tone = '数据齐全', 'good'
        else:
            headline, tone = f'存在缺口（{len(miss)} 个源）', 'bad'
    else:
        headline, tone = '无法判定（缺口检查失败）', 'warn'

    parts = []
    parts.append(f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>采集总览</title>
<style>
:root {{ --bg:#0f1115; --card:#171a21; --line:#252a34; --fg:#e6e8ec; --dim:#8b93a3;
        --good:#2ecc71; --warn:#f1c40f; --bad:#e74c3c; --neutral:#5a6478; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:28px; background:var(--bg); color:var(--fg);
       font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }}
h1 {{ font-size:20px; margin:0 0 4px; }}
.sub {{ color:var(--dim); font-size:12px; margin-bottom:22px; }}
.grid {{ display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px 18px; }}
.card h2 {{ font-size:13px; margin:0 0 12px; color:var(--dim); font-weight:600;
            text-transform:uppercase; letter-spacing:.06em; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th {{ text-align:left; color:var(--dim); font-weight:500; padding:6px 8px;
      border-bottom:1px solid var(--line); font-size:12px; }}
td {{ padding:6px 8px; border-bottom:1px solid #1d2128; vertical-align:top; }}
tr:last-child td {{ border-bottom:none; }}
.badge {{ display:inline-block; padding:1px 8px; border-radius:10px; font-size:11px;
          font-weight:600; white-space:nowrap; }}
.badge.good {{ background:rgba(46,204,113,.16); color:var(--good); }}
.badge.warn {{ background:rgba(241,196,15,.16); color:var(--warn); }}
.badge.bad  {{ background:rgba(231,76,60,.16); color:var(--bad); }}
.badge.neutral {{ background:rgba(90,100,120,.2); color:var(--dim); }}
.hero {{ display:flex; align-items:baseline; gap:12px; margin-bottom:6px; }}
.hero .big {{ font-size:26px; font-weight:700; }}
.hero .big.good {{ color:var(--good); }} .hero .big.warn {{ color:var(--warn); }}
.hero .big.bad {{ color:var(--bad); }}
.mono {{ font-family:ui-monospace,Consolas,monospace; font-size:12px; color:var(--dim); }}
.empty {{ color:var(--dim); font-size:13px; }}
pre {{ margin:0; white-space:pre-wrap; word-break:break-word; font-size:12px;
       font-family:ui-monospace,Consolas,monospace; color:#c9d1d9;
       background:#12151b; border:1px solid var(--line); border-radius:6px; padding:10px; }}
.full {{ grid-column:1/-1; }}
</style></head><body>
<h1>采集总览</h1>
<div class="sub">生成于 {now} · 数据完整性 / 运行记录 / 脚本兜底 / 模型工单 / 计划任务</div>
<div class="hero"><span class="big {tone}">{_esc(headline)}</span>
<span class="mono">近 3 日</span></div>
<div class="grid">''')

    # ---- 1. 数据完整性 ----
    parts.append('<div class="card"><h2>1. 数据完整性（事实表）</h2>')
    if gaps.get('ok'):
        g = gaps['data']
        tables = g.get('tables') or {}
        parts.append('<table><tr><th>表</th><th>逐日行数</th><th>状态</th></tr>')
        for tname, info in tables.items():
            # --days 模式下每个表是 {"expected","source","partitions":{date:{rows,status,...}}}；
            # 单日模式下则是平铺的 rows/status。两种都要能读，否则页面全是空格。
            partitions = info.get('partitions') if isinstance(info, dict) else None
            if partitions:
                dates = sorted(partitions)
                cells = []
                worst = 'verified'
                for d in dates:
                    p = partitions[d] or {}
                    st = p.get('status') or ''
                    rows = p.get('rows')
                    mark = '' if st == 'verified' else ('!' if st == 'partial' else '×')
                    cells.append(f'{d[5:]}:{rows}{mark}')
                    if st != 'verified' and worst == 'verified':
                        worst = st
                tone_t = 'good' if worst == 'verified' else ('bad' if worst in ('empty', 'missing') else 'warn')
                detail = ' · '.join(cells)
                label = '齐全' if worst == 'verified' else worst
            else:
                st = info.get('status', '') if isinstance(info, dict) else ''
                rows = info.get('rows') if isinstance(info, dict) else ''
                tone_t = 'good' if st == 'verified' else ('bad' if st in ('empty', 'missing') else 'warn')
                detail = rows
                label = st
            parts.append(f'<tr><td class="mono">{_esc(tname)}</td>'
                         f'<td class="mono" style="font-size:11px">{_esc(detail)}</td>'
                         f'<td>{_badge(label, tone_t)}</td></tr>')
        parts.append('</table>')
        miss = g.get('missing_sources') or []
        parts.append(f'<div style="margin-top:10px">缺失源：'
                     f'{_badge("无", "good") if not miss else " ".join(_badge(m, "bad") for m in miss)}</div>')
        if g.get('aggregate_needed'):
            parts.append('<div style="margin-top:8px">' + _badge('需要重跑汇总', 'warn') + '</div>')
    else:
        parts.append(f'<div class="empty">检查失败：{_esc(gaps.get("error"))}</div>')
    parts.append('</div>')

    # ---- 2. 运行记录 ----
    parts.append('<div class="card"><h2>2. 运行记录（collector_runs，近 3 日）</h2>')
    if runs.get('ok'):
        latest = runs.get('latest') or {}
        if not latest:
            parts.append('<div class="empty">近 3 日没有运行记录</div>')
        else:
            parts.append('<table><tr><th>源</th><th>状态</th><th>模式</th><th>结束时间</th></tr>')
            for key, rec in sorted(latest.items()):
                st = rec.get('status') or ''
                tone_r = ('good' if st in ('succeeded', 'succeeded_with_warnings')
                          else 'bad' if st in ('failed', 'auth_required', 'blocked') else 'warn')
                fin = (rec.get('finished_at') or rec.get('started_at') or '')[:16]
                parts.append(f'<tr><td class="mono">{_esc(key)}</td>'
                             f'<td>{_badge(st, tone_r)}</td>'
                             f'<td class="mono">{_esc(rec.get("mode"))}</td>'
                             f'<td class="mono">{_esc(fin)}</td></tr>')
            parts.append('</table>')
        parts.append(f'<div class="mono" style="margin-top:10px">累计 {_esc(runs.get("total"))} 条记录</div>')
    else:
        parts.append(f'<div class="empty">读取失败：{_esc(runs.get("error"))}</div>')
    parts.append('</div>')

    # ---- 3. 脚本兜底 ----
    parts.append('<div class="card"><h2>3. 脚本兜底（18:30）</h2>')
    if fallback.get('ok'):
        f = fallback['data']
        esc_flag = f.get('escalate')
        parts.append(f'<div>结论：{_badge("需要介入", "bad") if esc_flag else _badge("已自愈，无需介入", "good")}</div>')
        parts.append(f'<div class="mono" style="margin-top:6px">生成于 {_esc(f.get("generated_at"))} · '
                     f'复核近 {_esc(f.get("days_checked"))} 日</div>')
        reasons = f.get('reasons') or []
        if reasons:
            parts.append('<ul style="margin:10px 0 0;padding-left:18px">' +
                         ''.join(f'<li>{_esc(r)}</li>' for r in reasons) + '</ul>')
        runs_c = f.get('catchup_runs') or []
        if runs_c:
            parts.append('<div style="margin-top:10px"><table><tr><th>补采日期</th><th>退出码</th></tr>')
            for r in runs_c:
                parts.append(f'<tr><td class="mono">{_esc(r.get("date"))}</td>'
                             f'<td>{_esc(r.get("exit"))}</td></tr>')
            parts.append('</table></div>')
    else:
        parts.append(f'<div class="empty">{_esc(fallback.get("error"))}</div>')
    parts.append('</div>')

    # ---- 4. 模型工单 ----
    parts.append('<div class="card"><h2>4. 模型工单</h2>')
    if ticket.get('exists'):
        parts.append(_badge('有待处理工单', 'bad'))
        parts.append(f'<pre style="margin-top:10px">{_esc(ticket.get("text"))}</pre>')
    else:
        parts.append(_badge('无工单', 'good'))
        parts.append('<div class="empty" style="margin-top:10px">'
                     'needs_model.md 不存在 —— 脚本层已把所有缺口都修好，模型无需介入。</div>')
    parts.append('</div>')

    # ---- 5. 计划任务 ----
    parts.append('<div class="card full"><h2>5. 计划任务</h2>')
    if tasks.get('ok') and tasks.get('tasks'):
        parts.append('<table><tr><th>任务</th><th>状态</th><th>上次运行</th>'
                     '<th>结果码</th><th>下次运行</th></tr>')
        for t in sorted(tasks['tasks'], key=lambda x: str(x.get('name'))):
            res = t.get('result')
            tone_t = 'good' if res == 0 else ('neutral' if res in (267011, 267009) else 'bad')
            parts.append(f'<tr><td class="mono">{_esc(t.get("name"))}</td>'
                         f'<td>{_badge(t.get("state"), "neutral")}</td>'
                         f'<td class="mono">{_esc(t.get("last"))}</td>'
                         f'<td>{_badge(res, tone_t)}</td>'
                         f'<td class="mono">{_esc(t.get("next"))}</td></tr>')
        parts.append('</table>')
        parts.append('<div class="mono" style="margin-top:8px">'
                     '结果码 0 = 成功 · 267011 = 从未运行 · 267009 = 运行中</div>')
    else:
        parts.append(f'<div class="empty">读取失败：{_esc(tasks.get("error"))}</div>')
    parts.append('</div>')

    parts.append('</div></body></html>')
    return ''.join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description='生成采集总览状态页')
    parser.add_argument('--out', default=str(PROJECT_ROOT / 'docs' / 'collect-status.html'))
    parser.add_argument('--db', default=str(PROJECT_ROOT / 'data' / 'dashboard.db'))
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--days', type=int, default=3)
    args = parser.parse_args(argv)

    gaps = read_gap_check(args.python, args.db, args.days)
    runs = read_runs(args.db, args.days)
    fallback = read_fallback()
    ticket = read_ticket()
    tasks = read_tasks()

    page = build_html(gaps=gaps, runs=runs, fallback=fallback,
                      ticket=ticket, tasks=tasks, db_path=args.db)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding='utf-8')
    print(json.dumps({'ok': True, 'output': str(out),
                      'gap_ok': gaps.get('ok'),
                      'fallback_ok': fallback.get('ok'),
                      'has_ticket': ticket.get('exists')}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
