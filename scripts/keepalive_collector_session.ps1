# ============================================================
# 登录态保活：浏览器不在也照样续命（按需唤醒 → 续期 → 快照 → 关掉）
#
# 背景（2026-10-28）：
#   三个采集平台（生意参谋/万相台/边界BI）的身份 cookie 全是 session cookie，
#   Chrome 退出即丢弃。保险库把登录态加密存盘、开机写回，但要长期不失效
#   还得定期做两件事：把 session cookie 改写成持久过期（harden），以及重新
#   快照服务端最新接受的值（capture）。
#
#   这台机器上浏览器不常驻（用户会随手关掉、机器晚上关机），所以保活不能
#   依赖「CDP 已经在」这个前提。现在改成：CDP 不通就**自己拉起一个**
#   （默认 headless，不弹窗、不抢焦点），干完活再把它关掉，让 profile 把
#   cookie 库刷到磁盘。浏览器本来就在跑时不动它，也不关它——那是人在用。
#
# 它不做的事：不登录、不填表、不关别人开的浏览器、不重启别人的浏览器。
# 掉登录只报告（退出码 22），交给人处理。
#
# 用法：
#   .\scripts\keepalive_collector_session.ps1
#   .\scripts\keepalive_collector_session.ps1 -Days 14 -NoNavigate
#   .\scripts\keepalive_collector_session.ps1 -NoWake      # 老行为：没浏览器就跳过
#   .\scripts\keepalive_collector_session.ps1 -Headful     # 需要可见窗口时
# 退出码：0 保活完成（或按 -NoWake 跳过）；22 需要人工登录；21 浏览器/保险库异常
# ============================================================

param(
    [int]$Days = 30,
    [switch]$NoNavigate,
    [switch]$NoWake,
    [switch]$Headful,
    [int]$LaunchWaitSeconds = 90,
    [switch]$NoLease,
    [int]$LeaseWaitSeconds = -1
)

$ErrorActionPreference = 'Continue'

$ProjectRoot = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
$LogDir = if ($env:TMALL_LOG_DIR) { $env:TMALL_LOG_DIR } else { Join-Path $ProjectRoot 'logs' }
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
$LogFile = Join-Path $LogDir ("session-keepalive-{0}.log" -f (Get-Date -Format 'yyyyMMdd'))

$env:PYTHONIOENCODING = 'utf-8'
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $OutputEncoding

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

$port = if ($env:TMALL_CDP_PORT) { [int]$env:TMALL_CDP_PORT } else { 0 }

function Test-Cdp {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(2000) -and $client.Connected
        $client.Close()
        return [bool]$ok
    } catch {
        return $false
    }
}

