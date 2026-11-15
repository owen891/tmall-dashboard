param([switch]$Headless)
$ErrorActionPreference = 'Stop'
$projectRoot = if ($env:TMALL_PROJECT_ROOT) { $env:TMALL_PROJECT_ROOT } else { Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot 'resolve_runtime.ps1')
$python = Resolve-CollectorPython -ProjectRoot $projectRoot
$browser = Resolve-CollectorBrowser -ProjectRoot $projectRoot -PythonPath $python
try {
    $identity = Resolve-CollectorBrowser -ProjectRoot $projectRoot -PythonPath $python -Action identity
    Write-Host "BROWSER_REUSED: verified listener owner pid=$($identity.pid); profile/mode unchanged."
    exit 0
} catch {
    if ($browser.reuse_only -or $_.Exception.Message -notlike '*BROWSER_NOT_RUNNING*') {
        Write-Output 'BROWSER_NOT_READY: open the explicitly selected browser manually; no fallback.'
        exit 21
    }
}
# 自动化窗口落在副显示器，主屏留给操作者（探测失败则回落默认尺寸）。
$windowArgs = @('--window-size=1440,1000')
try {
    $layoutJson = & $python (Join-Path $projectRoot 'collectors/display_layout.py') --json 2>$null
    $layout = ($layoutJson -join "`n") | ConvertFrom-Json -ErrorAction Stop
    if ($layout.window_args -and $layout.window_args.Count -gt 0) { $windowArgs = @($layout.window_args) }
} catch {
    Write-Host "自动化窗口落位探测失败，使用默认尺寸: $($_.Exception.Message)"
}
$chromeArgs = @(
    "--remote-debugging-address=$($browser.host)",
    "--remote-debugging-port=$($browser.port)",
    "--remote-allow-origins=http://$($browser.host):$($browser.port)",
    "--user-data-dir=`"$($browser.user_data_dir)`"",
    '--no-first-run', '--no-default-browser-check'
) + $windowArgs
if ($Headless) { $chromeArgs += '--headless=new' }
Start-Process -FilePath $browser.executable -ArgumentList $chromeArgs -WindowStyle Hidden
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $null = Resolve-CollectorBrowser -ProjectRoot $projectRoot -PythonPath $python -Action identity
        Write-Host 'BROWSER_READY: selected executable/profile owns the listener.'
        exit 0
    } catch {}
}
throw 'BROWSER_NOT_READY: selected browser did not expose its verified listener.'
