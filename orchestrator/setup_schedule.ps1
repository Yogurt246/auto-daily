# =====================================================================
#  setup_schedule.ps1 —— 注册「定时唤醒电脑并跑日常」的计划任务
#
#  用法（在 PowerShell 里，建议以管理员运行）：
#     powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -At 07:30
#     powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -At 07:30 -Remove
#     powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -Show
#
#  必须在 BIOS/UEFI 和 Windows 里都允许「定时唤醒」：
#     powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
#     powercfg /SETDCVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
#     powercfg /SETACTIVE SCHEME_CURRENT
#  并确认有启用的唤醒定时器：powercfg /waketimers
# =====================================================================
[CmdletBinding()]
param(
    [string]$At = "07:30",
    [string]$TaskName = "AutoDailyWolWake",
    [string]$ScriptDir = "",
    [string]$ConfigPath = "",
    [switch]$Remove,
    [switch]$Show
)

$ErrorActionPreference = "Stop"

# 自己找自己在哪：$PSScriptRoot 在 param 默认值里不一定是填好的（用 -File 跑的时候可能是空的），
# 所以这里在函数体里按 三个来源 依次兜底，避免把工作目录当成脚本目录（曾因此报
# 「找不到主程序: C:\Windows\System32\auto_daily.py」）。
if (-not $ScriptDir) {
    if ($PSScriptRoot) { $ScriptDir = $PSScriptRoot }
    elseif ($MyInvocation.MyCommand.Path) { $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
    else { $ScriptDir = (Get-Location).Path }
}
$bat = Join-Path $ScriptDir "run_auto_daily.bat"
$main = Join-Path $ScriptDir "auto_daily.py"
if (-not $ConfigPath) { $ConfigPath = Join-Path $ScriptDir "config.json" }

# 计划任务直接调 Python，不经过 .bat/.vbs/.pyw —— 这台机器上这些后缀都没有文件关联，
# 多一层外壳只会多一个失败点。pythonw.exe 不开黑框，日志照样进 auto_daily.log。
function Resolve-Python {
    param([string]$Dir)
    $txt = Join-Path $Dir "python_path.txt"
    $cands = @()
    if (Test-Path -LiteralPath $txt) {
        $p = (Get-Content -LiteralPath $txt -Raw -ErrorAction SilentlyContinue)
        if ($p) { $cands += $p.Trim().Trim('"') }
    }
    $cands += "F:\Tools\ok-nte\data\apps\ok-nte\python\pythonw.exe"
    $cands += "F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe"
    foreach ($c in $cands) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    foreach ($n in @("pythonw.exe", "python.exe")) {
        $g = Get-Command $n -ErrorAction SilentlyContinue
        if ($g) { return $g.Source }
    }
    throw "找不到 Python。把 python.exe 的完整路径写进 $txt 后重试。"
}

if ($Show) {
    Write-Host "== 现有唤醒定时器 ==" -ForegroundColor Cyan
    powercfg /waketimers
    Write-Host "`n== 计划任务状态 ==" -ForegroundColor Cyan
    Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue |
        Format-List TaskName, State
    return
}

if ($Remove) {
    # 注意：这里以前写的是 -ErrorAction SilentlyContinue —— 非管理员时 Unregister 会静默失败，
    # 脚本却照样打印「已删除」并返回 0，于是界面把 config.json 的 schedule.enabled 改成了 false，
    # 任务却还挂在系统里每天 07:30 照跑（2026-11-xx 用户反馈「没法正常取消计划」就是这个）。
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $t) {
        Write-Host "计划任务 $TaskName 本来就不存在，无需删除" -ForegroundColor Yellow
        return
    }
    try {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
    } catch {
        Write-Host "删除计划任务失败: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "（多半是权限不足：请用管理员身份重新运行/重试）" -ForegroundColor Red
        exit 1
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Write-Host "删除计划任务失败: 任务 $TaskName 仍然存在" -ForegroundColor Red
        exit 1
    }
    Write-Host "已删除计划任务: $TaskName" -ForegroundColor Yellow
    return
}

if (-not (Test-Path -LiteralPath $main)) {
    throw "找不到主程序: $main（请把本 ps1 和 auto_daily.py 放在同一目录）"
}
if (-not (Test-Path -LiteralPath $ConfigPath)) {
    Write-Warning "配置文件不存在: $ConfigPath（编排器会用内存默认配置）"
}

$py = Resolve-Python -Dir $ScriptDir

try { $time = [datetime]::ParseExact($At, "HH:mm", $null) }
catch { throw "时间格式应为 HH:mm，例如 07:30。当前值: $At" }

$action = New-ScheduledTaskAction -Execute $py `
    -Argument "`"$main`" --config `"$ConfigPath`" --auto --from-task" `
    -WorkingDirectory $ScriptDir
# --from-task：声明「这一轮是计划任务到点拉起的」，跑完才执行『跑完之后』里的关机/休眠。
# （不带它的话 auto_daily.py 也会自己看父进程判断，带上更明确。）
# 人手动点的那两个按需任务 AUTO 会用 --manual，跑完一定不碰电源。

$trigger = New-ScheduledTaskTrigger -Daily -At $time
# 注意：WakeToRun 不在 trigger 上（写 $trigger.WakeToRun = $true 会报
# "The property 'WakeToRun' cannot be found on this object"），它在 settings 上——
# 靠下面 New-ScheduledTaskSettingsSet -WakeToRun 实现「到点把电脑从睡眠/休眠唤醒」。

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -WakeToRun `
    -ExecutionTimeLimit ([TimeSpan]::FromHours(8)) `
    -MultipleInstances IgnoreNew `
    -RestartCount 2 -RestartInterval ([TimeSpan]::FromMinutes(5))
# AllowHardTerminate 不是 New-ScheduledTaskSettingsSet 的参数（传了会报
# "A parameter cannot be found that matches parameter name 'AllowHardTerminate'"），
# 只能在拿到 settings 对象之后直接设属性。
$settings.AllowHardTerminate = $true

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Highest

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "定点唤醒电脑并依次执行绝区零/终末地/异环的日常脚本（auto_daily，全自动）" `
    -Force | Out-Null

Write-Host "已注册计划任务: $TaskName" -ForegroundColor Green
Write-Host "  触发时间: 每天 $At （WakeToRun = 是）"
Write-Host "  执行: $py `"$main`" --config `"$ConfigPath`" --auto"
Write-Host "  运行身份: $env:USERDOMAIN\$env:USERNAME （最高权限）"
Write-Host ""
Write-Host "注意：任务在『用户已登录』的会话里以最高权限运行（必须这样，否则碰不到游戏窗口）。" -ForegroundColor Yellow
Write-Host "      想避免和手动那次撞车：程序自带单实例锁，第二个实例会自己退出（日志里会写原因）。" -ForegroundColor Yellow
Write-Host "      跑没跑、跑成什么样：看 $ScriptDir\auto_daily.log" -ForegroundColor Yellow
Write-Host "现在设置：允许唤醒定时器（交流电 + 电池）" -ForegroundColor Cyan
powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /SETDCVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /SETACTIVE SCHEME_CURRENT
Write-Host "`n当前唤醒定时器：" -ForegroundColor Cyan
powercfg /waketimers
Write-Host "`n提示：还需确认『睡眠』已启用（powercfg /a），且 BIOS 里允许 RTC 唤醒。" -ForegroundColor Yellow
