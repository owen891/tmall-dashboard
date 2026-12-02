# ============================================================
# 每日全量采集（纯脚本主链路，不依赖 DSH 宿主 / 不依赖模型额度）
#
# 背景（2026-10-22）：
#   原先 09:00 的采集由 DSH 自动化驱动。模型账号一旦被限流（429 QUOTA），
#   自动化在第一步就死掉，一个采集批次都跑不了——2026-10-22 实测只活了 48 秒。
#   采集本身是纯脚本活，不该被模型额度绑架。
#
#   本脚本接管 09:00 的全量采集：按 4 批顺序跑，批间留间隔降低平台风控风险。
#   DSH 自动化改成 09:45 的「巡检与介入」——只有真的出缺口时才动用模型。
#
# 幂等/并发：采集器都是 upsert；run_daily_collect.ps1 自带 collect.lock 互斥，
#           与兜底链重叠时后来者直接 SKIP 退出，不会双链并发。
#
# 用法：
#   .\scripts\daily_collect_all.ps1
#   .\scripts\daily_collect_all.ps1 -Date 2026-10-21
#   .\scripts\daily_collect_all.ps1 -BatchGapSeconds 0     # 调试：批间不等待
#   .\scripts\daily_collect_all.ps1 -SkipAggregate         # 只采不汇总
# ============================================================

param(
    [string]$Date = '',
    [int]$BatchGapSeconds = 180,
    [switch]$SkipAggregate,
    # 只跳过 BI 批（bi_daily/bi_wide/bi_monthly），其余三批照采。
    # 2026-11-09 新增：BI 登录态失效时，sycm/万相台/市场数据本来能采，
    # 整链拦截会让它们陪跑失败。由 E:\collect\jobs\run-job.ps1 自动传入。
    [switch]$SkipBI
)

$ErrorActionPreference = 'Continue'

# ---------- 宿主自愈 ----------
# run_daily_collect.ps1 是 UTF-8 无 BOM 且含中文：Windows PowerShell 5.1 会按 ANSI
# 解码，报 "Missing closing '}'" 解析失败，而且**退出码仍是 0**，会静默漏采。
# 这里若检测到 5.1，自动改用 PowerShell 7 重跑本脚本。
if ($PSVersionTable.PSVersion.Major -lt 7) {
    $pwshPath = Join-Path $env:ProgramFiles 'PowerShell\7\pwsh.exe'
    if (Test-Path -LiteralPath $pwshPath) {
        $relaunchArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $PSCommandPath)
        if ($Date) { $relaunchArgs += @('-Date', $Date) }
        $relaunchArgs += @('-BatchGapSeconds', [string]$BatchGapSeconds)
        if ($SkipAggregate) { $relaunchArgs += '-SkipAggregate' }
        if ($SkipBI) { $relaunchArgs += '-SkipBI' }
        & $pwshPath @relaunchArgs
        exit $LASTEXITCODE
    }
    Write-Warning '未找到 PowerShell 7，run_daily_collect.ps1 在 5.1 下会解析失败，本次采集可能无效。'
}

$ProjectRoot = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
$LogDir = if ($env:TMALL_LOG_DIR) { $env:TMALL_LOG_DIR } else { Join-Path $ProjectRoot 'logs' }
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
$LogFile = Join-Path $LogDir ("daily-collect-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

# ---------- 0. 目标日期与零产出凭据 ----------
# yield 必须在所有可能失败的路径之前定义，并且每次启动先删除目标日旧文件。
# 否则一次真实补采会继续保留上一次“租约忙”的零产出标记，状态与事实相反。
if (-not $Date) {
    $Date = (Get-Date).AddDays(-1).ToString('yyyy-MM-dd')
} else {
    $parsedDate = [datetime]::MinValue
    if (-not [datetime]::TryParseExact($Date, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$parsedDate)) {
        Write-Error "目标日期格式无效: $Date（要求 YYYY-MM-DD）"
        exit 24
    }
}
$YieldPath = Join-Path $LogDir ('collect-yield-{0}.json' -f $Date)
Remove-Item -LiteralPath $YieldPath -Force -ErrorAction SilentlyContinue

function Write-Yield {
    param(
        [Parameter(Mandatory = $true)][string]$Reason,
        [string]$Code = '',
        [bool]$Collected = $false,
        [int]$Attempted = 0,
        [int]$CollectedBatches = 0,
        [int]$FailedBatches = 0,
        [object[]]$Remaining = @(),
        [hashtable]$Details = @{}
    )
    $payload = [ordered]@{
        date              = $Date
        reason            = $Reason
        code              = $Code
        collected         = $Collected
        attempted_batches = $Attempted
        collected_batches = $CollectedBatches
        failed_batches    = $FailedBatches
        remaining         = @($Remaining)
        details           = $Details
        recorded_at       = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    }
    [System.IO.File]::WriteAllText($YieldPath, ($payload | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding $false))
}

$env:PYTHONIOENCODING = 'utf-8'
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $OutputEncoding

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Output $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Test-Cdp {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(3000) -and $client.Connected
        $client.Close()
        return [bool]$ok
    } catch {
        return $false
    }
}

