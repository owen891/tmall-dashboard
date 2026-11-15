"""Batch 5 (store fact aggregation) must not run through a PowerShell pipeline.

2026-10-28 production incident: ``daily_collect_all.ps1`` invoked the aggregate
task as

    & aggregate_store_daily_task.ps1 -Dates $Date 2>&1 |
        Tee-Object -FilePath $aggLog -Append |
        ForEach-Object { Add-Content ... }

When the child python exited, the parent pwsh wedged inside the pipeline wait
(11 threads all in Wait-UserRequest, CPU flat), so ``$LASTEXITCODE`` was never
assigned and the whole Daily run hung until the scheduler killed it at the PT2H
wall clock (``LastTaskResult=0x41306``). Batch 5 now uses an explicit child
process with redirected output files and a bounded wait.
"""
import re
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DAILY = PROJECT_ROOT / 'scripts' / 'daily_collect_all.ps1'


class Batch5AggregateInvocationTests(unittest.TestCase):
    def setUp(self):
        self.text = DAILY.read_text(encoding='utf-8-sig')

    def _batch5(self):
        start = self.text.index('--- 批 5/5: 门店事实汇总 ---')
        end = self.text.index('# ---------- 6. 复核 ----------')
        return self.text[start:end]

    def test_batch5_no_longer_pipes_through_tee_object(self):
        block = self._batch5()
        # The explanatory comment names the old pipeline on purpose; only
        # executable lines count.
        code = [line for line in block.splitlines()
                if not line.strip().startswith('#')]
        offenders = [line.strip() for line in code if 'Tee-Object' in line]
        self.assertEqual(offenders, [],
                         'piping the aggregate task through Tee-Object is what hung '
                         'the 2026-10-28 09:31 run until the PT2H wall clock')

    def test_batch5_uses_explicit_process_with_redirected_streams(self):
        block = self._batch5()
        self.assertIn('Start-Process', block)
        self.assertIn('-RedirectStandardOutput', block)
        self.assertIn('-RedirectStandardError', block)
        self.assertIn('-PassThru', block)

    def test_batch5_wait_is_bounded_and_timed_out_child_is_killed(self):
        block = self._batch5()
        self.assertIn('WaitForExit(', block)
        self.assertIn('Stop-Process', block)
        self.assertIn('124', block,
                      'a timed-out aggregation must report the same 124 convention '
                      'run_daily_collect.ps1 uses for killed children')

    def test_batch5_timeout_is_overridable_but_positive(self):
        block = self._batch5()
        self.assertIn('TMALL_AGGREGATE_TIMEOUT_SECONDS', block)
        self.assertIn('TryParse', block)
        self.assertRegex(block, r'\$parsedTimeout\s+-gt\s+0')

    def test_batch5_still_aggregates_the_target_date(self):
        block = self._batch5()
        self.assertIn("'-Dates', $Date", block)
        self.assertIn('aggregate_store_daily_task.ps1', block)

    def test_batch5_still_copies_child_output_into_both_logs(self):
        block = self._batch5()
        self.assertIn('ReadLines', block)
        self.assertIn('$aggLog', block)
        self.assertIn('$LogFile', block)

    def test_aggregate_failure_still_propagates_to_the_run_verdict(self):
        # $aggExit must be assigned in every path so section 7 can fail the run.
        self.assertRegex(self.text, r'\$aggExit\s*=\s*124')
        self.assertRegex(self.text, r'\$aggExit\s*=\s*\[int\]\$exitCode')
        self.assertIn('Exit-WithLease 1', self.text)

    def test_exit_code_is_readable_under_powershell_5_1(self):
        # PS 5.1 returns $null from Process.ExitCode unless the handle was cached
        # first; without this the 2026-10-28 harness logged an empty exit code
        # for a child that had actually succeeded.
        block = self._batch5()
        self.assertIn('$aggProcess.Handle', block)
        self.assertIn('$aggProcess.Refresh()', block)
        self.assertIn('$null -eq $exitCode', block)

    def test_child_output_is_decoded_as_utf8(self):
        block = self._batch5()
        self.assertIn('System.Text.Encoding]::UTF8', block,
                      'Get-Content under PS 5.1 reads the child UTF-8 log as ANSI '
                      'and turns every Chinese line into mojibake')


if __name__ == '__main__':
    unittest.main()
