# ============================================================
# 开机/登录自启编排：把采集前置条件一次性拉齐
#
# 背景（2026-10-22）：
#   这台机器每天关机重启。重启后 DSH 宿主、看板服务(5000)、采集浏览器
#   都不会自动起来，导致 09:00 的分批采集要么不触发，要么因
#   BROWSER_NOT_READY / IMPORT_ERROR 失败。
#
#   本脚本只做「环境准备」，不跑采集本身：
#     1. 等网络可用
#     2. 拉起看板服务 127.0.0.1:5000（万相台导入依赖它）
#     3. 拉起采集浏览器并开放 CDP（backend=ego → ego-browser 用系统 Chrome + ego
#        profile 启动，端口由 Chrome 协商后写进 ego 的 browser.json；不再固定 9223）
#     4. 补齐各采集器需要的标签页（域名见 data/collector-browser.json）
#     4.5 会话保险库：回写登录 cookie + 把 session cookie 改写为持久（2026-10-28）
#     4.6 窗口落位：把采集浏览器窗口搬到副显示器（2026-10-28）
#     5. 刷新 cookie 缓存文件
#
#   采集仍由 09:00 的 automation 触发；本脚本幂等，重复执行只是校验。
#
# 用法：
#   .\scripts\boot-collector.ps1
#   .\scripts\boot-collector.ps1 -NetworkWaitSeconds 300
#   .\scripts\boot-collector.ps1 -SkipBrowser -SkipService
# ============================================================

param(
    [int]$NetworkWaitSeconds = 180,
    [int]$ServiceWaitSeconds = 60,
    [switch]$SkipService,
    [switch]$SkipBrowser,
    [switch]$SkipTabs,
    [switch]$SkipCookies,
    [switch]$SkipSessionVault,
    [switch]$SkipWindowPlacement,
    [int]$SessionCookieDays = 30
)

$ErrorActionPreference = 'Continue'