Write-Log '=== 每日全量采集开始 ==='
Write-Log "日志文件: $LogFile"

# ---------- 1. 解析 runtime ----------
try {
    . (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
    $python = Resolve-CollectorPython -ProjectRoot $ProjectRoot
    Write-Log "Python: $python"
} catch {
    Write-Log "Python runtime 解析失败: $($_.Exception.Message)" 'ERROR'
    Write-Yield -Reason 'runtime_unavailable' -Code 'RUNTIME_CONFIG_INVALID' -Details @{ error = $_.Exception.Message }
    # 20 = RUNTIME_CONFIG_INVALID，与 auto-collect.ps1 同码：同一个失败必须在
    # 整条链上给出同一个退出码，否则计划任务的 LastTaskResult 无法统一判读。
    exit 20
}

$env:TMALL_COLLECT_PYTHON = $python
# 端口不再写死：ego 每次重启协商新端口，问一次当前活端点；没在跑就 -Ensure 拉起。
if (-not $env:TMALL_CDP_PORT) {
    $endpoint = Resolve-CollectorEndpoint -ProjectRoot $ProjectRoot -PythonPath $python -Ensure `
        -Url @('https://sycm.taobao.com/portal/home.htm', 'https://one.alimama.com/index.html')
    if ($endpoint.ok -eq $true -and $endpoint.port) {
        $env:TMALL_CDP_PORT = [string]$endpoint.port
        Write-Log "CDP 端点: $($env:TMALL_CDP_PORT)（backend=$($endpoint.backend)）"
    } else {
        Write-Log "采集浏览器端点解析失败: $($endpoint.code)" 'ERROR'
    }
}

# ---------- 1.5 采集浏览器跨项目互斥 ----------
# 这台机器只有一个采集浏览器 profile / 一个 CDP 端口，却被好几个项目同时使用：
# 本仓库的采集链、主图视频上传的挂载脚本、tmallshangjia 的上架流程、BI采集的刷新
# 工具。两边同时驱动会互相抢标签页、互相顶掉登录态（2026-10-28 实测同一时刻有两
# 份 daily_collect_all.ps1 在跑，保活探活直接 PROBE_FAILED）。
# logs/collect.lock 只在单仓库内生效，跨项目等于没有，所以这里改用机器级租约。
# 拿不到不是失败：说明别的项目正在用浏览器，本次让行即可，别把结果写成 failed。
$leaseToken = ''
$leaseWaitSeconds = if ($env:TMALL_BROWSER_LEASE_WAIT) { [int]$env:TMALL_BROWSER_LEASE_WAIT } else { 900 }
try {
    . (Join-Path $PSScriptRoot 'browser_lease.ps1')
    $lease = Enter-BrowserLease -Python $python -ProjectRoot $ProjectRoot `
        -Owner 'tmall-dashboard:daily' -Purpose 'collect' `
        -TtlSeconds 7200 -WaitSeconds $leaseWaitSeconds `
        -Log { param($m, $l = 'INFO') Write-Log $m $l }
    if ($lease.Ok) {
        $leaseToken = $lease.Token
        # 透传给 run_daily_collect.ps1：子进程看到 token 就不再重复抢租约
        $env:TMALL_BROWSER_LEASE_TOKEN = $leaseToken
    } else {
        Write-Yield -Reason 'browser_lease_busy' -Code "$($lease.Code)" -Details @{
            lease_owner = "$($lease.Owner)"; waited_seconds = $leaseWaitSeconds
        }
        Write-Log "采集浏览器被占用或租约不可用（$($lease.Code)），本次未启动采集。" 'ERROR'
        Write-Log "本次运行没有采集任何数据（$Date 的数据仍未补齐），按零产出失败退出。" 'ERROR'
        Write-Log "零产出标记: $YieldPath" 'ERROR'
        exit 75
    }
} catch {
    # 租约机制损坏时不能绕过互斥继续驱动共享浏览器；宁可失败等待人工修复。
    Write-Log "浏览器租约不可用: $($_.Exception.Message)" 'ERROR'
    Write-Yield -Reason 'browser_lease_unavailable' -Code 'LEASE_MECHANISM_ERROR' -Details @{ error = $_.Exception.Message }
    exit 75
}

function Exit-WithLease {
    param([int]$Code, [string]$Reason = '')
    if ($Code -ne 0 -and $Reason) {
        Write-Yield -Reason $Reason -Code ("EXIT_{0}" -f $Code)
    }
    if ($leaseToken) {
        try { Exit-BrowserLease -Python $python -ProjectRoot $ProjectRoot -Token $leaseToken | Out-Null } catch {}
        $script:leaseToken = ''
        $env:TMALL_BROWSER_LEASE_TOKEN = ''
    }
    exit $Code
}

# ---------- 2. 目标日期 ----------
Write-Log "目标日期: $Date"

# ---------- 3. 前置：CDP 必须通 ----------
# 注意：Windows PowerShell 5.1 的 Invoke-WebRequest 没有 -NoProxy（PS7 才有），
# 这里用 TCP 探测，既不依赖参数版本，也不受系统代理影响。
# 2026-10-26 事故：登录发生在 09:01:05，boot-collector.ps1 到 09:01:15 才把 CDP
# 拉起来；09:00 那一轮因「未登录不能跑 Interactive 任务」被整轮丢掉。补跑与开机
# 编排几乎同时发生，一次性探测必然撞在浏览器启动的空窗里，于是整批采集以 exit 21
# 直接放弃、主链路一整天零产出，只能靠 10:30 的补采兜底。
# 浏览器是开机之后才起来的，等它几分钟远比丢掉一整天划算，改为有界等待。
$CdpWaitSeconds = if ($env:TMALL_CDP_WAIT_SECONDS) { [int]$env:TMALL_CDP_WAIT_SECONDS } else { 300 }
if (-not $env:TMALL_CDP_PORT) {
    # 端点还没解析出来（ego 没启动）：盲等一个不存在的端口没有意义，直接交给下面的
    # 按需拉起分支。
    $CdpWaitSeconds = 5
}
$cdpDeadline = (Get-Date).AddSeconds($CdpWaitSeconds)
$cdpOk = $false
$cdpWaited = 0
while ($true) {
    $cdpOk = Test-Cdp -Port ([int]$env:TMALL_CDP_PORT)
    if ($cdpOk) { break }
    if ((Get-Date) -ge $cdpDeadline) { break }
    if ($cdpWaited -eq 0) { Write-Log "CDP $($env:TMALL_CDP_PORT) 未就绪，等待浏览器启动（最多 ${CdpWaitSeconds} 秒）..." 'WARN' }
    Start-Sleep -Seconds 5
    $cdpWaited += 5
}

if (-not $cdpOk) {
    # 2026-10-28：浏览器不常驻是本机常态（用户随手关、晚上关机），所以「等不到
    # 就整轮放弃」等于把采集绑死在开机那一刻。改为最后再按需拉一次：用同一个
    # data/collector-browser.json 的 executable/profile/port 启动，身份校验仍成立。
    Write-Log "CDP $($env:TMALL_CDP_PORT) 等待 ${CdpWaitSeconds} 秒后仍不通，尝试按需拉起浏览器..." 'WARN'
    try {
        $runtimeScript = Join-Path $PSScriptRoot 'browser_runtime.py'
        $biUrl = if ($env:TMALL_BI_HOST) { "https://$env:TMALL_BI_HOST/workTable/productOverview" } else { '' }
        $launchArgs = @($runtimeScript, '--action', 'launch', '--mode', 'auto', '--wait-seconds', '90',
                        '--url', 'https://sycm.taobao.com/portal/home.htm',
                        '--url', 'https://one.alimama.com/index.html')
        if ($biUrl) { $launchArgs += @('--url', $biUrl) }
        $launchOut = & $python @launchArgs 2>&1
        Write-Log ("按需拉起: " + (($launchOut -join ' ').Trim()))
        # ego 拉起后端口是新的（--remote-debugging-port=0），必须重新解析再探活，
        # 否则会一直探测拉起前那个已经不存在的端口。
        $refreshed = Resolve-CollectorEndpoint -ProjectRoot $ProjectRoot -PythonPath $python
        if ($refreshed.ok -eq $true -and $refreshed.port) {
            if ([string]$refreshed.port -ne [string]$env:TMALL_CDP_PORT) {
                Write-Log "CDP 端口更新: $($env:TMALL_CDP_PORT) -> $($refreshed.port)"
                $env:TMALL_CDP_PORT = [string]$refreshed.port
            }
        }
    } catch {
        Write-Log "按需拉起失败: $($_.Exception.Message)" 'ERROR'
    }
    $cdpDeadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $cdpDeadline) {
        if (Test-Cdp -Port ([int]$env:TMALL_CDP_PORT)) { $cdpOk = $true; break }
        Start-Sleep -Seconds 3
    }
}

