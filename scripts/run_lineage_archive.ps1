# 定时归档历史字段血缘（fact_field_lineage）
# 用法: .\run_lineage_archive.ps1              # dry-run，只出计划
#       .\run_lineage_archive.ps1 -Apply       # 真正归档（删行 + VACUUM）
#
# 背景（2026-10-29 实测）：主库 22.35 GiB，其中 fact_field_lineage 3414 万行、
# 内容 10.5 GB，占全库 75%。2026 年每月 +194 万行。归档工具
# scripts/archive_lineage_raw.py 早已写好并有测试，但**没有任何定时任务调用它**，
# 所以库只增不减 —— 这是主库变大的唯一原因。
#
# 默认 dry-run 是刻意的：归档会 DELETE 历史行且需要 VACUUM，不可逆。
# 先看计划、确认影响面，再决定是否 -Apply。

param(
    [switch]$Apply,
    [int]$OlderThanDays = 180,
    # 归档前先做一份完整快照；这是 archive_lineage_raw.py --apply 的硬要求。
    [string]$BackupDestination = ''
)

$ErrorActionPreference = "Continue"

$PROJECT_DIR = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
try {
    $VENV_PYTHON = Resolve-CollectorPython -ProjectRoot $PROJECT_DIR
} catch {
    Write-Host "[ERROR] 运行时解析失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 20
}

$ARCHIVE_SCRIPT = Join-Path $PROJECT_DIR 'scripts\archive_lineage_raw.py'
$DB_PATH = if ($env:TMALL_DB_PATH) { $env:TMALL_DB_PATH } else { Join-Path $PROJECT_DIR 'data\dashboard.db' }
$LOG_DIR = if ($env:TMALL_LOG_DIR) { $env:TMALL_LOG_DIR } else { Join-Path $PROJECT_DIR 'logs' }
$REPORT_DIR = Join-Path $PROJECT_DIR 'reports'

if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null }
if (-not (Test-Path $REPORT_DIR)) { New-Item -ItemType Directory -Path $REPORT_DIR -Force | Out-Null }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logFile = Join-Path $LOG_DIR "lineage-archive-$stamp.log"
$reportFile = Join-Path $REPORT_DIR "lineage-archive-plan-$stamp.json"

function Write-Log {
    param([string]$Message)
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message"
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

Write-Log "=== 字段血缘归档 ==="
Write-Log "数据库: $DB_PATH"
if (-not (Test-Path $DB_PATH)) {
    Write-Log "✗ 数据库不存在: $DB_PATH"
    exit 1
}
$sizeGiB = [math]::Round((Get-Item $DB_PATH).Length / 1GB, 2)
Write-Log "当前大小: $sizeGiB GiB"
Write-Log "归档窗口: 早于 $OlderThanDays 天"

$argv = @($ARCHIVE_SCRIPT, '--database', $DB_PATH, '--older-than-days', "$OlderThanDays",
          '--output', $reportFile)
if ($Apply) {
    if (-not $BackupDestination) {
        $BackupDestination = Join-Path $PROJECT_DIR "data\backups\pre-lineage-archive-$stamp.db"
    }
    Write-Log "模式: APPLY（先备份到 $BackupDestination）"
    $argv += @('--include-derived', '--apply', '--backup-destination', $BackupDestination)
} else {
    Write-Log "模式: DRY-RUN（不删除任何数据；加 -Apply 才执行）"
}

$output = & $VENV_PYTHON @argv 2>&1
$exitCode = $LASTEXITCODE
Write-Log "退出码: $exitCode"
foreach ($line in $output) { Write-Log "  $line" }

if ($exitCode -ne 0) {
    Write-Log "✗ 归档失败"
    exit $exitCode
}

$sizeAfter = [math]::Round((Get-Item $DB_PATH).Length / 1GB, 2)
Write-Log "完成。大小: $sizeGiB GiB -> $sizeAfter GiB"
if ($Apply) {
    # DELETE 只是把页标成空闲，文件不会自己缩小；必须 VACUUM 才真正回收。
    Write-Log "提示: --apply 已删行，需再执行 VACUUM 才能缩小文件："
    Write-Log "  & '$VENV_PYTHON' -c `"import sqlite3;c=sqlite3.connect(r'$DB_PATH');c.execute('VACUUM');c.close()`""
}
Write-Log "报告: $reportFile"
exit 0
