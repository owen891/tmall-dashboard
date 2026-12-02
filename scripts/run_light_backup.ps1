# 每日轻量备份：只备不可重建的小表（products / app_settings / 映射 / 目标等）
# 用法: .\run_light_backup.ps1
#       .\run_light_backup.ps1 -KeepDays 7
#
# 为什么不再每日全库备份（2026-10-29 决策）：
#   主库 22.35 GiB，其中 fact_field_lineage 3414 万行占 75%。全库日备 = 每代 22 GiB，
#   而 SAFE-01 的保留下限是 3 代 → 常态占用 66 GiB（实测 F 盘 71G + E 盘 44G = 115G）。
#   用 115G 去保护一个 99% 可重采的库并不划算：真正不可重建的只有 products（1 万行）、
#   app_settings（18 行）这类小表，压完约 90 MB。
#   2026-11-16：保留天数由 14 收紧到 7（7 x ~95MB ≈ 0.65GB 常态占用）。
#   需要整库回滚点时的正确做法是「写前快照」（聚合/回填脚本已自带），而不是每日全量。
#
# 解释器走 resolve_runtime.ps1（TMALL_COLLECT_PYTHON → data/runtime.json → .venv），
# 与采集/聚合链保持同一套解析，避免 .venv 被清理后备份静默失效。

param(
    [int]$KeepDays = 7,
    [string]$OutputDir = ''
)

$ErrorActionPreference = "Continue"

$PROJECT_DIR = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
try {
    $PYTHON = Resolve-CollectorPython -ProjectRoot $PROJECT_DIR
} catch {
    Write-Host "[ERROR] 运行时解析失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 20
}

$SCRIPT = Join-Path $PROJECT_DIR 'scripts\light_backup.py'
$DB_PATH = if ($env:TMALL_DB_PATH) { $env:TMALL_DB_PATH } else { Join-Path $PROJECT_DIR 'data\dashboard.db' }
if (-not $OutputDir) {
    $OutputDir = if ($env:TMALL_LIGHT_BACKUP_DIR) { $env:TMALL_LIGHT_BACKUP_DIR } else { Join-Path $PROJECT_DIR 'data\backups\light' }
}
$LOG_DIR = Join-Path $PROJECT_DIR 'logs'
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logFile = Join-Path $LOG_DIR "light-backup-$stamp.log"

function Write-Log {
    param([string]$Message)
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message"
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

Write-Log "=== 轻量备份开始 ==="
Write-Log "数据库: $DB_PATH"
Write-Log "输出目录: $OutputDir"
Write-Log "保留天数: $KeepDays"

if (-not (Test-Path -LiteralPath $DB_PATH)) {
    Write-Log "✗ 数据库不存在: $DB_PATH"
    exit 1
}

$sizeGiB = [math]::Round((Get-Item $DB_PATH).Length / 1GB, 2)
Write-Log "主库大小: $sizeGiB GiB（本次不复制大表）"

$output = & $PYTHON $SCRIPT --source $DB_PATH --output-dir $OutputDir --keep-days $KeepDays 2>&1
$exitCode = $LASTEXITCODE
$output | ForEach-Object { Write-Log "  $_" }

if ($exitCode -ne 0) {
    Write-Log "✗ 轻量备份失败，退出码: $exitCode"
    exit $exitCode
}

$latest = Get-ChildItem -LiteralPath $OutputDir -Filter 'light-*.zip' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) {
    $mb = [math]::Round($latest.Length / 1MB, 1)
    Write-Log "✓ 备份完成: $($latest.Name) ($mb MB)"
} else {
    Write-Log "✗ 未找到生成的备份包"
    exit 2
}

$all = Get-ChildItem -LiteralPath $OutputDir -Filter 'light-*.zip' -ErrorAction SilentlyContinue
$totalMb = [math]::Round((($all | Measure-Object -Property Length -Sum).Sum) / 1MB, 1)
Write-Log "--- 备份统计 ---"
Write-Log "  包数: $($all.Count)  总大小: $totalMb MB"

# 清理 14 天前的备份日志
Get-ChildItem -Path $LOG_DIR -Filter 'light-backup-*.log' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } |
    Remove-Item -Force -ErrorAction SilentlyContinue

Write-Log "=== 轻量备份结束 ==="
exit 0