if (-not $cdpOk) {
    Write-Log "CDP $($env:TMALL_CDP_PORT) 仍未就绪（含按需拉起），本次不采集。" 'ERROR'
    Write-Log '（开机编排 boot-collector.ps1 也负责拉起浏览器；请检查计划任务 TmallDashboard-Boot）' 'ERROR'
    Write-Log '=== 每日全量采集结束（浏览器未就绪） ==='
    Exit-WithLease 21 "cdp_unavailable"
}
if ($cdpWaited -gt 0) {
    Write-Log "CDP $($env:TMALL_CDP_PORT) 可用（等待 $cdpWaited 秒后就绪）"
} else {
    Write-Log "CDP $($env:TMALL_CDP_PORT) 可用"
}

# ---------- 4. 分批采集 ----------
# 批定义外置到 scripts/collect_batches.json（2026-10-28）。
# 为什么：原来这里硬编码 4 个批，而 api/collect_api.py 的 DATA_SOURCES 是另一份
# 「哪些源存在」的权威清单，两者没有任何一致性校验。实测漂移：DATA_SOURCES 注册
# 9 个源，日常链只跑 6 个，dts_market / dmp_shop / dmp_competition 从来没被排程，
# 也没人发现。现在批定义只有一份，改批次不用改脚本；
# `python scripts\collect_batches.py --validate` 负责校验与 DATA_SOURCES 不漂移。
$collectScript = Join-Path $PSScriptRoot 'run_daily_collect.ps1'
$batchesFile = Join-Path $PSScriptRoot 'collect_batches.json'
if (-not (Test-Path -LiteralPath $batchesFile)) {
    Write-Log "批定义缺失：$batchesFile（不知道要采哪些源）" 'ERROR'
    Write-Log '=== 每日全量采集结束（批定义缺失） ==='
    Exit-WithLease 22 "batch_definition_invalid"
}
try {
    $batchDoc = Get-Content -LiteralPath $batchesFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $batches = @($batchDoc.daily_batches | ForEach-Object {
        [pscustomobject]@{
            Key            = [string]$_.key
            Name           = [string]$_.name
            Sources        = @($_.sources)
            TimeoutSeconds = $(if ($_.timeout_seconds) { [int]$_.timeout_seconds } else { 600 })
        }
    })
} catch {
    Write-Log "批定义解析失败：$($_.Exception.Message)" 'ERROR'
    Write-Log '=== 每日全量采集结束（批定义解析失败） ==='
    Exit-WithLease 22 "batch_definition_invalid"
}

