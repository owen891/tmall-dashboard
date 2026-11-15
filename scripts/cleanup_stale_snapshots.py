"""清理「未完成快照」留下的孤儿文件：没有 sidecar 的预写快照。

背景（2026-10-28 实测）：`aggregate_store_daily_task.ps1` 的「先备份再写库」会在
备份目录生成 `aggregate-store-daily-<ts>.db`（一份 ≈22GB）。成功路径会连同
`.manifest.json`/`-wal`/`-shm` 一起删掉自己那一份；但如果计划任务在
`create_snapshot()` 中途被墙钟强杀（`LastTaskResult=0x41306`），快照就留在盘上，
而且**永远不会有 sidecar** —— 因为它是在校验通过后才写 sidecar。

而 `prune_verified_backups()` 只遍历 `*.db.manifest.json`，无 sidecar 的文件既不算
「已验证代」也不会被任何留存策略回收。结果是每次超时泄漏一份 22GB：2026-10-28
实测 `F:\\tmall-dashboard-backups` 因此堆了 2 份孤儿（44GB），盘上只剩 42.7GB。

本脚本只处理这一类孤儿，判据全部是「确定不是有效备份」的强证据：
* 文件名匹配 `--pattern`（默认 `aggregate-store-daily-*.db`，即聚合写前快照）；
* 同目录**没有** `<name>.manifest.json`（没有任何验证记录）；
* `mtime` 早于 `--older-than-hours`（默认 6 小时，保证不会碰到正在写的快照）；
* 不是源数据库本身、不是符号链接。

默认 dry-run 只打印，`--apply` 才删除；删除时连带 `-wal`/`-shm`/`-journal`。
有 sidecar 的快照、其它前缀的文件、源数据库一律不动 —— 那些归
`prune_verified_backups()` 的 SAFE-01 策略管。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_PATTERN = 'aggregate-store-daily-*.db'
DEFAULT_OLDER_THAN_HOURS = 6.0
SIDECAR_SUFFIX = '.manifest.json'
COMPANION_SUFFIXES = ('', '-wal', '-shm', '-journal')


def _size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def find_orphans(directory, *, pattern=DEFAULT_PATTERN,
                 older_than_hours=DEFAULT_OLDER_THAN_HOURS,
                 now=None, source=None):
    """返回孤儿快照列表（每项含 path/size_bytes/age_hours/companions）。

    ``directory`` 不存在时返回空列表；任何一项读不到 stat 都按「不是孤儿」处理，
    因为无法证明它的年龄就不该删。
    """
    folder = Path(directory)
    if not folder.is_dir():
        return []
    current = time.time() if now is None else float(now)
    cutoff = float(older_than_hours) * 3600.0
    source_path = Path(source).resolve() if source else None
    orphans = []
    for path in sorted(folder.glob(pattern)):
        if not path.is_file() or path.is_symlink():
            continue
        if source_path is not None and path.resolve() == source_path:
            continue
        if Path(str(path) + SIDECAR_SUFFIX).exists():
            # Verified generations belong to prune_verified_backups(); never here.
            continue
        try:
            age = current - path.stat().st_mtime
        except OSError:
            continue
        if age < cutoff:
            continue
        companions = [Path(str(path) + suffix) for suffix in COMPANION_SUFFIXES[1:]
                      if Path(str(path) + suffix).exists()]
        orphans.append({
            'path': path,
            'size_bytes': _size(path) + sum(_size(item) for item in companions),
            'age_hours': round(age / 3600.0, 2),
            'companions': companions,
        })
    return orphans


def cleanup(directory, *, pattern=DEFAULT_PATTERN, older_than_hours=DEFAULT_OLDER_THAN_HOURS,
            apply=False, now=None, source=None):
    """按 find_orphans 的判据删除；``apply=False`` 时只返回计划。"""
    orphans = find_orphans(directory, pattern=pattern,
                           older_than_hours=older_than_hours, now=now, source=source)
    removed = []
    if apply:
        for item in orphans:
            path = item['path']
            try:
                path.unlink()
            except OSError:
                continue
            for companion in item['companions']:
                try:
                    companion.unlink()
                except OSError:
                    pass
            removed.append(path)
    return {'directory': str(Path(directory)), 'pattern': pattern,
            'older_than_hours': float(older_than_hours), 'apply': bool(apply),
            'orphans': orphans, 'removed': removed,
            'reclaimed_bytes': sum(item['size_bytes'] for item in orphans) if apply else 0,
            'planned_bytes': sum(item['size_bytes'] for item in orphans)}


def _gb(value):
    return round(value / 1024 ** 3, 2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backups-dir', type=Path, default=None,
                        help='备份目录；默认取 TMALL_BACKUP_DIR，未设置则 data/backups')
    parser.add_argument('--pattern', default=DEFAULT_PATTERN)
    parser.add_argument('--older-than-hours', type=float, default=DEFAULT_OLDER_THAN_HOURS)
    parser.add_argument('--source', type=Path, default=None,
                        help='源数据库路径，永不删除（默认 data/dashboard.db）')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    directory = args.backups_dir or os.environ.get('TMALL_BACKUP_DIR') or (ROOT / 'data' / 'backups')
    source = args.source or (ROOT / 'data' / 'dashboard.db')
    result = cleanup(directory, pattern=args.pattern,
                     older_than_hours=args.older_than_hours,
                     apply=args.apply, source=source)
    payload = {
        'directory': result['directory'],
        'pattern': result['pattern'],
        'older_than_hours': result['older_than_hours'],
        'apply': result['apply'],
        'orphan_count': len(result['orphans']),
        'planned_gb': _gb(result['planned_bytes']),
        'removed_count': len(result['removed']),
        'reclaimed_gb': _gb(result['reclaimed_bytes']),
        'orphans': [{'name': item['path'].name, 'gb': _gb(item['size_bytes']),
                     'age_hours': item['age_hours']} for item in result['orphans']],
    }
    if args.json:
        import json
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"备份目录: {payload['directory']}")
        print(f"判据: {payload['pattern']} / 无 sidecar / 早于 {payload['older_than_hours']}h")
        for item in payload['orphans']:
            print(f"  {'已删除' if args.apply else '待删除'}: {item['name']} "
                  f"({item['gb']}GB, {item['age_hours']}h)")
        if not payload['orphans']:
            print('  没有孤儿快照')
        print(f"合计 {payload['orphan_count']} 份 / {payload['planned_gb']}GB"
              f"{'，已释放 ' + str(payload['reclaimed_gb']) + 'GB' if args.apply else '，dry-run 未删除'}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