$ProjectRoot = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
$LogDir = if ($env:TMALL_LOG_DIR) { $env:TMALL_LOG_DIR } else { Join-Path $ProjectRoot 'logs' }
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
$LogFile = Join-Path $LogDir ("boot-collector-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

$env:PYTHONIOENCODING = 'utf-8'
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $OutputEncoding

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Output $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Test-Healthz {
    try {
        $r = Invoke-WebRequest -Uri 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

Write-Log "=== 开机编排开始 ==="
Write-Log "日志文件: $LogFile"

# ---------- 1. 等网络 ----------
$deadline = (Get-Date).AddSeconds($NetworkWaitSeconds)
$networkOk = $false
while ((Get-Date) -lt $deadline) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $iar = $c.BeginConnect('223.5.5.5', 443, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(2000) -and $c.Connected) { $networkOk = $true; $c.Close(); break }
        $c.Close()
    } catch {}
    Start-Sleep -Seconds 3
}
if ($networkOk) { Write-Log '网络可用' } else { Write-Log "网络在 $NetworkWaitSeconds 秒内未就绪，继续尝试后续步骤" 'WARN' }

# ---------- 2. 看板服务 ----------
if (-not $SkipService) {
    if (Test-Healthz) {
        Write-Log '看板服务已在运行 (127.0.0.1:5000)'
    } else {
        try {
            . (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
            $python = Resolve-CollectorPython -ProjectRoot $ProjectRoot
            Write-Log "启动看板服务: $python scripts\start_dashboard.py --port 5000"
            # 必须走 start_dashboard.py：中文部署 env（TMALL_CATEGORY_LABEL）经
            # PowerShell 传递会被 ANSI 解码成乱码，品类筛选随之归零。
            Start-Process -FilePath $python `
                -ArgumentList @('scripts\start_dashboard.py', '--port', '5000') `
                -WorkingDirectory $ProjectRoot -WindowStyle Hidden
            $svcDeadline = (Get-Date).AddSeconds($ServiceWaitSeconds)
            $svcOk = $false
            while ((Get-Date) -lt $svcDeadline) {
                if (Test-Healthz) { $svcOk = $true; break }
                Start-Sleep -Seconds 2
            }
            if ($svcOk) { Write-Log '看板服务已就绪' } else { Write-Log '看板服务未在预期时间内就绪' 'ERROR' }
        } catch {
            Write-Log "看板服务启动失败: $($_.Exception.Message)" 'ERROR'
        }
    }
}

# ---------- 2.5 采集浏览器跨项目互斥 ----------
# 这台机器只有一个采集浏览器 profile / 一个 CDP 端口，却有四个项目在用它：
# 本仓库采集链、主图视频上传、tmallshangjia 上架、BI采集刷新工具。同时驱动会
# 互相抢标签页、互相顶掉登录态（2026-10-28 实测两份 daily_collect_all 并发跑，
# 保活探活直接 PROBE_FAILED）。开机编排是动手最早的一环，抢不到租约就说明
# 有别的项目正在用浏览器：本次整体让行，由 TmallDashboard-Catchup 稍后补采。
$leaseToken = ''
$leasePython = ''
$leaseWaitSeconds = if ($env:TMALL_BROWSER_LEASE_WAIT) { [int]$env:TMALL_BROWSER_LEASE_WAIT } else { 600 }

# 必须先定义：PowerShell 的函数按执行顺序生效，定义在让行分支之后会「找不到命令」。
function Exit-WithLease {
    param([int]$Code)
    if ($leaseToken) {
        try { Exit-BrowserLease -Python $leasePython -ProjectRoot $ProjectRoot -Token $leaseToken | Out-Null } catch {}
        $script:leaseToken = ''
        $env:TMALL_BROWSER_LEASE_TOKEN = ''
    }
    exit $Code
}

. (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
try {
    $leasePython = Resolve-CollectorPython -ProjectRoot $ProjectRoot
    . (Join-Path $PSScriptRoot 'browser_lease.ps1')
    $lease = Enter-BrowserLease -Python $leasePython -ProjectRoot $ProjectRoot `
        -Owner 'tmall-dashboard:boot' -Purpose 'boot-orchestration' `
        -TtlSeconds 3600 -WaitSeconds $leaseWaitSeconds `
        -Log { param($m, $l = 'INFO') Write-Log $m $l }
    if ($lease.Ok) {
        $leaseToken = $lease.Token
        # 透传给 run_daily_collect.ps1：它看到 token 就不再重复抢租约
        $env:TMALL_BROWSER_LEASE_TOKEN = $leaseToken
    } elseif ($SkipBrowser -and $SkipTabs -and $SkipSessionVault) {
        Write-Log "浏览器被其它项目占用（$($lease.Code)），但本次不碰浏览器，继续执行。" 'WARN'
    } else {
        Write-Log "浏览器被其它项目占用（$($lease.Code)），本次开机编排让行。" 'WARN'
        Write-Log '（对方跑完后 TmallDashboard-Catchup 会补采；也可手工重跑本脚本）' 'WARN'
        Exit-WithLease 75
    }
} catch {
    Write-Log "浏览器租约不可用，按无租约继续: $($_.Exception.Message)" 'WARN'
}


# ---------- 3. 采集浏览器（backend=ego → ego-browser，端口由它协商） ----------
$browserCfg = $null
if (-not $SkipBrowser) {
    try {
        . (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
        $python = Resolve-CollectorPython -ProjectRoot $ProjectRoot
        $browserCfg = Resolve-CollectorBrowser -ProjectRoot $ProjectRoot -PythonPath $python

        $running = $false
        $identityJson = ''
        try {
            $identityJson = (& $python (Join-Path $ProjectRoot 'scripts/browser_runtime.py') --action identity 2>&1) -join ' '
            $identity = $identityJson | ConvertFrom-Json
            if ($identity.ok -eq $true) { $running = $true }
        } catch {
            $identity = $null
        }

        # 2026-11-12 自愈：ego 的自启 Run 键会被它自己（chrome.dll 的 EgoAutoLaunch
        # 注册逻辑）重写回裸启动形态，手工加的 --remote-debugging-port 撑不过下次
        # 开机 —— 11-10 修过一次、11-12 又复发，就是这条路径。Run 键抢不回来，改为
        # 在这里兜底：识别「ego 在跑但没带调试端口」，登录编排阶段趁用户还没用
        # 浏览器，重启它带上端口。登录态在 profile 里不丢，--restore-last-session
        # 恢复标签。
        #
        # 指纹必须精确到 app.code（2026-11-12 审查修正）：identity 动作的
        # detail 字段**只有 EGO_NOT_RUNNING 一个值** —— endpoint() 把
        # app_endpoint() 的所有非 ok 情况统一包成它，原始原因只留在
        # app.code 里。所以「detail=EGO_NOT_RUNNING」既可能是裸自启，也可能是
        # 端口被别的浏览器抢走（EGO_LITE_PORT_HIJACKED）；后者杀 ego 毫无用处，
        # 还会连带杀掉用户正在用的浏览器。必须再查一次 endpoint 动作拿 app.code，
        # 只对 EGO_LITE_NO_DEBUG_PORT 动手。
        $egoPidsBefore = @(Get-Process ego -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
        $bareAutostart = $false
        if (-not $running -and $identity -and $identity.detail -eq 'EGO_NOT_RUNNING' -and $egoPidsBefore.Count -gt 0) {
            $endpointJson = (& $python (Join-Path $ProjectRoot 'scripts/browser_runtime.py') --root $ProjectRoot --action endpoint 2>&1) -join ' '
            try {
                $endpoint = $endpointJson | ConvertFrom-Json
                $reason = if ($endpoint.app) { $endpoint.app.code } else { '' }
            } catch {
                $reason = ''
            }
            if ($reason -eq 'EGO_LITE_NO_DEBUG_PORT') {
                $bareAutostart = $true
            } else {
                Write-Log ("ego 端口异常但不是裸自启（app.code=$reason），跳过强杀重开，交给人处理") 'WARN'
            }
        }

        if ($bareAutostart) {
            Write-Log ("ego lite 在跑但没带调试端口（开机裸自启，Run 键被 ego 重写）— 重启带 9222（pid: " + ($egoPidsBefore -join ',') + "）")
            $egoExe = $browserCfg.executable  # config 解析成功时这就是 ego.exe 本体
            # 杀进程必须走 ego_browser._kill_app()：它带 /T 杀整棵进程树，并且
            # **轮询等到一个 ego.exe 都不剩**才返回。裸 taskkill /IM + sleep 3 不行
            # （2026-11-12 13:38 实测踩过）：ego 单实例 + 后台服务架构下，只要还有
            # 一个 ego 进程活着，新起的带 --remote-debugging-port 的实例就会把参数
            # 交给旧实例、自己退化成 --startup-ego-browser-service，端口永远不开。
            $killOut = (& $python -c "import sys; sys.path.insert(0, r'$ProjectRoot\collectors'); sys.path.insert(0, r'$ProjectRoot'); import ego_browser; print('KILLED' if ego_browser._kill_app() else 'KILL_FAILED')" 2>&1) -join ' '
            Write-Log "杀 ego 进程树: $($killOut.Trim())"
            Start-Sleep -Seconds 2
            if (Test-Path -LiteralPath $egoExe) {
                Start-Process -FilePath $egoExe -ArgumentList '--remote-debugging-port=9222', '--restore-last-session'
                Write-Log 'ego lite 已带 --remote-debugging-port=9222 重新拉起'
            } else {
                Write-Log "ego.exe 路径不存在，跳过自愈: $egoExe" 'ERROR'
            }
        }

        # 自愈拉起后必须**等端口真的应答**再往下走。ego 冷启动实测要 8~15 秒，
        # 原来只 sleep 3 秒就判一次 identity，必然失败 → 落进下面的 launch 分支
        # → app_ensure 看到进程在、端口没开，返回 EGO_LITE_RESTART_NEEDED 直接
        # 放弃（2026-11-12 11:58 实测就是这么挂的）。这里改为有界轮询到 90 秒。
        if ($bareAutostart) {
            $healDeadline = (Get-Date).AddSeconds(90)
            $healed = $false
            while ((Get-Date) -lt $healDeadline) {
                Start-Sleep -Seconds 3
                try {
                    $null = Resolve-CollectorBrowser -ProjectRoot $ProjectRoot -PythonPath $python -Action identity
                    $healed = $true; break
                } catch {}
            }
            if ($healed) {
                $running = $true
                Write-Log '自愈后 CDP 已就绪（端口应答正常）'
            } else {
                Write-Log '自愈后 90 秒内 CDP 仍未应答' 'ERROR'
            }
        }

        if (-not $running) {
            try {
                $null = Resolve-CollectorBrowser -ProjectRoot $ProjectRoot -PythonPath $python -Action identity
                $running = $true
                Write-Log '采集浏览器 CDP 端口归属校验通过（自愈后）'
            } catch {
                Write-Log "CDP 端口未就绪: $($_.Exception.Message)"
            }
        }

        if (-not $running) {
            if (-not (Test-Path -LiteralPath $browserCfg.executable)) {
                throw "浏览器可执行文件不存在: $($browserCfg.executable)"
            }
            # 默认无头：采集不需要人看窗口，无头既不占显示器也不抢焦点。
            # 只有 data/browser-mode.json 里存着「需要人工登录」的升级状态时，
            # --mode auto 才会改开可见窗口（通常由保活链登记，2 小时后自动回落）。
            # 拉起逻辑统一走 browser_runtime，不再在这里手拼 --window-* 参数。
            $urls = @(
                'https://sycm.taobao.com/portal/home.htm',
                'https://one.alimama.com/index.html'
            )
            if ($env:TMALL_BI_HOST) { $urls += "https://$env:TMALL_BI_HOST/workTable/productOverview" }
            $launchArgs = @((Join-Path $ProjectRoot 'scripts/browser_runtime.py'),
                            '--action', 'launch', '--mode', 'auto', '--wait-seconds', '90')
            foreach ($u in $urls) { $launchArgs += @('--url', $u) }
            Write-Log "启动采集浏览器（mode auto，默认无头）: $($browserCfg.executable) (port $($browserCfg.port))"
            $launchText = ((& $python @launchArgs 2>&1) -join ' ').Trim()
            Write-Log "启动结果: $launchText"
            $brDeadline = (Get-Date).AddSeconds(60)
            $brOk = $false
            while ((Get-Date) -lt $brDeadline) {
                Start-Sleep -Seconds 2
                try {
                    $null = Resolve-CollectorBrowser -ProjectRoot $ProjectRoot -PythonPath $python -Action identity
                    $brOk = $true; break
                } catch {}
            }
            if ($brOk) { Write-Log '采集浏览器 CDP 已就绪' } else { Write-Log '采集浏览器未在预期时间内开放 CDP' 'ERROR' }
        }
    } catch {
        Write-Log "采集浏览器处理失败: $($_.Exception.Message)" 'ERROR'
    }
}

# ---------- 兜底解析 Python ----------
# 上面两段各自在「需要动手」时才解析 $python；若服务已在跑且传了 -SkipBrowser，
# 走到这里 $python 会是空，第 4/5 步就会报「找不到命令」。
if (-not $python) {
    try {
        . (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
        $python = Resolve-CollectorPython -ProjectRoot $ProjectRoot
    } catch {
        Write-Log "Python 解析失败: $($_.Exception.Message)" 'ERROR'
    }
}

# ---------- 4. 标签页 ----------
if (-not $SkipTabs) {
    try {
        $port = if ($browserCfg -and $browserCfg.port) { $browserCfg.port } else { 0 }
        # ego 拉起后端口是新的（--remote-debugging-port=0），必须重新解析，否则
        # 标签/保险库会去连一个已经不存在的端口。
        $endpoint = Resolve-CollectorEndpoint -ProjectRoot $ProjectRoot -PythonPath $python
        if ($endpoint.ok -eq $true -and $endpoint.port) { $port = [int]$endpoint.port }
        if ($port -le 0) { throw "采集浏览器端点不可用: $($endpoint.code)" }
        $tabsScript = Join-Path $PSScriptRoot 'ensure_collector_tabs.py'
        $tabOut = & $python $tabsScript --port $port 2>&1
        Write-Log ("标签页检查: " + ($tabOut -join ' '))
    } catch {
        Write-Log "标签页检查失败: $($_.Exception.Message)" 'ERROR'
    }
}

# ---------- 4.5 会话保险库：把登录态找回来 ----------
# 2026-10-28 根因：这台机器三个采集平台（生意参谋/万相台/边界BI）的身份 cookie
# 全是 session cookie（expires=-1），Chrome 退出时一律丢弃，所以「保留 profile」
# 永远救不回登录态——每晚关机就等于注销。保险库在一开始就做两件事：
#   a) restore：把上次登录有效期内快照的 cookie 写回这个新进程；
#   b) keepalive：探活（导航到目标页确认真的登上了）→ 把 session cookie 就地改写
#      成 N 天持久过期 → 重新快照。
# 改写持久过期是让「重启不丢」成立的机制：服务端只看 Cookie 头，有效期对我们
# 有利，所以下一次开机 profile 自己就带着登录态，保险库只是双保险。
if (-not $SkipSessionVault) {
    try {
        $port = if ($browserCfg -and $browserCfg.port) { $browserCfg.port } else { 0 }
        $endpoint = Resolve-CollectorEndpoint -ProjectRoot $ProjectRoot -PythonPath $python
        if ($endpoint.ok -eq $true -and $endpoint.port) { $port = [int]$endpoint.port }
        if ($port -le 0) { throw "采集浏览器端点不可用: $($endpoint.code)" }
        $vaultScript = Join-Path $PSScriptRoot 'collector_session_vault.py'
        $restoreOut = & $python $vaultScript restore --platforms all --port $port --json 2>&1
        Write-Log ("会话恢复: " + ($restoreOut -join ' '))
        $keepOut = & $python $vaultScript keepalive --platforms all --port $port --days $SessionCookieDays --navigate --json 2>&1
        Write-Log ("会话保活: " + ($keepOut -join ' '))
    } catch {
        Write-Log "会话保险库处理失败: $($_.Exception.Message)" 'WARN'
    }
}

# ---------- 4.6 窗口落位：自动化窗口只出现在副显示器 ----------
# 用户要求（2026-10-28）：采集与所有 AI 操作都在另一个显示器执行，不占主屏。
# --window-position 只对「本次冷启动的进程」生效；浏览器若由人手工拉起、或上次
# 关机前窗口停在了主屏，就得搬。这里按采集浏览器可执行文件所在目录过滤，
# 只搬自动化那个 profile 的窗口，操作者自己的 Chrome 一律不动。
# 最小化的窗口不还原（它没挡住任何东西，还原反而会弹到人眼前）。
if (-not $SkipWindowPlacement) {
    try {
        $modeScript = Join-Path $ProjectRoot 'collectors/browser_mode.py'
        $modePlan = ((& $python $modeScript --action plan --json 2>&1) -join "`n") | ConvertFrom-Json -ErrorAction Stop
        if ($modePlan.headless) {
            # 无头进程没有窗口可搬；此时搬窗只会去碰别人开的窗口。
            Write-Log '窗口落位: 本次为无头模式，跳过搬窗。'
        } else {
            $layoutScript = Join-Path $ProjectRoot 'collectors/display_layout.py'
            $moveOut = & $python $layoutScript --action move --json 2>&1
            $move = ($moveOut -join "`n") | ConvertFrom-Json -ErrorAction Stop
            $movedCount = @($move.move.moved).Count
            Write-Log ("窗口落位: " + $move.move.code + " 命中 $movedCount 个窗口 (" + $move.placement.monitor + ")")
        }
    } catch {
        Write-Log "窗口落位失败（不影响采集）: $($_.Exception.Message)" 'WARN'
    }
}

# ---------- 5. 刷新 cookie 缓存文件 ----------
# 2026-10-22 事故：cookie 文件未超 PLATFORM_MAX_AGE(7天) 时采集器只用文件、不回源，
# 而淘宝 cookie 实际 4 天内就会滚动，导致「浏览器已登录但采集报未登录」。
# 每次开机从同一个浏览器 profile 重新导出，消除这个盲区。
# BI 不在此列（cookie_store 对 bi 明确要求人工显式刷新）。
if (-not $SkipCookies) {
    try {
        $refreshScript = Join-Path $PSScriptRoot 'refresh_collector_cookies.py'
        $cookieOut = & $python $refreshScript --json 2>&1
        Write-Log ("cookie 刷新: " + ($cookieOut -join ' '))
    } catch {
        Write-Log "cookie 刷新失败（不影响采集，采集器会自行回退）: $($_.Exception.Message)" 'WARN'
    }
}

Write-Log '=== 开机编排结束 ==='
Exit-WithLease 0
