from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import export_bi_wide  # noqa: E402

RUNNER = PROJECT_ROOT / 'scripts' / 'run_daily_collect.ps1'
CONTRACT = PROJECT_ROOT / 'scripts' / 'collect_result.ps1'


class ExportBiWidePythonContractTests(unittest.TestCase):
    def test_no_products_is_the_only_skipped_path(self):
        with mock.patch.object(export_bi_wide, 'day_total', return_value=0), \
             mock.patch.object(export_bi_wide, 'wait_ready') as wait_ready:
            self.assertIsNone(export_bi_wide.export_day('2026-11-30', {}, force=True))
            wait_ready.assert_not_called()

    def test_export_timeout_raises_instead_of_returning_none(self):
        with mock.patch.object(export_bi_wide, 'day_total', return_value=2213), \
             mock.patch.object(export_bi_wide, 'list_exports', return_value=[]), \
             mock.patch.object(export_bi_wide, 'submit_export', return_value={}), \
             mock.patch.object(export_bi_wide, 'wait_ready', return_value=None):
            with self.assertRaises(export_bi_wide.ExportTimeout):
                export_bi_wide.export_day('2026-11-30', {}, force=True)

    def test_missing_download_url_is_failure(self):
        row = {'id': 'new', 'filePath': '/done.xlsx', 'status': '1'}
        with mock.patch.object(export_bi_wide, 'day_total', return_value=2213), \
             mock.patch.object(export_bi_wide, 'list_exports', return_value=[]), \
             mock.patch.object(export_bi_wide, 'submit_export', return_value={}), \
             mock.patch.object(export_bi_wide, 'wait_ready', return_value=row), \
             mock.patch.object(export_bi_wide, 'oss_url', return_value=None):
            with self.assertRaises(RuntimeError):
                export_bi_wide.export_day('2026-11-30', {}, force=True)

    def test_main_timeout_is_nonzero_and_reports_failed_date(self):
        output = io.StringIO()
        argv = ['export_bi_wide.py', '--dates', '2026-11-30', '--no-import', '--no-throttle']
        with mock.patch.object(export_bi_wide, 'cookie_header', return_value={}), \
             mock.patch.object(export_bi_wide, 'export_day',
                               side_effect=export_bi_wide.ExportTimeout('timeout')), \
             mock.patch.object(sys, 'argv', argv), redirect_stdout(output):
            code = export_bi_wide.main()
        self.assertEqual(code, 1)
        payload = json.loads(output.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload['failed_dates'], ['2026-11-30'])
        self.assertEqual(payload['skipped'], 0)

    def test_main_no_products_is_explicitly_skipped(self):
        output = io.StringIO()
        argv = ['export_bi_wide.py', '--dates', '2026-11-30', '--no-import', '--no-throttle']
        with mock.patch.object(export_bi_wide, 'cookie_header', return_value={}), \
             mock.patch.object(export_bi_wide, 'export_day', return_value=None), \
             mock.patch.object(sys, 'argv', argv), redirect_stdout(output):
            code = export_bi_wide.main()
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload['skipped_dates'], ['2026-11-30'])
        self.assertEqual(payload['failed'], 0)


class ParentChainContractTests(unittest.TestCase):
    def test_runner_checks_target_date_json_not_only_exit_code(self):
        text = RUNNER.read_text(encoding='utf-8-sig')
        self.assertIn('Get-WideExportValidation', text)
        self.assertIn('wide_export_incomplete', text)
        self.assertIn('$wideExportDate', text)

    @unittest.skipUnless(os.name == 'nt', 'PowerShell contract runs on Windows only')
    def test_wide_export_validation_rejects_timeout_and_accepts_real_success(self):
        command = rf'''
$ErrorActionPreference = 'Stop'
. '{CONTRACT}'
$cases = @(
    @{{ name = 'timeout-skips'; stdout = '{{"ok":0,"skipped":1,"failed":0,"ok_dates":[],"skipped_dates":["2026-11-30"],"failed_dates":[],"session_kicked":false,"not_attempted":[]}}'; expected = $false; reason = 'target_date_skipped' }},
    @{{ name = 'failed'; stdout = '{{"ok":0,"skipped":0,"failed":1,"ok_dates":[],"skipped_dates":[],"failed_dates":["2026-11-30"],"session_kicked":false,"not_attempted":[]}}'; expected = $false; reason = 'export_failed' }},
    @{{ name = 'kicked'; stdout = '{{"ok":0,"skipped":0,"failed":1,"ok_dates":[],"skipped_dates":[],"failed_dates":["2026-11-30"],"session_kicked":true,"not_attempted":[]}}'; expected = $false; reason = 'session_kicked' }},
    @{{ name = 'ok'; stdout = "log line`n{{`"ok`":1,`"skipped`":0,`"failed`":0,`"ok_dates`":[`"2026-11-30`"],`"skipped_dates`":[],`"failed_dates`":[],`"session_kicked`":false,`"not_attempted`":[]}}"; expected = $true; reason = '' }}
)
$out = foreach ($case in $cases) {{
    $v = Get-WideExportValidation -Stdout $case.stdout -TargetDate '2026-11-30'
    if ($v['valid'] -ne $case.expected -or $v['reason'] -ne $case.reason) {{
        throw "case $($case.name) mismatch: $($v | ConvertTo-Json -Compress)"
    }}
    [ordered]@{{ name = $case.name; valid = $v['valid']; reason = $v['reason'] }}
}}
$out | ConvertTo-Json -Compress
'''
        proc = subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', command],
            capture_output=True, text=True, encoding='utf-8', cwd=str(PROJECT_ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual({row['name'] for row in payload}, {'timeout-skips', 'failed', 'kicked', 'ok'})


if __name__ == '__main__':
    unittest.main()
