"""重开/刷新生意参谋页面（在 ego 采集空间里，不动用户窗口）。

旧版（2026-11-03 之前）直接连 9223 的 CDP，把找到的每一个 `sycm.taobao.com` 标签
统统 Target.closeTarget 掉再开一个 —— 那会连用户自己正在看的生意参谋页面一起关掉，
正是「采集影响我正常用浏览器」的来源之一。

现在：
  1. 只操作 ego 的 `tmall-collect` 采集空间（agent 自己的窗口）；
  2. 复用空间里已有的 sycm 页面并 reload；没有就新开一个；
  3. 绝不关闭不属于采集空间的标签。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_COLLECTORS_DIR = str(Path(__file__).resolve().parents[1] / "collectors")
if _COLLECTORS_DIR not in sys.path:
    sys.path.append(_COLLECTORS_DIR)

import ego_space  # noqa: E402

SYCM_HOME = "https://sycm.taobao.com/portal/home.htm"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在 ego 采集空间里重开生意参谋页面")
    parser.add_argument("--url", default=SYCM_HOME)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if not ego_space.available():
        print("[错误] 找不到 ego-browser.exe（ego lite 未安装或版本目录异常）")
        return 21

    pages = ego_space.list_pages()
    sycm = [p for p in pages if "sycm.taobao.com" in (p.get("url") or "")]
    if args.json:
        import json
        print(json.dumps({"ok": True, "space": ego_space.space_name(), "before": sycm}, ensure_ascii=False))

    page = ego_space.page_for(args.url)
    # 页面已经存在时 page_for 会 goto（等价于重开），这里再打一次确认地址。
    print(f"采集空间 {page['spaceId']} / {page['label']} -> {page['url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
