# ============================================================
# 注册「登录态保活」计划任务（幂等）
#
# 背景（2026-10-28）：
#   三个采集平台的身份 cookie 是 session cookie，Chrome 退出即丢。boot-collector.ps1
#   在开机时把登录态恢复并改写成持久 cookie，但服务端会持续下发新的 session cookie
#   （淘宝 4 天滚动一次），不周期性重新改写，profile 里又会退回「一关就没」。
#
#   本任务每 30 分钟在浏览器运行期间跑一次 keepalive：
#     探活 → 登录有效才改写持久过期 → 重新快照进保险库
#   浏览器没起来时脚本自己 SKIP 退出 0，不产生告警。
#
# 用法：
#   .\scripts\install_session_keepalive_task.ps1                 # 注册/更新（启用）
#   .\scripts\install_session_keepalive_task.ps1 -IntervalMinutes 60
#   .\scripts\install_session_keepalive_task.ps1 -Disable        # 只停用
#   .\scripts\install_session_keepalive_task.ps1 -Remove         # 删除
# ============================================================

[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$TaskName = 'TmallDashboard-SessionKeepalive',
    [string]$ProjectRoot,
    [int]$IntervalMinutes = 30,
    [int]$Days = 30,
    [switch]$Disable,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
if (-not $ProjectRoot) { $ProjectRoot = Split-Path -Parent $PSScriptRoot }
$ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).ProviderPath
$script = Join-Path $ProjectRoot 'scripts\keepalive_collector_session.ps1'
if (-not $Remove -and -not (Test-Path -LiteralPath $script -PathType Leaf)) {
    throw "保活脚本不存在: $script"
}
if ($IntervalMinutes -lt 5) { throw 'IntervalMinutes 不能小于 5' }

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue

if ($Remove) {
    if ($existing -and $PSCmdlet.ShouldProcess($TaskName, '删除保活计划任务')) {
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
        Write-Output "REMOVED $TaskName"
    } else {
        Write-Output "NOT_FOUND $TaskName"
    }
    return
}

# 触发器：登录后 1 分钟起，每 N 分钟一次，无限重复 24 小时（跨天由下一次重复接上）。
# 用 TimeSpan 而非 New-ScheduledTaskTrigger -Once + RepetitionDuration 的天数字符串，
# 避免不同 PS 版本对 "P1D"/[TimeSpan] 的解析差异。
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) `
    -RepetitionDuration (New-TimeSpan -Days 1)
$logonTrigger = New-ScheduledTaskTrigger -AtLogOn
$logonTrigger.Delay = 'PT2M'

$argument = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" -Days $Days"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argument -WorkingDirectory $ProjectRoot
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited

$enabled = if ($Disable) { $false } elseif ($existing) { [bool]$existing.Settings.Enabled } else { $true }

if ($PSCmdlet.ShouldProcess($TaskName, "注册保活任务 Enabled=$enabled 间隔=$IntervalMinutes 分钟")) {
    $args = @{
        TaskName = $TaskName; TaskPath = '\'; Action = $action
        Trigger = @($logonTrigger, $trigger); Settings = $settings; Principal = $principal
        Description = 'tmall-dashboard: 采集器登录态保活（session cookie 改写为持久 + 快照）'
        Force = $true
    }
    $null = Register-ScheduledTask @args
    if (-not $enabled) { Disable-ScheduledTask -TaskName $TaskName -TaskPath '\' | Out-Null }
    Write-Output "REGISTERED $TaskName Enabled=$enabled Interval=${IntervalMinutes}m Days=$Days"
}
