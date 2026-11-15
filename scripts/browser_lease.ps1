# ============================================================
# 采集浏览器跨项目互斥：给 PowerShell 侧用的薄封装
#
# 背景（2026-10-28）：
#   这台机器只有一个采集浏览器 profile（E:/CloakBrowser-Free-146/UserData，
#   CDP 9223），却被好几个项目同时使用——tmall-dashboard 的采集链、
#   主图视频上传的挂载脚本、tmallshangjia 的上架流程、BI采集的刷新工具。
#   两个项目同时驱动同一个浏览器会互相抢标签页、互相顶掉登录态。
#   仓库内的 logs/collect.lock 只在本仓库可见，跨项目等于没有。
#
#   collectors/browser_lease.py 提供机器级文件租约（PID 死了自动回收），
#   本文件只是把它包成 PowerShell 好用的两个函数，并且统一打日志。
#
# 用法（dot-source 之后）：
#   . (Join-Path $PSScriptRoot 'browser_lease.ps1')
#   $lease = Enter-BrowserLease -Python $python -Owner 'tmall-dashboard:daily' `
#                                -Purpose 'collect' -TtlSeconds 7200 -WaitSeconds 300
#   if (-not $lease.Ok) { ...跳过本次... }
#   try { ...驱动浏览器... } finally { Exit-BrowserLease -Python $python -Token $lease.Token }
#
# 它只管「浏览器占用」，不管数据；拿不到租约不是错误，是正常排队结果。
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
    $text = ($raw -join "`n").Trim()
    if (-not $text) {
        return [pscustomobject]@{ Ok = $false; Code = 'LEASE_CLI_EMPTY'; Raw = '' }
    }
    try {
        $obj = $text | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return [pscustomobject]@{ Ok = $false; Code = 'LEASE_CLI_UNPARSABLE'; Raw = $text }
    }
    $holder = $null
    if ($obj.PSObject.Properties.Name -contains 'holder' -and $obj.holder) { $holder = $obj.holder }
    return [pscustomobject]@{
        Ok      = [bool]$obj.ok
        Code    = [string]$obj.code
        Token   = [string]$obj.token
        Owner   = [string]$obj.owner
        Holder  = $holder
        Raw     = $text
    }
}

function Enter-BrowserLease {
    <#
      .SYNOPSIS
      抢占采集浏览器租约。拿不到返回 Ok=$false（不是异常），调用方自行决定跳过还是继续。
      .DESCRIPTION
      -HolderPid 默认取当前 PowerShell 进程：CLI 是短命的 python 子进程，
      记它自己的 pid 会让租约「一拿到就已死」，别人立刻就能抢走。
    #>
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
            & $Log ("浏览器租约: 被占用（$busy），本次让行") 'WARN'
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
