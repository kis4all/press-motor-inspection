# Starts the press server, waits for its Modbus port, then starts the motor viewer behind it.
# Programs that are already running are not started twice; only the windows are rearranged.
param(
    [string]$PressBat   = (Join-Path $PSScriptRoot 'press_server\press.bat'),
    [string]$ViewerBat  = (Join-Path $PSScriptRoot 'motor_scope\run_viewer.bat'),
    [string]$ViewerArgs = '',
    [int]$Port          = 5020,
    [int]$TimeoutSec    = 60
)
$ViewerTitle = 'Motor current viewer*'

Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class Win {
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
}
'@

function Show-Failure($text) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($text, '통합 실행', 'OK', 'Warning')
}
function Get-ServerPid {
    Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty OwningProcess
}
function Get-PressWindow {
    $id = Get-ServerPid
    if ($id) { (Get-Process -Id $id -ErrorAction SilentlyContinue).MainWindowHandle }
}
function Get-ViewerWindow {
    Get-Process | Where-Object { $_.MainWindowTitle -like $ViewerTitle } |
        Select-Object -First 1 -ExpandProperty MainWindowHandle
}
function Wait-Until([scriptblock]$test) {
    $end = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $end) {
        $r = & $test
        if ($r -and [int64]$r -ne 0) { return $r }
        Start-Sleep -Milliseconds 300
    }
}

# a second double-click while still starting must not launch everything twice
$mutex = New-Object Threading.Mutex($false, 'Local\works_start_all')
try { if (-not $mutex.WaitOne(0)) { exit 0 } } catch [Threading.AbandonedMutexException] { }

# 1) press server first
if (-not (Get-ServerPid)) {
    if (-not (Test-Path $PressBat)) { Show-Failure "파일이 없습니다: $PressBat"; exit 1 }
    Start-Process -FilePath $PressBat -WindowStyle Hidden
    if (-not (Wait-Until { Get-ServerPid })) {
        Show-Failure "모드버스 서버(포트 $Port)가 $TimeoutSec 초 안에 열리지 않아 run_viewer를 실행하지 않았습니다.`npress.bat를 확인하세요."
        exit 1
    }
}

# 2) viewer, only after the Modbus port is open
if (-not (Get-ViewerWindow)) {
    if (-not (Test-Path $ViewerBat)) { Show-Failure "파일이 없습니다: $ViewerBat"; exit 1 }
    $p = @{ FilePath = $ViewerBat; WindowStyle = 'Minimized' }
    if ($ViewerArgs) { $p.ArgumentList = $ViewerArgs }
    Start-Process @p
}
$viewer = Wait-Until { Get-ViewerWindow }
$press  = Wait-Until { Get-PressWindow }
if (-not $viewer) { Show-Failure 'run_viewer 창이 열리지 않았습니다.' }

# 3) z-order; repeated because a new window can still activate itself just after appearing
$TOP = [IntPtr]0; $BOTTOM = [IntPtr]1; $TOPMOST = [IntPtr](-1); $NOTOPMOST = [IntPtr](-2)
$keep = 0x0001 -bor 0x0002 -bor 0x0010      # NOSIZE | NOMOVE | NOACTIVATE
foreach ($i in 1..4) {
    if ($viewer) { [void][Win]::SetWindowPos($viewer, $BOTTOM, 0, 0, 0, 0, $keep) }
    if ($press) {
        if ([Win]::IsIconic($press)) { [void][Win]::ShowWindow($press, 9) }
        # topmost on/off raises the window even when Windows refuses SetForegroundWindow
        [void][Win]::SetWindowPos($press, $TOPMOST, 0, 0, 0, 0, $keep)
        [void][Win]::SetWindowPos($press, $NOTOPMOST, 0, 0, 0, 0, $keep)
        [void][Win]::SetForegroundWindow($press)
    }
    Start-Sleep -Milliseconds 500
}
