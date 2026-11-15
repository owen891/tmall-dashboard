"""Run the actual installer against scheduler stubs, never live Windows tasks."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = Path(os.environ.get('TMALL_TEST_INSTALLER', ROOT / 'scripts/install_collector_tasks.ps1'))
POWERSHELL = shutil.which('powershell.exe') or shutil.which('pwsh')


class ScheduledInstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not POWERSHELL:
            raise RuntimeError('PowerShell is required for the scheduler contract; install pwsh on non-Windows CI')

    def run_installer(self, arguments='', *, exists=True, enabled=False, triggers='one'):
        with tempfile.TemporaryDirectory(prefix='tmall-scheduler-test-') as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            (root / 'scripts/run_scheduled_task.ps1').write_text('# fixture', encoding='utf-8')
            log = root / 'calls.jsonl'
            # Do not import the real ScheduledTasks module: every stateful command
            # is replaced, including remove/enable, to make old implementation safe.
            ps = r'''
$ErrorActionPreference='Stop'
function global:Get-ScheduledTask { param($TaskName,$TaskPath)
 $triggers = switch($env:HARNESS_TRIGGERS) { 'none' { @() } 'multiple' { @('keep-trigger','second-trigger') } default { @('keep-trigger') } }
 if ($env:HARNESS_EXISTS -eq '1') { [pscustomobject]@{TaskName=$TaskName;TaskPath='\';State='Disabled';Settings=[pscustomobject]@{Enabled=($env:HARNESS_ENABLED -eq '1');Marker='keep-settings'};Triggers=$triggers;Principal='keep-principal';Description='keep-description'} }
}
function global:Get-ScheduledTaskInfo { param($TaskName) @{NextRunTime='fixture'} }
function global:New-ScheduledTaskSettingsSet { param($ExecutionTimeLimit,[switch]$StartWhenAvailable,$MultipleInstances,[switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries) [pscustomobject]@{Enabled=$true;Marker='new-settings';LimitSeconds=$ExecutionTimeLimit.TotalSeconds} }
function global:New-ScheduledTaskTrigger { param([switch]$Daily,$At,[switch]$AtLogOn) 'new-trigger' }
function global:New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) "new-$RunLevel" }
function global:New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory) @{Execute=$Execute;Arguments=$Argument;WorkingDirectory=$WorkingDirectory} }
function global:Register-ScheduledTask { param($TaskName,$TaskPath,$Action,[ValidateNotNullOrEmpty()]$Trigger,$Settings,$Principal,$Description,[switch]$Force)
 @{op='register';name=$TaskName;enabled=$Settings.Enabled;marker=$Settings.Marker;limit_seconds=$Settings.LimitSeconds;trigger=@($Trigger);trigger_supplied=$PSBoundParameters.ContainsKey('Trigger');principal=$Principal;action=$Action;description=$Description} | ConvertTo-Json -Depth 8 -Compress | Add-Content $env:HARNESS_LOG -Encoding UTF8
}
function global:Unregister-ScheduledTask { param($TaskName,$TaskPath,$Confirm) @{op='remove';name=$TaskName} | ConvertTo-Json -Compress | Add-Content $env:HARNESS_LOG -Encoding UTF8 }
function global:Disable-ScheduledTask { param($TaskName) @{op='disable';name=$TaskName} | ConvertTo-Json -Compress | Add-Content $env:HARNESS_LOG -Encoding UTF8 }
& $env:HARNESS_INSTALLER -ProjectRoot $env:HARNESS_ROOT ARGS
'''.replace('ARGS', arguments + (' -RunAsUser fixture' if not exists else ''))
            harness = root / 'harness.ps1'
            harness.write_text(ps, encoding='utf-8-sig')
            env = dict(os.environ, HARNESS_INSTALLER=str(INSTALLER), HARNESS_ROOT=str(root), HARNESS_LOG=str(log), HARNESS_EXISTS=str(int(exists)), HARNESS_ENABLED=str(int(enabled)), HARNESS_TRIGGERS=triggers)
            result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(harness)], env=env, capture_output=True, timeout=35)
            calls = [json.loads(line) for line in log.read_text(encoding='utf-8-sig').splitlines()] if log.exists() else []
            return result, calls

    def test_paused_task_stays_paused_and_only_selected_task_changes(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0]['enabled'])
        self.assertEqual(calls[0]['name'], 'TmallDashboard-Collect-BI')
        self.assertEqual(calls[0]['marker'], 'keep-settings')
        self.assertEqual(calls[0]['principal'], 'keep-principal')
        self.assertEqual(calls[0]['description'], 'keep-description')
        self.assertEqual(calls[0]['trigger'], ['keep-trigger'])
        self.assertIn('run_scheduled_task.ps1', calls[0]['action']['Arguments'])
        self.assertIn('-WindowStyle Hidden', calls[0]['action']['Arguments'])

    def test_on_demand_task_does_not_pass_empty_trigger(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI', triggers='none')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(calls[0]['trigger_supplied'])

    def test_multiple_triggers_preserved(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI', triggers='multiple')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls[0]['trigger'], ['keep-trigger', 'second-trigger'])

    def test_running_task_stays_enabled(self):
        r, calls = self.run_installer('-TaskSuffixes DevServer', enabled=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(calls[0]['enabled'])

    def test_new_task_is_disabled_and_limited(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI', exists=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(calls[0]['enabled'])
        self.assertEqual(calls[0]['principal'], 'new-Limited')

    def test_new_server_has_no_execution_time_limit(self):
        r, calls = self.run_installer('-TaskSuffixes DevServer', exists=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(calls[0]['enabled'])
        self.assertEqual(calls[0]['limit_seconds'], 0)

    def test_explicit_enable_only_selected_task(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI -Enable')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]['enabled'])

    def test_explicit_disable(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI -Disable', enabled=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(calls[0]['enabled'])

    def test_whatif_never_mutates(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI -Enable -WhatIf')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])

    def test_conflicting_flags_rejected_without_mutations(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI -Enable -Disable')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(calls, [])

    def test_unknown_suffix_rejected_without_mutations(self):
        r, calls = self.run_installer('-TaskSuffixes NotACollector')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(calls, [])

    def test_remove_only_selected_task(self):
        r, calls = self.run_installer('-TaskSuffixes Collect-BI -Remove')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [{'op': 'remove', 'name': 'TmallDashboard-Collect-BI'}])


class ScheduledWrapperTests(unittest.TestCase):
    def run_wrapper(self, *, bad_runtime=False, suffix='Collect-BI'):
        if not POWERSHELL:
            raise RuntimeError('PowerShell is required for the scheduler contract')
        with tempfile.TemporaryDirectory(prefix='tmall-wrapper-test-') as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            log = root / 'calls.json'
            resolver = "function Resolve-CollectorPython { param($ProjectRoot) return $env:HARNESS_PYTHON }"
            if bad_runtime:
                resolver = "function Resolve-CollectorPython { param($ProjectRoot) throw 'INVALID_RUNTIME_FIXTURE' }"
            (root / 'scripts/resolve_runtime.ps1').write_text(resolver, encoding='utf-8-sig')
            stub = "param([string[]]$Sources)\n@{sources=@($Sources);python=$env:TMALL_COLLECT_PYTHON;root=$env:TMALL_PROJECT_ROOT;no_proxy=$env:NO_PROXY;https_proxy=$env:HTTPS_PROXY} | ConvertTo-Json | Set-Content $env:HARNESS_LOG -Encoding UTF8\nexit 17\n"
            (root / 'scripts/auto-collect.ps1').write_text(stub, encoding='utf-8-sig')
            env = dict(os.environ, HARNESS_PYTHON=sys.executable, HARNESS_LOG=str(log), NO_PROXY='example.internal', HTTPS_PROXY='http://proxy.invalid:8080')
            wrapper = Path(os.environ.get('TMALL_TEST_WRAPPER', ROOT / 'scripts/run_scheduled_task.ps1'))
            r = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(wrapper), '-ProjectRoot', str(root), '-TaskSuffix', suffix], env=env, capture_output=True, timeout=35)
            return r, json.loads(log.read_text(encoding='utf-8-sig')) if log.exists() else None

    def test_exact_source_runtime_and_exit_code_with_loopback_proxy_exception(self):
        r, call = self.run_wrapper()
        self.assertEqual(r.returncode, 17, r.stderr)
        self.assertEqual(call['sources'], ['bi_daily', 'bi_monthly'])
        self.assertEqual(call['python'], sys.executable)
        self.assertEqual(set(call['no_proxy'].split(',')), {'example.internal', 'localhost', '127.0.0.1', '::1'})
        self.assertEqual(call['https_proxy'], 'http://proxy.invalid:8080')

    def test_bad_runtime_never_calls_collector(self):
        r, call = self.run_wrapper(bad_runtime=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIsNone(call)

    def test_unknown_task_never_calls_collector(self):
        r, call = self.run_wrapper(suffix='NotACollector')
        self.assertNotEqual(r.returncode, 0)
        self.assertIsNone(call)


if __name__ == '__main__':
    unittest.main()
