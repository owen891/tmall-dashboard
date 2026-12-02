# ============================================================
# 采集浏览器跨项目互斥：给 PowerShell 侧用的薄封装
#
# 这台机器只有一个采集浏览器 profile，却由 tmall-dashboard、巡店、上架等
# 多个项目共用。collectors/browser_lease.py 提供机器级租约，本文件把它包成
# PowerShell 函数。状态查询的 JSON 契约是 {"busy": bool, ...}，没有 ok 字段；
# acquire/release/renew 才以 ok 表示操作结果。
# ============================================================

function Get-BrowserLeaseScript {
    param([string]$ProjectRoot)
    return (Join-Path $ProjectRoot 'collectors/browser_lease.py')
}

function Invoke-BrowserLeaseCli {
    param(
        [string]$Python,
        [string]$ProjectRoot,
        [string[]]$Arguments
    )
    $script = Get-BrowserLeaseScript -ProjectRoot $ProjectRoot
    $raw = & $Python $script @Arguments --json 2>&1
    $cliExit = $LASTEXITCODE
    $text = ($raw -join "`n").Trim()
    if (-not $text) {
        return [pscustomobject]@{ Ok = $false; Busy = $null; Code = 'LEASE_CLI_EMPTY'; ExitCode = $cliExit; Raw = '' }
    }
    try {
        $obj = $text | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return [pscustomobject]@{ Ok = $false; Busy = $null; Code = 'LEASE_CLI_UNPARSABLE'; ExitCode = $cliExit; Raw = $text }
    }

    $action = if ($Arguments.Count -gt 0) { [string]$Arguments[0] } else { '' }
    $hasBusy = $obj.PSObject.Properties.Name -contains 'busy'
    $busy = if ($hasBusy) { [bool]$obj.busy } else { $null }
    $ok = $false
    $code = ''
    if ($action -eq 'status') {
        if (-not $hasBusy) {
            $code = 'LEASE_STATUS_INVALID'
        } elseif ($busy) {
            $ok = $false
            $code = 'LEASE_BUSY'
        } else {
            $ok = $true
            $code = 'LEASE_FREE'
        }
    } else {
        $ok = [bool]$obj.ok
        $code = [string]$obj.code
        if (-not $code -and $cliExit -eq 0 -and $ok) { $code = 'OK' }
    }

    $holder = $null
    if ($obj.PSObject.Properties.Name -contains 'holder' -and $obj.holder) { $holder = $obj.holder }
    return [pscustomobject]@{
        Ok       = $ok
        Busy     = $busy
        Code     = $code
        Token    = [string]$obj.token
        Owner    = [string]$obj.owner
        Holder   = $holder
        ExitCode = $cliExit
        Raw      = $text
    }
}

function Enter-BrowserLease {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$ProjectRoot,
        [Parameter(Mandatory = $true)][string]$Owner,
        [string]$Purpose = 'collect',
        [int]$TtlSeconds = 1800,
        [int]$WaitSeconds = 0,
        [int]$HolderPid = 0,
        [scriptblock]$Log = $null
    )
    $effectivePid = if ($HolderPid -gt 0) { $HolderPid } else { $PID }
    $arguments = @('acquire', '--owner', $Owner, '--purpose', $Purpose,
                   '--ttl', [string]$TtlSeconds, '--wait', [string]$WaitSeconds,
                   '--pid', [string]$effectivePid)
    $result = Invoke-BrowserLeaseCli -Python $Python -ProjectRoot $ProjectRoot -Arguments $arguments
    if ($Log) {
        if ($result.Ok) {
            & $Log ("浏览器租约: 已获得（$Owner，${TtlSeconds}s）")
        } else {
            $busy = if ($result.Holder) { "$($result.Holder.owner)/$($result.Holder.purpose) pid=$($result.Holder.pid) 剩余$($result.Holder.seconds_left)s" } else { $result.Code }
            & $Log ("浏览器租约: 被占用或不可用（$busy），本次不得继续驱动共享浏览器") 'WARN'
        }
    }
    return $result
}

function Exit-BrowserLease {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$ProjectRoot,
        [string]$Token,
        [scriptblock]$Log = $null
    )
    if (-not $Token) { return }
    $arguments = @('release', '--token', $Token)
    $result = Invoke-BrowserLeaseCli -Python $Python -ProjectRoot $ProjectRoot -Arguments $arguments
    if ($Log -and -not $result.Ok) {
        & $Log ("浏览器租约释放失败: $($result.Code)") 'WARN'
    }
    return $result
}

function Get-BrowserLeaseStatus {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$ProjectRoot
    )
    return Invoke-BrowserLeaseCli -Python $Python -ProjectRoot $ProjectRoot -Arguments @('status')
}