# =====================================================================
#  find_python.ps1 —— 找一个带 tkinter 的 Python，把路径写进 python_path.txt
#  用法：powershell -ExecutionPolicy Bypass -File .\find_python.ps1
#  run_auto_daily.bat 会优先读 python_path.txt 里记下的解释器。
# =====================================================================
[CmdletBinding()]
param(
    [string]$OutputFile = (Join-Path $PSScriptRoot "python_path.txt")
)

$candidates = New-Object System.Collections.Generic.List[string]
$candidates.Add("F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe")

foreach ($cmd in @("python", "python3", "py")) {
    $found = Get-Command $cmd -ErrorAction SilentlyContinue
    if ($found -and $found.Source) { $candidates.Add($found.Source) }
}

# py -0p 列出的解释器
$pyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($pyLauncher) {
    try {
        foreach ($line in (& py -0p 2>$null)) {
            if ($line -match '([A-Za-z]:\\[^ ]*python\.exe)') { $candidates.Add($Matches[1]) }
        }
    } catch { }
}

$ok = $null
foreach ($c in ($candidates | Select-Object -Unique)) {
    if (-not (Test-Path -LiteralPath $c)) { continue }
    $probe = & $c -c "import tkinter,sys;print(sys.version.split()[0])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $probe) {
        Write-Host ("[可用] {0}  (Python {1})" -f $c, $probe) -ForegroundColor Green
        if (-not $ok) { $ok = $c }
    } else {
        Write-Host ("[跳过] {0}  没有 tkinter 或无法运行" -f $c) -ForegroundColor DarkGray
    }
}

if (-not $ok) {
    Write-Host "没找到带 tkinter 的 Python。请安装 Python 3.10+（勾选 tcl/tk），或手动把路径写进 $OutputFile" -ForegroundColor Red
    exit 1
}

Set-Content -LiteralPath $OutputFile -Value $ok -Encoding ASCII
Write-Host "`n已写入: $OutputFile" -ForegroundColor Cyan
Write-Host "内容  : $ok"
