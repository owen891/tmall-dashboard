"""采集批定义的读取与校验（scripts/collect_batches.json）。

为什么需要这个文件（2026-10-28）：
    批定义原本硬编码在 scripts/daily_collect_all.ps1 的 `$batches` 数组里，
    而 api/collect_api.py 的 DATA_SOURCES 是另一份「哪些源存在」的权威清单。
    两份清单没有任何机制保证一致，于是出现过两种静默漂移：
      1. DATA_SOURCES 里注册了 9 个源，日常链只跑 6 个，剩下 3 个从来没人发现；
      2. run_daily_collect.ps1 收到一个不存在的源名时只把它标成 not_requested，
         退出码仍是 0 —— 打错字等于静默跳过。
    把批定义外置成 JSON 后，daily/catchup/测试都读同一份，并由本模块负责
    与 DATA_SOURCES 做双向校验。

用法：
    python scripts/collect_batches.py --print          # 输出 daily_batches（JSON）
    python scripts/collect_batches.py --validate        # 校验一致性，退出码 0/3
    python scripts/collect_batches.py --validate --json # 机器可读结果
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTRY = PROJECT_ROOT / "scripts" / "collect_batches.json"
# 脚本从 scripts/ 目录被调用时，项目根不在 sys.path，api.* 无法导入。
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")


def load(path=None):
    """读取批定义，返回 dict。文件缺失或格式错误直接抛，不静默兜底。"""
    target = Path(path) if path else DEFAULT_REGISTRY
    with open(target, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload.get("daily_batches"), list) or not payload["daily_batches"]:
        raise ValueError(f"{target} 缺少非空的 daily_batches")
    if not isinstance(payload.get("sources"), dict):
        raise ValueError(f"{target} 缺少 sources")
    return payload


def daily_batches(path=None):
    """返回日常链的批列表，每项含 key/name/sources/timeout_seconds。"""
    payload = load(path)
    batches = []
    for entry in payload["daily_batches"]:
        batches.append({
            "key": str(entry["key"]),
            "name": str(entry.get("name") or entry["key"]),
            "sources": [str(item) for item in entry.get("sources") or []],
            "timeout_seconds": int(entry.get("timeout_seconds") or 600),
        })
    return batches


def scheduled_sources(path=None):
    """日常链实际会跑的源集合（按批展开、去重、保持顺序）。"""
    seen = []
    for batch in daily_batches(path):
        for source in batch["sources"]:
            if source not in seen:
                seen.append(source)
    return seen


def validate(path=None, data_sources=None):
    """校验批定义与 DATA_SOURCES 的一致性。

    返回 (ok, problems, summary)。problems 是字符串列表，每条都能直接照做。
    """
    payload = load(path)
    if data_sources is None:
        from api.collect_api import DATA_SOURCES as data_sources  # 延迟导入：避免循环依赖

    problems = []
    declared = payload["sources"]
    known = set(data_sources)

    # 1. sources 表必须覆盖 DATA_SOURCES 的每个键，且不能有幽灵源
    for key in sorted(known - set(declared)):
        problems.append(f"DATA_SOURCES 有 {key}，但 collect_batches.json 的 sources 没有登记")
    for key in sorted(set(declared) - known):
        problems.append(f"collect_batches.json 登记了 {key}，但 DATA_SOURCES 里没有这个源（幽灵源）")

    # 2. 批里引用的源必须存在
    in_batches = []
    for batch in payload["daily_batches"]:
        for source in batch.get("sources") or []:
            if source not in known:
                problems.append(f"批 {batch.get('key')} 引用了不存在的源 {source}")
            in_batches.append(source)

    duplicated = sorted({s for s in in_batches if in_batches.count(s) > 1})
    for source in duplicated:
        problems.append(f"源 {source} 出现在多个批里，会被重复采集")

    # 3. scheduled 标记必须与实际排程一致
    in_batches_set = set(in_batches)
    for key, meta in declared.items():
        scheduled = bool(meta.get("scheduled"))
        actually = key in in_batches_set
        if scheduled and not actually:
            problems.append(f"{key} 标了 scheduled=true，但没有任何批引用它")
        if actually and not scheduled:
            problems.append(f"{key} 在批里出现，但标了 scheduled=false")
        if not scheduled and data_sources.get(key, {}).get("enabled") is True:
            problems.append(f"{key} 在 DATA_SOURCES 里 enabled=true，却没排进日常链")

    summary = {
        "registered": len(known),
        "scheduled": len(in_batches_set),
        "batches": len(payload["daily_batches"]),
        "unscheduled": sorted(known - in_batches_set),
    }
    return (not problems), problems, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="采集批定义读取与校验")
    parser.add_argument("--registry", default="", help="批定义 JSON 路径（默认 scripts/collect_batches.json）")
    parser.add_argument("--print", dest="print_batches", action="store_true", help="输出 daily_batches")
    parser.add_argument("--validate", action="store_true", help="校验与 DATA_SOURCES 的一致性")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出校验结果")
    args = parser.parse_args(argv)

    path = args.registry or None

    if args.print_batches:
        print(json.dumps(daily_batches(path), ensure_ascii=False))
        return 0

    if args.validate:
        ok, problems, summary = validate(path)
        if args.json:
            print(json.dumps({"ok": ok, "problems": problems, "summary": summary},
                             ensure_ascii=False))
        else:
            print(f"批定义: {summary['batches']} 批 / 已注册 {summary['registered']} 源 / "
                  f"已排程 {summary['scheduled']} 源")
            if summary["unscheduled"]:
                print("未排程: " + ", ".join(summary["unscheduled"]))
            for problem in problems:
                print(f"[问题] {problem}")
            print("校验通过。" if ok else f"校验未通过（{len(problems)} 项）。")
        return 0 if ok else 3

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