# -SkipBI：跳过「需要 BI 登录」的源，但保留不需要登录的本地聚合（2026-11-09）。
#
# 早期实现是把整个 bi 批剔掉（`$_.Key -ne 'bi'`），这有个漏洞：
# bi 批含 bi_daily / bi_wide / bi_monthly 三个源，其中
#   bi_daily / bi_wide  → 走 CDP 拉 BI 页面，需要登录态
#   bi_monthly          → aggregate_monthly.py，把当月 staging 聚合成月度事实，**不需要浏览器**
# 整批剔掉会让 bi_monthly 这个本来能跑的源被误跳过（实测 monthly_data 2026-11 有 2788 行，
# 却因为降级不再更新）。
# 现在只把需要登录的两个源从批里摘掉；bi_monthly 单独成批继续跑。
#
# 过滤放在批定义加载之后、批次循环之前，`collect_batches.json` 本身不动，
# 保持「批定义只有一份」的约束（validate 校验的对象不变）。
if ($SkipBI) {
    $biLoginSources = @('bi_daily', 'bi_wide')
    $before = $batches.Count
    $rebuilt = @()
    foreach ($b in $batches) {
        if ($b.Key -eq 'bi') {
            $kept = @($b.Sources | Where-Object { $biLoginSources -notcontains $_ })
            if ($kept.Count -gt 0) {
                # 还有不需要登录的源（bi_monthly）→ 保留这部分，改个名便于日志辨认
                $rebuilt += [pscustomobject]@{
                    Key            = 'bi_local'
                    Name           = ($b.Name + '（仅本地聚合）')
                    Sources        = $kept
                    TimeoutSeconds = $b.TimeoutSeconds
                }
                Write-Log ("-SkipBI：bi 批保留 [{0}]（不需要登录）" -f ($kept -join ',')) 'WARN'
            } else {
                Write-Log '-SkipBI：bi 批全部源都需要登录，整批剔除' 'WARN'
            }
        } else {
            $rebuilt += $b
        }
    }
    $batches = @($rebuilt)
    Write-Log ("-SkipBI：批次 {0} → {1}，其余源照采" -f $before, $batches.Count) 'WARN'
}
if ($batches.Count -eq 0) {
    Write-Log '批定义里没有任何批次，拒绝以「全部跳过」的方式报成功。' 'ERROR'
    Write-Log '=== 每日全量采集结束（批定义为空） ==='
    Exit-WithLease 22 "batch_definition_invalid"
}
Write-Log ("批定义: {0} 批（{1}）" -f $batches.Count, (($batches | ForEach-Object { $_.Key }) -join ', '))

# ---------- 4.5 确保 BI 标签页存在 ----------
# collect_overview_full.py 首选 requests 直调（读文件 cookie），失败才回退 CDP 页面模式。
# CDP 模式的 connect() 硬性要求已有一个 URL 含 /workTable/productOverview 的标签页，
# 否则抛「未找到 productOverview 页面标签」。而 boot-collector.ps1 的
# ensure_collector_tabs 只在开机/登录时跑一次：BI 登录态一旦失效，该标签页会被重定向
# 到 /login，之后按路径判断又「不存在」，采集前却没有人补开，兜底模式就彻底失效。
# 2026-10-29 09:35 那轮 BI 日度失败即此形态（requests 未启用时直接死在 CDP 兜底上）。
# 这里在跑批前补一次：只补标签页，不碰登录态。
if ($batches | Where-Object { $_.Sources -contains 'bi_daily' }) {
    $tabsScript = Join-Path $PSScriptRoot 'ensure_collector_tabs.py'
    if (Test-Path -LiteralPath $tabsScript) {
        Write-Log '[bi] 检查 productOverview 标签页'
        try {
            $tabOut = ((& $python $tabsScript --port ([int]$env:TMALL_CDP_PORT) --json 2>&1) -join ' ').Trim()
            Write-Log ("[bi] 标签页检查: " + $tabOut)
            if ($tabOut -match '"ok"\s*:\s*false') {
                Write-Log '[bi] 标签页补开失败，BI 日度本批可能失败（登录态或 CDP 异常）' 'WARN'
            }
        } catch {
            Write-Log ("[bi] 标签页检查异常: {0}" -f $_.Exception.Message) 'WARN'
        }
        # 补开标签页后 BI 前端还要加载完才能读到表格，给一个短暂缓冲。
        Start-Sleep -Seconds 8
    } else {
        Write-Log ("[bi] 缺少 $tabsScript，跳过标签页检查") 'WARN'
    }
}

