"""采集批定义（scripts/collect_batches.json）与采集器 coverage 契约的守卫测试。

背景（2026-10-28）：
    「数据经常异常、每次都要重新修正」的成因之一是注册表与实际排程漂移 ——
    api/collect_api.py 的 DATA_SOURCES 注册了 9 个源，日常链只跑 6 个，
    dts_market / dmp_shop / dmp_competition 从来没进过任何 .ps1，也没人发现；
    另一侧是采集器失败不显形：单品采集失败只 print 一行，main() 仍退出 0，
    上游只看到 succeeded。这些测试把两条契约钉住。
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.collect_api import DATA_SOURCES  # noqa: E402
from scripts import collect_batches  # noqa: E402

DAILY_SCRIPT = PROJECT_ROOT / "scripts" / "daily_collect_all.ps1"
REGISTRY = PROJECT_ROOT / "scripts" / "collect_batches.json"
COLLECTORS_DIR = PROJECT_ROOT / "_pkg" / "tmall-collectors" / "collectors"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


class BatchRegistryTests(unittest.TestCase):
    def test_registry_file_exists_and_parses(self):
        self.assertTrue(REGISTRY.is_file(), "批定义文件缺失，日常链会直接 exit 22")
        payload = collect_batches.load()
        self.assertEqual(payload["version"], 1)
        self.assertTrue(payload["daily_batches"])

    def test_batches_have_required_fields(self):
        for batch in collect_batches.daily_batches():
            with self.subTest(batch=batch["key"]):
                self.assertTrue(batch["key"])
                self.assertTrue(batch["sources"], "批里没有源")
                self.assertGreater(batch["timeout_seconds"], 0)

    def test_validate_passes(self):
        ok, problems, summary = collect_batches.validate()
        self.assertTrue(ok, "批定义与 DATA_SOURCES 漂移：\n" + "\n".join(problems))
        self.assertEqual(summary["registered"], len(DATA_SOURCES))
        self.assertEqual(summary["batches"], len(collect_batches.daily_batches()))

    def test_every_registered_source_is_declared(self):
        declared = set(collect_batches.load()["sources"])
        self.assertEqual(set(DATA_SOURCES) - declared, set(),
                         "DATA_SOURCES 里有源没在批定义中登记")

    def test_scheduled_flag_matches_actual_batches(self):
        payload = collect_batches.load()
        in_batches = set(collect_batches.scheduled_sources())
        for key, meta in payload["sources"].items():
            with self.subTest(source=key):
                self.assertEqual(bool(meta.get("scheduled")), key in in_batches)

    def test_disabled_sources_are_exactly_the_unscheduled_ones(self):
        """enabled=False 的源必须正好等于未排程的源。

        这条把「注册了但从来不跑」变成显式状态：要么排进日常链，
        要么在 DATA_SOURCES 里明确 enabled=False 并写明原因。
        """
        disabled = {key for key, meta in DATA_SOURCES.items() if meta.get("enabled") is False}
        unscheduled = set(DATA_SOURCES) - set(collect_batches.scheduled_sources())
        self.assertEqual(disabled, unscheduled)

    def test_no_source_appears_in_two_batches(self):
        seen = []
        for batch in collect_batches.daily_batches():
            seen.extend(batch["sources"])
        self.assertEqual(sorted(seen), sorted(set(seen)), "同一个源出现在多个批里会被重复采集")

    def test_print_mode_emits_valid_json(self):
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "collect_batches.py"), "--print"],
            capture_output=True, text=True, encoding="utf-8", cwd=str(PROJECT_ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(len(payload), len(collect_batches.daily_batches()))

    def test_validate_cli_exit_code(self):
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "collect_batches.py"), "--validate"],
            capture_output=True, text=True, encoding="utf-8", cwd=str(PROJECT_ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class DailyScriptTests(unittest.TestCase):
    def test_daily_script_reads_registry_instead_of_hardcoding_batches(self):
        text = _read(DAILY_SCRIPT)
        self.assertIn("collect_batches.json", text)
        self.assertIn("ConvertFrom-Json", text)
        # 硬编码批数组是这次修掉的根因，不能再出现
        self.assertNotIn("Key = 'sycm';", text)

    def test_daily_script_fails_loudly_when_registry_is_broken(self):
        text = _read(DAILY_SCRIPT)
        self.assertIn("批定义缺失", text)
        self.assertIn("批定义解析失败", text)
        self.assertIn("批定义里没有任何批次", text)

    def test_daily_script_has_utf8_bom(self):
        raw = DAILY_SCRIPT.read_bytes()
        self.assertEqual(raw[:3], b"\xef\xbb\xbf",
                         "daily_collect_all.ps1 丢了 UTF-8 BOM，中文会按 ANSI 解析")

    def test_batch_timeout_is_applied_per_batch(self):
        text = _read(DAILY_SCRIPT)
        self.assertIn("TMALL_COLLECT_TIMEOUT_SECONDS", text)
        self.assertIn("$batch.TimeoutSeconds", text)


class RunnerScriptTests(unittest.TestCase):
    RUNNER = PROJECT_ROOT / "scripts" / "run_daily_collect.ps1"

    def test_unknown_source_is_reported_as_failure(self):
        """打错源名不能静默跳过。

        修复前：未知源名不命中任何采集器，结果文件里没有它、退出码仍是 0，
        表现是「采集成功但没有数据」。
        """
        text = _read(self.RUNNER)
        self.assertIn("unknown_source", text)
        self.assertIn("$unknownSources", text)

    def test_runner_script_has_utf8_bom(self):
        raw = self.RUNNER.read_bytes()
        self.assertEqual(raw[:3], b"\xef\xbb\xbf",
                         "run_daily_collect.ps1 丢了 UTF-8 BOM，中文会按 ANSI 解析")


@unittest.skipUnless(COLLECTORS_DIR.is_dir(), 'private collector snapshot is not installed')
class CollectorCoverageContractTests(unittest.TestCase):
    """三个日更采集器必须用同一套 coverage 契约。

    expected_units / succeeded_units / failed_units / complete / failed_unit_keys，
    且失败时 main() 返回非 0 —— 否则 run_daily_collect.ps1 只会看到 succeeded。
    """

    def _assert_contract(self, filename: str, must_fail_on: str):
        path = COLLECTORS_DIR / filename
        text = _read(path)
        with self.subTest(collector=filename):
            self.assertIn("'event': 'coverage'", text)
            self.assertIn("'expected_units'", text)
            self.assertIn("'succeeded_units'", text)
            self.assertIn("'failed_units'", text)
            self.assertIn("'complete'", text)
            self.assertIn("'failed_unit_keys'", text)
            self.assertIn("sys.exit(main())", text)
            self.assertIn(must_fail_on, text)

    def test_sycm_flow_contract(self):
        self._assert_contract("collect_sycm_flow.py", "return 1")

    def test_sycm_item_flow_contract(self):
        self._assert_contract("collect_sycm_item_flow_v6.py", "failed_item_ids")

    def test_sycm_market_contract(self):
        text = _read(COLLECTORS_DIR / "collect_sycm_market.py")
        self.assertIn("'complete': not failed_units", text)
        self.assertIn("'failed_unit_keys': sorted(failed_units)", text)
        self.assertIn("raise SystemExit(main())", text)

    def test_wanxiangtai_contract_is_the_reference(self):
        text = _read(COLLECTORS_DIR / "collect_wanxiangtai_dims_v4.py")
        self.assertIn("'complete': passed", text)
        self.assertIn("sys.exit(main())", text)

    def test_collectors_compile(self):
        for filename in ("collect_sycm_flow.py", "collect_sycm_item_flow_v6.py",
                         "collect_sycm_market.py", "collect_wanxiangtai_dims_v4.py"):
            with self.subTest(collector=filename):
                proc = subprocess.run(
                    [sys.executable, "-m", "py_compile", str(COLLECTORS_DIR / filename)],
                    capture_output=True, text=True, encoding="utf-8", cwd=str(PROJECT_ROOT),
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