# ---------- 1. 解析 runtime 与当前 CDP 端点 ----------
try {
    . (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
    $python = Resolve-CollectorPython -ProjectRoot $ProjectRoot
} catch {
    Write-Log "Python runtime 解析失败: $($_.Exception.Message)" 'ERROR'
    exit 20
}
$env:TMALL_COLLECT_PYTHON = $python
# ego 每次重启都协商新端口，所以先问 browser_runtime；解析不出来时留 0，
# 交给 collector_session_vault.py 在 --wake 之后自己再解析。
if ($port -le 0) {
    $endpoint = Resolve-CollectorEndpoint -ProjectRoot $ProjectRoot -PythonPath $python
    if ($endpoint.ok -eq $true -and $endpoint.port) { $port = [int]$endpoint.port }
}
$env:TMALL_CDP_PORT = [string]$port

# ---------- 1.5 先看 CDP 在不在（只 TCP 探测，避开系统代理与 PS 版本差异） ----------
$cdpOk = ($port -gt 0) -and (Test-Cdp -Port $port)
if ($cdpOk) {
    Write-Log "CDP $port 已就绪（浏览器在跑），就地保活。"
} elseif ($NoWake) {
    Write-Log "CDP $port 不通（浏览器未启动），-NoWake 已指定，跳过本次保活。" 'SKIP'
    exit 0
} else {
    Write-Log "CDP $port 不通，本次将按需拉起浏览器。"
}

# ---------- 2.5 采集浏览器跨项目互斥 ----------
# 保活要驱动 / 甚至自己拉起同一个浏览器 profile。别的项目正在采集时插进来，
# 会抢标签页、把对方探活打成 PROBE_FAILED（2026-10-28 实测）。所以先抢机器级
# 租约：抢不到就安静跳过这一轮（30 分钟后再来），绝不排队堵住别人的采集。
$leaseToken = ''
if (-not $NoLease) {
    $wait = if ($LeaseWaitSeconds -ge 0) { $LeaseWaitSeconds } elseif ($env:TMALL_BROWSER_LEASE_WAIT) { [int]$env:TMALL_BROWSER_LEASE_WAIT } else { 0 }
    try {
        . (Join-Path $PSScriptRoot 'browser_lease.ps1')
        $lease = Enter-BrowserLease -Python $python -ProjectRoot $ProjectRoot `
            -Owner 'tmall-dashboard:keepalive' -Purpose 'session-keepalive' `
            -TtlSeconds 1800 -WaitSeconds $wait `
            -Log { param($m, $l = 'INFO') Write-Log $m $l }
        if ($lease.Ok) {
            $leaseToken = $lease.Token
            # 透传给 run_daily_collect.ps1：它看到 token 就不再重复抢租约
            $env:TMALL_BROWSER_LEASE_TOKEN = $leaseToken
        } else {
            Write-Log "采集浏览器被其它项目占用（$($lease.Code)），本轮跳过，下一轮再试。" 'SKIP'
            exit 75
        }
    } catch {
        Write-Log "浏览器租约不可用，按无租约继续: $($_.Exception.Message)" 'WARN'
    }
}

function Exit-WithLease {
    param([int]$Code)
    if ($leaseToken) {
        try { Exit-BrowserLease -Python $python -ProjectRoot $ProjectRoot -Token $leaseToken | Out-Null } catch {}
        $script:leaseToken = ''
        $env:TMALL_BROWSER_LEASE_TOKEN = ''
    }
    exit $Code
}

# ---------- 3. 保活（-Wake 负责拉起并事后关闭） ----------
# 拉起与否交给 Python 侧判断：它读 data/collector-browser.json，并用
# browser_runtime.launch_browser 以 --user-data-dir 原样启动，事后只在
# 「本次自己拉起的」情况下才 Browser.close，人开的窗口一律不碰。
$vaultScript = Join-Path $PSScriptRoot 'collector_session_vault.py'
$arguments = @($vaultScript, 'keepalive', '--platforms', 'all', '--port', [string]$port,
               '--days', [string]$Days, '--json')
if (-not $NoNavigate) { $arguments += '--navigate' }
if (-not $NoWake) {
    $arguments += @('--wake', '--close', '--launch-wait', [string]$LaunchWaitSeconds)
    # 默认 auto：无头拉起；只有 browser-mode.json 里正挂着「需要人工登录」的升级状态
    # 时才会开可见窗口（上一轮探到掉登录就登记，默认 2 小时后自动回落）。
    # -Headful 强制可见窗口。
    if ($Headful) { $arguments += @('--mode', 'headed') } else { $arguments += @('--mode', 'auto') }
}
$out = & $python @arguments 2>&1
$text = ($out -join ' ').Trim()
Write-Log "保活结果: $text"

if ($LASTEXITCODE -eq 0) { Exit-WithLease 0 }
if ($LASTEXITCODE -eq 22) { Write-Log '有平台需要人工登录（扫码/验证码），浏览器保持原状。' 'WARN'; Exit-WithLease 22 }
Write-Log "保活异常，退出码 $LASTEXITCODE" 'ERROR'
Exit-WithLease 21