$results = @()
$index = 0
foreach ($batch in $batches) {
    $index++
    if ($index -gt 1 -and $BatchGapSeconds -gt 0) {
        Write-Log ("批间等待 {0} 秒（降低平台请求密度）..." -f $BatchGapSeconds)
        Start-Sleep -Seconds $BatchGapSeconds
    }

    $srcLiteral = "@('" + ($batch.Sources -join "','") + "')"
    Write-Log ("--- 批 {0}/{1}: {2} ---" -f $index, $batches.Count, $batch.Name)
    Write-Log ("执行: .\scripts\run_daily_collect.ps1 -Sources $srcLiteral -Start $Date")

    # 子脚本落一份结构化运行结果（outcome/succeeded/failed/skipped）。
    # 修复前这里靠正则抓子日志里的「成功: X, 失败: Y」——跳过与成功都写 0 失败，
    # 而且日志格式一改就静默失配（抓不到时只写「(未从子日志读到统计行)」当无事发生）。
    $childResult = Join-Path $LogDir ("daily-batch-{0}-{1}.result.json" -f $batch.Key, (Get-Date -Format 'yyyyMMdd-HHmmss'))

    # 必须把目标日期透传下去：修复前不带 -Start，子进程采「它自己算的昨天」，
    # 用 -Date 指定历史日期重采时永远采不到目标日。
    # 批级超时：run_daily_collect.ps1 的 $TIMEOUT_SECONDS 取自环境变量，
    # 而每个批是独立调用，所以在这里按批设定再还原。原来全链统一 600 秒，
    # sycm_item_flow 逐商品串行采集（每品 2-5 秒）必然被砍。
    $previousTimeout = $env:TMALL_COLLECT_TIMEOUT_SECONDS
    $env:TMALL_COLLECT_TIMEOUT_SECONDS = [string]$batch.TimeoutSeconds
    Write-Log ("批 {0} 超时预算 {1} 秒" -f $batch.Key, $batch.TimeoutSeconds)
    try {
        & $collectScript -Sources $batch.Sources -Start $Date -End $Date -ResultFile $childResult 2>&1 |
            ForEach-Object { Add-Content -LiteralPath $LogFile -Value $_ -Encoding UTF8 }
        $batchExit = $LASTEXITCODE
    } finally {
        if ($null -eq $previousTimeout) {
            Remove-Item Env:\TMALL_COLLECT_TIMEOUT_SECONDS -ErrorAction SilentlyContinue
        } else {
            $env:TMALL_COLLECT_TIMEOUT_SECONDS = $previousTimeout
        }
    }

    # 优先用结果文件判定这一批实际采到什么，再退回退出码。
    $batchOutcome = 'unknown'
    $batchSucceeded = 0
    $batchFailed = 0
    $batchSkipped = 0
    if (Test-Path -LiteralPath $childResult) {
        try {
            $child = Get-Content -LiteralPath $childResult -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($child.outcome) { $batchOutcome = [string]$child.outcome }
            if ($null -ne $child.succeeded) { $batchSucceeded = [int]$child.succeeded }
            if ($null -ne $child.failed) { $batchFailed = [int]$child.failed }
            if ($null -ne $child.skipped) { $batchSkipped = [int]$child.skipped }
        } catch {
            Write-Log ("批 {0} 结果文件无法解析: {1}" -f $batch.Key, $_.Exception.Message) 'WARN'
        }
    } else {
        Write-Log ("批 {0} 未产出结果文件: {1}" -f $batch.Key, $childResult) 'WARN'
    }

    $statLine = "outcome=$batchOutcome 成功=$batchSucceeded 失败=$batchFailed 跳过=$batchSkipped exit=$batchExit"
    $level = if ($batchExit -eq 0 -and $batchOutcome -eq 'succeeded') { 'INFO' } else { 'ERROR' }
    Write-Log ("批 {0} 退出码 {1} | {2}" -f $batch.Key, $batchExit, $statLine) $level

    $results += [pscustomobject]@{
        Key       = $batch.Key
        Name      = $batch.Name
        Exit      = $batchExit
        Outcome   = $batchOutcome
        Succeeded = $batchSucceeded
        Failed    = $batchFailed
        Skipped   = $batchSkipped
        Stat      = $statLine
        Log       = $childResult
    }
}

# ---------- 5. 汇总（仅当 daily_data 有数据） ----------
$gapScript = Join-Path $PSScriptRoot 'check_collect_gaps.py'
$dailyRows = 0
try {
    $gapText = ((& $python $gapScript --date $Date --json 2>&1) -join "`n").Trim()
    $gap = $gapText | ConvertFrom-Json
    if ($gap.tables.daily_data) { $dailyRows = [int]$gap.tables.daily_data.rows }
} catch {
    Write-Log "缺口检查失败（不影响已采数据）: $($_.Exception.Message)" 'WARN'
}

