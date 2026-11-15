"""ensure_collector_tabs.py 的标签页判定契约。

背景（2026-10-30）：
    该脚本的模块 docstring 声称 2026-10-22 已把匹配口径从「host 出现过」改成
    「host + 关键路径出现过」，理由是 BI 登录态失效时标签页会被重定向到 /login，
    按 host 判断就会一直「已存在」→ 再也不补开 → collect_overview_full.py 的
    CDP 兜底必然抛「未找到 productOverview 页面标签」。

    但 REQUIRED_TABS 里 BI 那条的匹配串仍然是裸 host，注释与实现不符。实测后果：
    2026-10-30 09:00 的日采日志打印 ``existing: [..., "bi"]`` 且 ``opened: []``，
    而 Chrome 里 BI 标签实际停在 /login，BI 日度与 BI 宽表两个源双双失败。

    这些测试钉住「匹配串必须是 host+路径」，避免回归成只匹配 host。
"""

from __future__ import annotations

import importlib
import json
import pytest
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

COLLECTORS_DIR = PROJECT_ROOT / 'collectors'
if COLLECTORS_DIR.is_dir() and str(COLLECTORS_DIR) not in sys.path:
    sys.path.insert(0, str(COLLECTORS_DIR))

pytest.importorskip('cdp_endpoint', reason='private collectors repo is not installed')

BI_HOST = "bi.example.test"
BI_PATH = "/workTable/productOverview"


def _load_module(host: str):
    """在指定 TMALL_BI_HOST 下重新导入模块，拿到该环境下的 REQUIRED_TABS。"""
    with patch.dict("os.environ", {"TMALL_BI_HOST": host}):
        sys.modules.pop("scripts.ensure_collector_tabs", None)
        return importlib.import_module("scripts.ensure_collector_tabs")


class RequiredTabsMatchSlugTests(unittest.TestCase):
    def test_bi_match_slug_includes_product_overview_path(self):
        module = _load_module(BI_HOST)
        entry = {key: (host, url, match) for key, host, url, match in module.REQUIRED_TABS}
        self.assertIn("bi", entry, "TMALL_BI_HOST 已注入时应注册 bi 目标")
        _host, url, match = entry["bi"]
        self.assertIn(BI_PATH, url, "BI 需要打开的 URL 必须指向商品总览页")
        self.assertIn(
            BI_PATH, match,
            "BI 的『已存在』匹配串必须含 " + BI_PATH + "；只匹配 host 会把停在 "
            "/login 的标签误判为已存在，导致永远不补开",
        )

    def test_login_redirected_tab_is_not_treated_as_existing(self):
        """核心回归：停在 /login 的 BI 标签不得满足『已存在』判定。"""
        module = _load_module(BI_HOST)
        match = {key: slug for key, _host, _url, slug in module.REQUIRED_TABS}["bi"]
        login_url = f"https://{BI_HOST}/login"
        self.assertNotIn(
            match, login_url,
            "登录页不应命中匹配串，否则不会补开商品总览标签",
        )

    def test_logged_in_tab_satisfies_existing(self):
        module = _load_module(BI_HOST)
        match = {key: slug for key, _host, _url, slug in module.REQUIRED_TABS}["bi"]
        good_url = f"https://{BI_HOST}{BI_PATH}?foo=1"
        self.assertIn(match, good_url, "已登录的商品总览页应命中匹配串，避免重复开标签")

    def test_bi_target_absent_without_host(self):
        module = _load_module("")
        keys = [key for key, _host, _url, _match in module.REQUIRED_TABS]
        self.assertNotIn("bi", keys, "未注入 TMALL_BI_HOST 时不应注册 BI 目标")
        self.assertIn("sycm", keys)
        self.assertIn("alimama", keys)


class MainOpensTabWhenOnlyLoginTabPresent(unittest.TestCase):
    """端到端判定：只有 /login 标签时 main() 必须发起 Target.createTarget。"""

    def _run_main(self, pages):
        module = _load_module(BI_HOST)
        calls = []

        class _FakeWs:
            def send(self, payload):
                calls.append(json.loads(payload))

            def recv(self):
                return json.dumps({"id": len(calls), "result": {"targetId": "T1"}})

            def close(self):
                pass

        def fake_http_json(url, timeout=10.0):
            if url.endswith("/json/version"):
                return {"Browser": "fake", "webSocketDebuggerUrl": "ws://fake"}
            return pages

        with patch.object(module, "_http_json", fake_http_json), \
                patch.object(module, "_connect", lambda *a, **k: _FakeWs()):
            code = module.main(["--json"])

        created = [c for c in calls if c.get("method") == "Target.createTarget"]
        return code, created

    def test_opens_bi_when_only_login_page_open(self):
        pages = [
            {"type": "page", "url": "https://sycm.taobao.com/portal/home.htm"},
            {"type": "page", "url": "https://one.alimama.com/index.html"},
            {"type": "page", "url": f"https://{BI_HOST}/login"},
        ]
        code, created = self._run_main(pages)
        self.assertEqual(code, 0)
        targets = [c["params"]["url"] for c in created]
        self.assertTrue(
            any(BI_PATH in url for url in targets),
            f"应补开商品总览标签，实际 createTarget: {targets}",
        )

    def test_no_target_when_product_overview_already_open(self):
        pages = [
            {"type": "page", "url": "https://sycm.taobao.com/portal/home.htm"},
            {"type": "page", "url": "https://one.alimama.com/index.html"},
            {"type": "page", "url": f"https://{BI_HOST}{BI_PATH}"},
        ]
        code, created = self._run_main(pages)
        self.assertEqual(code, 0)
        self.assertEqual(created, [], "商品总览已打开时不应重复开标签")


if __name__ == "__main__":
    unittest.main()
