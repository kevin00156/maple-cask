<#
MapleCask 的 Windows 原生安裝:裝好之後只要打 maple。
  powershell -ExecutionPolicy Bypass -File tools\windows\install.ps1

做的事(每一步都可以重跑,已經好的會跳過):
  1. Python 3.10 以上(沒有就問要不要用 winget 裝)
  2. Python 套件 requests、cryptography(maple-login 要的,跟 Linux 一樣)
  3. mapletype.exe(把 sid + OTP 打進登入表單):Release 有編好的就下載並對 SHA256SUMS;沒有就用 gcc 當場編
  4. cmsdl(下載 / 更新遊戲):釘在 build\CMSDL_VERSION 那版,驗 build\CMSDL_SHA256_WINDOWS
  5. 在 %LOCALAPPDATA%\maplestory-tw\bin 放 maple.cmd 並加進使用者 PATH(-NoPath 跳過)
不需要系統管理員權限。
#>
param([switch]$NoPath)
$ErrorActionPreference = 'Stop'
$Here  = $PSScriptRoot
$Tools = Split-Path $Here
$Repo  = Split-Path $Tools
$Data  = Join-Path $env:LOCALAPPDATA 'maplestory-tw'
$Release = 'https://github.com/kevin00156/maple-cask/releases/latest/download'

function Step($msg) { Write-Host "== $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "⚠ $msg" -ForegroundColor Yellow }
function Die($msg)  { [Console]::Error.WriteLine($msg); exit 1 }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

if ([Environment]::OSVersion.Version.Major -lt 10) { Die '需要 Windows 10 或 11。' }

# 1. Python
function Find-Python {
    foreach ($c in @(@('py', '-3'), @('python'))) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $pre = @($c | Select-Object -Skip 1)
        $ok = & $c[0] @pre -c 'import sys; print(int(sys.version_info >= (3, 10)))' 2>$null
        if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq '1') { return ,$c }
    }
    return $null
}
Step 'Python'
$py = Find-Python
if (-not $py) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Die '沒有 Python 3.10 以上,也沒有 winget。到 https://www.python.org/downloads/windows/ 裝好再重跑。' }
    $ans = Read-Host '沒有 Python 3.10 以上。用 winget 裝 Python 3.12(只裝給你這個使用者)?[Y/n]'
    if ($ans -match '^[nN]') { Die '沒有 Python 就跑不了 maple-login。裝好再重跑這支。' }
    winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $py = Find-Python
    if (-not $py) { Die 'Python 裝好了但這個視窗還找不到;關掉重開 PowerShell 再跑一次。' }
}
$pyExe = $py[0]; $pyPre = @($py | Select-Object -Skip 1)
Write-Host "  $(& $pyExe @pyPre --version)"

# 2. 套件
Step 'Python 套件(requests、cryptography)'
& $pyExe @pyPre -c 'import requests, cryptography' 2>$null
if ($LASTEXITCODE) {
    & $pyExe @pyPre -m pip install --user --upgrade requests cryptography
    if ($LASTEXITCODE) { Die 'pip 安裝失敗。' }
}

# 3. mapletype.exe
Step 'mapletype.exe'
$mt = Join-Path $Tools 'mapletype.exe'
$src = Join-Path $Tools 'mapletype.c'
$fresh = (Test-Path $mt) -and ((Get-Item $mt).LastWriteTimeUtc -ge (Get-Item $src).LastWriteTimeUtc)
if (-not $fresh) {
    $done = $false
    # 先用 Release 附的編好版本(驗 sha256)
    try {
        $tmp = "$mt.part"
        Invoke-WebRequest -UseBasicParsing -Uri "$Release/mapletype.exe" -OutFile $tmp
        # 校驗碼跟 runner 同一份 SHA256SUMS
        $sums = (Invoke-WebRequest -UseBasicParsing -Uri "$Release/SHA256SUMS").Content
        if ($sums -is [byte[]]) { $sums = [Text.Encoding]::ASCII.GetString($sums) }
        $line = ($sums -split "`n" | Where-Object { $_ -match '^[0-9a-fA-F]{64}\s+\*?mapletype\.exe\s*$' } | Select-Object -First 1)
        if (-not $line) { throw '這版 Release 沒有 mapletype.exe' }
        $want = ($line -split '\s+')[0].ToLower()
        if ((Get-FileHash $tmp -Algorithm SHA256).Hash.ToLower() -ne $want) { throw '校驗不符' }
        Move-Item -Force $tmp $mt
        $done = $true
    } catch {
        Remove-Item -Force "$mt.part" -ErrorAction SilentlyContinue
    }
    # Release 還沒附(或連不上)就自己編:建置指令跟 mapletype.c 檔頭那行一樣
    $gcc = @('x86_64-w64-mingw32-gcc', 'gcc') | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
    if (-not $done -and $gcc) {
        & $gcc -O2 -municode '-fexec-charset=UTF-8' -o $mt $src
        $done = ($LASTEXITCODE -eq 0)
    }
    if ($done) { Write-Host "  $mt" }
    elseif (Test-Path $mt) { Warn '沒能更新 mapletype.exe,照用舊的' }
    else { Warn ('沒有 mapletype.exe:最新 Release 還沒附 Windows 版、也沒有 gcc。' +
                 '沒有它 maple 仍能鑄 OTP(放剪貼簿),只是不會自動打進表單。' +
                 '要自動輸入:winget install BrechtSanders.WinLibs.POSIX.UCRT 後重跑這支。') }
}

# 4. cmsdl
Step 'cmsdl'
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Here 'maple.ps1') fetch
if ($LASTEXITCODE) { Die 'cmsdl 沒裝好。' }

# 5. maple 指令
if (-not $NoPath) {
    Step 'maple 指令'
    $bin = Join-Path $Data 'bin'
    New-Item -ItemType Directory -Force $bin | Out-Null
    $shim = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"$Here\maple.ps1`" %*`r`n"
    [IO.File]::WriteAllText((Join-Path $bin 'maple.cmd'), $shim, [Text.Encoding]::ASCII)
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not (($userPath -split ';') | Where-Object { $_.TrimEnd('\') -eq $bin })) {
        [Environment]::SetEnvironmentVariable('Path', (($userPath, $bin) | Where-Object { $_ }) -join ';', 'User')
        Write-Host "  已把 $bin 加進 PATH:新開的終端機才看得到 maple"
    }
}

Write-Host ''
Write-Host '裝好了。接下來(開新的終端機):' -ForegroundColor Green
Write-Host '  maple passkey-setup   註冊專用 passkey(一次就好;之後打 maple 自動登入,不掃 QR、不按 Windows Hello)'
Write-Host '  maple                 開遊戲 → 等登入表單 → 自動打進 sid 與 OTP'
Write-Host '  maple login --no-submit   第一次建議:填好但不按登入,確認兩欄都對再自己按'