$aggExit = $null
if ($SkipAggregate) {
    Write-Log '按参数跳过汇总。'
} elseif ($dailyRows -le 0) {
    Write-Log "daily_data 在 $Date 无数据（BI 未出数），跳过汇总：聚合以 daily_data 为输入，无数据无意义。" 'WARN'
} else {
    Write-Log '--- 批 5/5: 门店事实汇总 ---'
    $aggLog = Join-Path $LogDir ("daily-aggregate-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    # 按目标日期聚合：回看窗口以「今天」为锚，用 -Date 指定历史日期时两者未必相交。
    #
    # 绝不用 `& script 2>&1 | Tee-Object ... | ForEach-Object`：2026-10-28 09:31
    # 实测该写法在子 python 退出后父 pwsh 卡死在管道等待（11 个线程全
    # Wait-UserRequest，`$LASTEXITCODE` 永远取不到），整轮 Daily 挂到 PT2H 墙钟
    # 被强杀（LastTaskResult=0x41306）。改成显式进程 + 输出文件 + 有界等待。
    $aggTimeout = 2400
    if ($env:TMALL_AGGREGATE_TIMEOUT_SECONDS) {
        $parsedTimeout = 0
        if ([int]::TryParse($env:TMALL_AGGREGATE_TIMEOUT_SECONDS, [ref]$parsedTimeout) -and $parsedTimeout -gt 0) {
            $aggTimeout = $parsedTimeout
        }
    }
    $aggStdout = Join-Path $LogDir ("daily-aggregate-{0}.stdout.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    $aggStderr = $aggStdout -replace '\.stdout\.log$', '.stderr.log'
    $aggExit = 1
    $aggProcess = $null
    try {
        $aggProcess = Start-Process -FilePath 'powershell.exe' -ArgumentList @(
            '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', (Join-Path $PSScriptRoot 'aggregate_store_daily_task.ps1'),
            '-Dates', $Date
        ) -NoNewWindow -PassThru `
            -RedirectStandardOutput $aggStdout -RedirectStandardError $aggStderr
        # PowerShell 5.1 的 Process.ExitCode 只在句柄被缓存后才可读：不先摸一下
        # $Process.Handle，WaitForExit 之后 ExitCode 恒为 $null（本机实测）。
        try { $null = $aggProcess.Handle } catch { }
        if (-not $aggProcess.WaitForExit($aggTimeout * 1000)) {
            Write-Log ("汇总超过 {0} 秒未完成，强制结束进程 {1}" -f $aggTimeout, $aggProcess.Id) 'ERROR'
            try { Stop-Process -Id $aggProcess.Id -Force -ErrorAction Stop } catch { }
            $aggExit = 124
        } else {
            $aggProcess.WaitForExit()
            $aggProcess.Refresh()
            $exitCode = $aggProcess.ExitCode
            if ($null -eq $exitCode) {
                Write-Log '汇总子进程退出码不可读（PS5.1 句柄未缓存），按失败处理。' 'ERROR'
                $aggExit = 1
            } else {
                $aggExit = [int]$exitCode
            }
        }
    } catch {
        Write-Log ("汇总启动失败: {0}" -f $_.Exception.Message) 'ERROR'
        $aggExit = 1
    }
    # 子进程输出是 UTF-8；显式按 UTF-8 解码，否则 PS5.1 会按 ANSI 读成乱码。
    foreach ($stream in @($aggStdout, $aggStderr)) {
        if (-not (Test-Path -LiteralPath $stream)) { continue }
        foreach ($line in [System.IO.File]::ReadLines($stream, [System.Text.Encoding]::UTF8)) {
            Add-Content -LiteralPath $aggLog -Value $line -Encoding UTF8
            Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
        }
    }
    Write-Log ("汇总退出码: {0}（明细见 {1}）" -f $aggExit, $aggLog) $(if ($aggExit -eq 0) { 'INFO' } else { 'ERROR' })
}

# ---------- 6. 复核 ----------
# 复核按目标日期做三层分区验收，不再只看退出码：采集器 exit 0 只代表脚本跑完。
$afterText = ((& $python $gapScript --date $Date --json 2>&1) -join "`n").Trim()
Write-Log ("复核: " + $afterText)

$remaining = @('gap_check_failed')
$afterAggregateNeeded = $true
$tableStatus = @{}
$requiredGapTables = @(
    'daily_data',
    'sycm_flow_source_daily',
    'sycm_item_flow_source_daily',
    'sycm_market_item_rank',
    'promotion_daily_facts',
    'store_daily_facts'
)
try {
    $afterGap = $afterText | ConvertFrom-Json -ErrorAction Stop
    $remaining = @($afterGap.missing_sources)
    $afterAggregateNeeded = [bool]$afterGap.aggregate_needed
    # 不以 ok/missing_sources 单字段放行：六张表逐一要求 status=verified 且 rows>0。
    foreach ($tableName in $requiredGapTables) {
        $table = $afterGap.tables.$tableName
        $status = if ($table) { [string]$table.status } else { 'missing' }
        $rows = if ($table) { [int]$table.rows } else { 0 }
        $source = if ($table) { [string]$table.source } else { $tableName }
        $tableStatus[$tableName] = [ordered]@{ status = $status; rows = $rows; source = $source }
        if ($status -ne 'verified' -or $rows -le 0) {
            if ($tableName -eq 'store_daily_facts') {
                $afterAggregateNeeded = $true
                if ($remaining -notcontains 'aggregate') { $remaining += 'aggregate' }
            } elseif ($source -and $remaining -notcontains $source) {
                $remaining += $source
            }
        }
    }
    $remaining = @($remaining | Where-Object { $_ } | Select-Object -Unique)
} catch {
    Write-Log ("复核结果无法解析，按缺口失败关闭: {0}" -f $_.Exception.Message) 'ERROR'
}
if ($remaining.Count -gt 0) {
    Write-Log ("复核仍有缺口或验收未通过: " + ($remaining -join ', ')) 'ERROR'
} else {
    Write-Log '复核通过：六张目标表均为 verified 且行数大于 0。'
}
if ($afterAggregateNeeded) {
    Write-Log ("复核仍显示需重跑汇总（$Date 的 store_daily_facts 未通过验收）") 'ERROR'
}

# ---------- 5c. 标品标签与 BI 同步（2026-11-17） ----------
# 背景：BI 界面「标品袜子」与本地 shop_label 相差 5%（本地漏 88 款 = 3.1 万净销）。
# 以 BI 商品总览导出的「商品标签」列为唯一事实源，覆盖本地 products.shop_label。
$labelSyncScript = Join-Path $PSScriptRoot 'sync_shop_labels_from_bi.py'
$labelExportDir = Join-Path $ProjectRoot '_tmp/bi_export/staged'
$labelXlsx = Get-ChildItem -Path $labelExportDir -Filter '商品总览_*.xlsx' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($labelXlsx -and (Test-Path -LiteralPath $labelSyncScript)) {
    try {
        $syncText = ((& $python $labelSyncScript --xlsx $labelXlsx.FullName --apply --skip-db-backup 2>&1) -join "`n").Trim()
        $syncLast = ($syncText -split "`n" | Where-Object { $_ -match '写库|没有变更|ERR' } | Select-Object -Last 1)
        Write-Log ("标签同步: " + $(if ($syncLast) { $syncLast } else { '已执行' }))
    } catch {
        Write-Log ("标签同步失败: {0}" -f $_.Exception.Message) 'ERROR'
    }
} else {
    Write-Log '标签同步跳过：没有可用的商品总览导出或脚本缺失' 'WARN'
}

# ---------- 6a. 品类标签覆盖率：空标签 GMV 占比 ----------
# 为什么必须有这一步（2026-10-28）：
#   products.shop_label 只有「手工导入生意参谋商品总览」和「人工确认回填」两条写入
#   路径，BI 采集链路不带商家标签（raw_data.tagGroup 恒 '--'）。所以每天新上架的链接
#   天然空标签，而空标签商品不参与任何品类拆分。
#   生产实例：2026-10 空标签 GMV 307 万 / 全店 747 万 = 41.1%，页面表现就是
#   「非标女的数据不对」，但当时没有任何检查发现，全靠人翻数据才发现。
#   阈值：>1% 记 WARN（历史基线 0.02%~0.27%），>5% 直接判失败 —— 不让它再无声累积。
$labelWarnShare = 0.01
$labelFailShare = 0.05
$labelOk = $true
$labelScript = Join-Path $PSScriptRoot 'check_label_coverage.py'
try {
    $labelText = ((& $python $labelScript --month $Date.Substring(0, 7) --json 2>&1) -join "`n").Trim()
    $labelCode = $LASTEXITCODE
    Write-Log ("品类标签覆盖: " + $labelText)
    if ($labelCode -ne 0) {
        $labelOk = $false
        Write-Log ("品类标签覆盖检查失败（退出码 {0}）" -f $labelCode) 'ERROR'
    } else {
        try {
            $label = $labelText | ConvertFrom-Json
            $shareText = ('{0:P2}' -f [double]$label.unlabeled_share)
            # 2026-11-10 用户口径：品类标签天然延后（新链接先卖起来才有人工打标），
            # 「没归类就暂时不归类」。空标签超 5% 只报 ERROR 提醒，不再判整链失败 ——
            # 数据本身采到了，归不归类是标签维护的事，不该让采集链天天红。
            # 检查执行失败/结果解析失败仍然 $labelOk = $false：那是检查本身坏了，得拦。
            if ([double]$label.unlabeled_share -gt $labelFailShare) {
                Write-Log ("空标签 GMV 占比 {0}（{1:N2} / {2:N2}），超过 {3:P0} 上限：{4} 款商品未打品类标签（标签延后属正常，记得补标）" -f `
                        $shareText, [double]$label.unlabeled_amount, [double]$label.total_amount, $labelFailShare, $label.unlabeled_products) 'ERROR'
            } elseif ([double]$label.unlabeled_share -gt $labelWarnShare) {
                Write-Log ("空标签 GMV 占比 {0}（{1} 款），超过 {2:P0} 提示线，建议跑 scripts\backfill_shop_labels.py --month {3}" -f `
                        $shareText, $label.unlabeled_products, $labelWarnShare, $Date.Substring(0, 7)) 'WARN'
            } else {
                Write-Log ("品类标签覆盖正常：空标签占比 {0}（{1} 款）" -f $shareText, $label.unlabeled_products) 'INFO'
            }
        } catch {
            $labelOk = $false
            Write-Log ("品类标签覆盖结果无法解析: {0}" -f $_.Exception.Message) 'ERROR'
        }
    }
} catch {
    $labelOk = $false
    Write-Log ("品类标签覆盖检查执行失败: {0}" -f $_.Exception.Message) 'ERROR'
}

# ---------- 6b. 全历史对账：store_daily_facts vs daily_data ----------
# 为什么必须有这一步（2026-10-28）：
#   check_collect_gaps.py 只验收「目标日期」的分区，aggregate_store_daily.py
#   --skip-if-current 也只比 lookback 窗口。两者都看不见窗口之外某天被算小过。
#   生产实例：sdf 的 2025-09-04..2025-09-30 共 27 天 payment 只有 daily_data 的
#   1/4~1/3（1,380,564.00 vs 4,315,605.83，差 293 万），一年多没被任何检查发现。
#   这一步全历史逐日对账（22GB 库实测 0.8 秒），把这类缺口变成当天的可见失败。
$consistencyScript = Join-Path $PSScriptRoot 'check_store_daily_consistency.py'
$consistencyOk = $true
try {
    $consistencyText = ((& $python $consistencyScript --json 2>&1) -join "`n").Trim()
    $consistencyCode = $LASTEXITCODE
    Write-Log ("全历史对账: " + $consistencyText)
    if ($consistencyCode -ne 0) {
        $consistencyOk = $false
        Write-Log ("全历史对账未通过（退出码 {0}）：store_daily_facts 与 daily_data 不一致" -f $consistencyCode) 'ERROR'
    } else {
        try {
            $consistency = $consistencyText | ConvertFrom-Json
            if ($consistency.ok) {
                Write-Log ("全历史对账通过：{0} 个 (店铺, 日期) 分区全部对得上。" -f $consistency.source_rows) 'INFO'
            } else {
                $consistencyOk = $false
                $badCount = @($consistency.mismatched).Count
                Write-Log ("全历史对账发现 {0} 天金额不一致、{1} 天缺失（详见上方 JSON）" -f $badCount, @($consistency.missing_in_target).Count) 'ERROR'
            }
        } catch {
            $consistencyOk = $false
            Write-Log ("全历史对账结果无法解析: {0}" -f $_.Exception.Message) 'ERROR'
        }
    }
} catch {
    $consistencyOk = $false
    Write-Log ("全历史对账执行失败: {0}" -f $_.Exception.Message) 'ERROR'
}

# ---------- 7. 小结 ----------
$failed = @($results | Where-Object { $_.Exit -ne 0 -or $_.Outcome -ne 'succeeded' })
$collectedBatches = @($results | Where-Object { $_.Exit -eq 0 -and $_.Outcome -eq 'succeeded' }).Count
Write-Log '=== 采集小结 ==='
foreach ($r in $results) {
    $mark = if ($r.Exit -eq 0 -and $r.Outcome -eq 'succeeded') { 'OK  ' } else { 'FAIL' }
    Write-Log ("  [{0}] {1} | {2}" -f $mark, $r.Name, $r.Stat) $(if ($mark -eq 'OK  ') { 'INFO' } else { 'ERROR' })
}
if ($null -ne $aggExit) {
    Write-Log ("  [{0}] 门店事实汇总 | 退出码 {1}" -f $(if ($aggExit -eq 0) { 'OK  ' } else { 'FAIL' }), $aggExit)
}

$summaryOk = (
    $failed.Count -eq 0 -and
    ($null -eq $aggExit -or $aggExit -eq 0) -and
    $remaining.Count -eq 0 -and
    -not $afterAggregateNeeded -and
    $consistencyOk -and
    $labelOk
)
$yieldDetails = @{
    batch_results = @($results | ForEach-Object {
        [ordered]@{ key = $_.Key; exit = $_.Exit; outcome = $_.Outcome; succeeded = $_.Succeeded; failed = $_.Failed; skipped = $_.Skipped }
    })
    tables = $tableStatus
    aggregate_exit = $aggExit
    consistency_ok = [bool]$consistencyOk
    label_ok = [bool]$labelOk
}
Write-Yield -Reason $(if ($summaryOk) { 'completed' } else { 'incomplete' }) `
    -Code $(if ($summaryOk) { 'OK' } else { 'COLLECTION_INCOMPLETE' }) `
    -Collected $summaryOk -Attempted $results.Count -CollectedBatches $collectedBatches `
    -FailedBatches $failed.Count -Remaining $remaining -Details $yieldDetails
Write-Log ('零产出/完成凭据: {0}（collected={1}）' -f $YieldPath, $summaryOk) $(if ($summaryOk) { 'INFO' } else { 'ERROR' })
Write-Log '=== 每日全量采集结束 ==='
if (-not $summaryOk) { Exit-WithLease 1 }
Exit-WithLease 0
