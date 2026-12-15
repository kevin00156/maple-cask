<#
maple(Windows 原生)— 一個指令從開遊戲到登入。對應 tools/maple(Linux),用法一樣,只是遊戲直接跑在 Windows 上。
  maple                開遊戲 → 等登入表單出現、鑄 OTP 打進去(遊戲有新版先用 cmsdl 更新)
  maple game           只開遊戲
  maple login          只鑄 OTP 打進去(遊戲要已開、停在登入表單)
  maple stop           關遊戲
  maple status         遊戲在不在、設定在哪
  maple qr             強制重掃 QR(= maple-login login --qr)
  maple session        session 還活著嗎(= maple-login status)
  maple passkey-setup  註冊專用 passkey:之後打 maple 就自動登入,不用掃 QR、不用按 Windows Hello
  maple install        下載整份遊戲(約 70GB)到 GAME_DIR(用 cmsdl;中斷了重跑會接著下)
  maple update         更新腳本(git pull)並重裝工具(cmsdl、mapletype.exe、Python 套件)
  maple uninstall      刪掉保活排程、session、passkey、設定、cmsdl(會先列出來問;遊戲不動)
  其他一律原樣轉給 maple-login:maple otp / forget / --name … 都照舊能用

跟 Linux 版的差別:沒有 wine / gamescope / prefix / 字型 / 輸入法要設;多開(-2 ~ -9)還沒支援。
設定檔:%APPDATA%\maplestory-tw\env.ps1(第一次跑 maple 會問遊戲目錄並產生)。
#>
$ErrorActionPreference = 'Stop'
$Here  = $PSScriptRoot
$Tools = Split-Path $Here
$Repo  = Split-Path $Tools
$Cfg   = Join-Path $env:APPDATA 'maplestory-tw'
$Data  = Join-Path $env:LOCALAPPDATA 'maplestory-tw'
$EnvFile = if ($env:MAPLE_ENV) { $env:MAPLE_ENV } else { Join-Path $Cfg 'env.ps1' }
$LoginScript = Join-Path $Tools 'maple-login'
$ExePatchUrl = 'http://tw.cdnpatch.maplestory.beanfun.com/maplestory/patch/patchdir'
$Interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected

function Say($msg)  { Write-Host $msg }
function Warn($msg) { Write-Host "⚠ $msg" -ForegroundColor Yellow }
function Die($msg, $code = 1) { [Console]::Error.WriteLine($msg); exit $code }

# ---------------------------------------------------------------- Python
# maple-login 與 Linux 是同一支 Python。py 啟動器優先(python.org 的安裝程式會裝),沒有才找 python
function Get-Python {
    $cands = @()
    if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3') }
    if (Get-Command python -ErrorAction SilentlyContinue) { $cands += ,@('python') }
    foreach ($c in $cands) {
        $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
        $ok = & $exe @pre -c 'import sys; print(int(sys.version_info >= (3, 10)))' 2>$null
        if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq '1') { return ,$c }
    }
    Die "找不到 Python 3.10 以上。先跑:powershell -ExecutionPolicy Bypass -File `"$Here\install.ps1`""
}

# Windows 命令列的引號規則(CommandLineToArgvW / MSVC CRT):含空白或 " 才包,反斜線只在 " 前面加倍
function ConvertTo-ArgLine([string[]]$list) {
    ($list | ForEach-Object {
        if ($_ -eq '') { '""' }
        elseif ($_ -notmatch '[\s"]') { $_ }
        else { '"' + (($_ -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"' }
    }) -join ' '
}

# 直接繼承這個主控台(不經 PowerShell 管線):QR 要知道終端機多大、帳號選單要能讀鍵盤
function Invoke-Login {
    $py = Get-Python
    $exe = $py[0]; $pre = @($py | Select-Object -Skip 1)
    $line = ConvertTo-ArgLine (@($pre) + @($LoginScript) + @($args | ForEach-Object { [string]$_ }))
    $p = Start-Process -FilePath $exe -ArgumentList $line -NoNewWindow -Wait -PassThru
    return $p.ExitCode
}

# ---------------------------------------------------------------- 設定檔
# 1. 第一次用:沒有設定檔就問遊戲目錄。寫進 .tmp 再改名,中斷不會留半份
function Initialize-Env {
    if ($env:GAME_DIR -or (Test-Path $EnvFile)) { return }
    if (-not $Interactive) { Die "沒有設定檔 $EnvFile。在終端機跑 maple 會問遊戲目錄並產生" }
    $default = Join-Path $env:USERPROFILE 'Games\MapleStory'
    $dir = Read-Host "已經有遊戲目錄嗎?輸入路徑,或直接 Enter 下載到 $default"
    if ([string]::IsNullOrWhiteSpace($dir)) { $dir = $default }
    $dir = [IO.Path]::GetFullPath($dir.Trim('"'))
    if (-not (Test-Path (Join-Path $dir 'MapleStory.exe'))) { Say "注意:$dir 裡沒有 MapleStory.exe;等一下會問要不要下載到那裡" }
    New-Item -ItemType Directory -Force $Cfg | Out-Null
    $q = $dir.Replace("'", "''")
    $lines = @(
        "# maple(Windows)的設定:第一次跑 maple 時產生。只認 `$env:名稱 = '值' 這種行。",
        "`$env:GAME_DIR = '$q'"
    )
    [IO.File]::WriteAllLines("$EnvFile.tmp", $lines, (New-Object Text.UTF8Encoding $true))
    Move-Item -Force "$EnvFile.tmp" $EnvFile
    Say "設定檔 → $EnvFile"
}

function Import-Env {
    if (-not $env:GAME_DIR -and (Test-Path $EnvFile)) { . $EnvFile }
    if (-not $env:GAME_DIR) { Die "設定檔 $EnvFile 裡沒有 GAME_DIR" }
}

# ---------------------------------------------------------------- 遊戲行程
function Get-GameProcesses {
    if (-not $env:GAME_DIR) { return }
    $dir = [IO.Path]::GetFullPath($env:GAME_DIR).TrimEnd('\') + '\'
    Get-Process -ErrorAction SilentlyContinue | Where-Object {
        try { $_.Path -and $_.Path.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
    }
}
function Test-GameRunning { [bool](Get-GameProcesses | Where-Object { $_.ProcessName -eq 'MapleStory' }) }

# ---------------------------------------------------------------- cmsdl
# 版本與 sha256 釘在 build/(Linux 版用 CMSDL_SHA256,Windows 版用 CMSDL_SHA256_WINDOWS)
$CmsdlVersion = (Get-Content (Join-Path $Repo 'build\CMSDL_VERSION') -Raw).Trim()
$Cmsdl = Join-Path $Data "cmsdl\$CmsdlVersion\cmsdl.exe"

function Install-Cmsdl {
    $sha = (Get-Content (Join-Path $Repo 'build\CMSDL_SHA256_WINDOWS') -Raw).Trim().ToLower()
    if ((Test-Path $Cmsdl) -and (Get-FileHash $Cmsdl -Algorithm SHA256).Hash.ToLower() -eq $sha) { return }
    $url = "https://github.com/HikariCalyx/cmsdl/releases/download/$CmsdlVersion/cmsdl_x86-64-windows.exe"
    Say "== 下載 cmsdl $CmsdlVersion"
    New-Item -ItemType Directory -Force (Split-Path $Cmsdl) | Out-Null
    $tmp = "$Cmsdl.part"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $tmp } catch { Remove-Item -Force $tmp -ErrorAction SilentlyContinue; Die "cmsdl 下載失敗:$($_.Exception.Message)" }
    if ((Get-FileHash $tmp -Algorithm SHA256).Hash.ToLower() -ne $sha) { Remove-Item -Force $tmp; Die "cmsdl 校驗不符,丟掉了" }
    Move-Item -Force $tmp $Cmsdl
    # 舊版本的 cmsdl 不留
    Get-ChildItem (Join-Path $Data 'cmsdl') -Directory | Where-Object Name -ne $CmsdlVersion | Remove-Item -Recurse -Force
}

# 上次 cmsdl 整份下載 / 修復沒完成。這時 --patch 會自己改走整份下載(70GB),不能在開遊戲時默默觸發
function Test-Unfinished($dir) { (Test-Path (Join-Path $dir '.incomplete_tms')) -or (Test-Path (Join-Path $dir 'Data\.incomplete')) }

# cmsdl 下載 ExePatch.dat 前先把檔案 set_len 成全長。Linux 用 SEEK_HOLE 認「大小對但內容沒下完」;
# NTFS 沒有洞可查,改看結尾:簽過章的 exe 結尾是憑證,不會是一整片 0
function Test-Holey($path) {
    $fs = [IO.File]::OpenRead($path)
    try {
        $n = [Math]::Min(65536, $fs.Length)
        if ($n -le 0) { return $true }
        $fs.Seek(-$n, 'End') | Out-Null
        $buf = New-Object byte[] $n
        [void]$fs.Read($buf, 0, $n)
        foreach ($b in $buf) { if ($b) { return $false } }
        return $true
    } finally { $fs.Dispose() }
}

# 主目錄落後就回原因,跟上了回空字串。查不到也算跟上(交給遊戲自己的 Patcher.exe)
# 為什麼不是每次都 --patch latest:版本已是最新時它仍會無條件重下 177MB 的 ExePatch.dat
function Get-Behind($dir) {
    $out = & $Cmsdl tms --upgrade-path-check latest $dir 2>$null | Out-String
    $cur = [regex]::Match($out, '(?m)^current version: *(\d+)\s*$').Groups[1].Value
    $tgt = [regex]::Match($out, '(?m)^target version: *(\d+)\s*$').Groups[1].Value
    if (-not $cur -or -not $tgt) { Warn '查不到遊戲最新版本,這次不更新'; return '' }
    if ([int]$cur -lt [int]$tgt) { return "V$cur → V$tgt" }
    $exe = Join-Path $dir 'MapleStory.exe'
    if (Test-Holey $exe) { return "MapleStory.exe 沒下載完整,重抓 V$cur 的熱修補" }
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Method Head -TimeoutSec 10 -Uri ("$ExePatchUrl/{0:D5}/ExePatch.dat" -f [int]$cur)
        $len = [long]$r.Headers['Content-Length']
        if ($len -and $len -ne (Get-Item $exe).Length) { return "V$cur 的 MapleStory.exe 熱修補" }
    } catch { }
    return ''
}

function Update-Game {
    $dir = $env:GAME_DIR
    if (-not (Test-Path (Join-Path $dir 'MapleStory.exe'))) { return }
    if (-not (Test-Path $Cmsdl)) { Warn '沒有 cmsdl,這次不檢查遊戲更新(maple update 會裝)'; return }
    if (Test-Unfinished $dir) { Warn "$dir 上次的下載 / 修復沒完成,不自動更新;跑 maple install 接著下"; return }
    # 兩個 maple 同時開:一個在更新時另一個不要也來(cmsdl 自己的鎖只擋「完全相同的指令」)
    $mutex = New-Object Threading.Mutex($false, 'Local\maple-cask-game-update')
    if (-not $mutex.WaitOne(0)) { Say '另一個 maple 正在更新遊戲,等它跑完…'; [void]$mutex.WaitOne() }
    try {
        $why = Get-Behind $dir
        if (-not $why) { return }
        if (Test-GameRunning) { Warn "遊戲有新版($why),但遊戲還開著,這次不更新"; return }
        Say "== 遊戲更新:$why"
        # 熱修補中途中斷再開,裝上去的會是一整片 0 的 exe。成功時它會被改名掉,還在就一定是殘骸
        Remove-Item -Force (Join-Path $dir 'ExePatch.dat') -ErrorAction SilentlyContinue
        & $Cmsdl tms --patch latest $dir --no-gui
        if ($LASTEXITCODE) { Warn 'cmsdl 更新失敗,照開(遊戲會自己叫 Patcher.exe)' }
    } finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
}

function Install-Game {
    $dir = $env:GAME_DIR
    if ((Test-Path $dir) -and (Get-ChildItem -Force $dir | Select-Object -First 1) -and -not (Test-Unfinished $dir)) {
        Die "$dir 不是空的,也不是上次沒下完的目錄;已經有遊戲就不用 install"
    }
    if (Test-GameRunning) { Die '遊戲還在跑,先 maple stop' }
    Install-Cmsdl
    Say "== 下載整份遊戲到 $dir(約 70GB;中斷了重跑 maple install 會接著下)"
    & $Cmsdl tms --download $dir --no-gui
    if ($LASTEXITCODE) { Die 'cmsdl 下載沒完成;重跑 maple install 會接著下' }
    "maple install $(Get-Date -Format yyyy-MM-dd)" | Set-Content (Join-Path $dir '.maple-cask-owned')
    Say '完成。開:maple'
}

# 沒有遊戲:問要不要下載
function Confirm-Game {
    if (Test-Path (Join-Path $env:GAME_DIR 'MapleStory.exe')) { return $true }
    if ($Interactive) {
        $ans = Read-Host "$($env:GAME_DIR) 裡沒有遊戲。現在下載(約 70GB,中斷了重跑 maple 會接著下)?[y/N]"
        if ($ans -match '^[yY]') { Install-Game; return $true }
    }
    [Console]::Error.WriteLine("$($env:GAME_DIR) 裡沒有 MapleStory.exe。已經有遊戲:改 $EnvFile 的 GAME_DIR 指過去;沒有:maple install 下載")
    return $false
}

# ---------------------------------------------------------------- 子命令
$script:GamePid = 0

function Start-Game {
    if (Test-GameRunning) { Say '遊戲已經在跑,不重開'; return $true }
    try { Update-Game } catch { Warn "遊戲更新檢查出錯,照開($($_.Exception.Message))" }
    if (-not (Confirm-Game)) { return $false }
    $p = Start-Process -FilePath (Join-Path $env:GAME_DIR 'MapleStory.exe') -WorkingDirectory $env:GAME_DIR -PassThru
    $script:GamePid = $p.Id
    Say '遊戲啟動中。'
    return $true
}

# 等登入表單最多 4 分鐘,出現才鑄 OTP,不跟 2 分鐘窗口賽跑;沒等到就不鑄
function Wait-Login([string[]]$rest) {
    $extra = @('--wait-game', '240')
    if ($script:GamePid) { $extra += @('--watch-pid', "$script:GamePid") }
    return (Invoke-Login @extra @rest)
}

function Show-Status {
    '{0,-10} {1}' -f '遊戲', $(if (Test-GameRunning) { '在跑' } else { '沒有' })
    '{0,-10} {1}' -f 'GAME_DIR', $env:GAME_DIR
    '{0,-10} {1}' -f '設定檔', $EnvFile
    '{0,-10} {1}' -f 'cmsdl', $(if (Test-Path $Cmsdl) { $Cmsdl } else { '沒裝(maple update)' })
}

function Stop-Game {
    $ps = @(Get-GameProcesses)
    if (-not $ps) { Say '遊戲沒在跑'; return }
    $ps | Stop-Process -Force -ErrorAction SilentlyContinue
    Say '已關閉'
}

function Update-Scripts {
    if (Test-Path (Join-Path $Repo '.git')) {
        if (Test-GameRunning) { Die '遊戲還在跑,先 maple stop 再更新' }
        Say '== 更新腳本(git pull --ff-only)'
        git -C $Repo pull --ff-only
        if ($LASTEXITCODE) { Die 'git pull 沒成功(有自己改過的檔?),先處理再 maple update' }
    }
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Here 'install.ps1') -NoPath
    exit $LASTEXITCODE
}

function Remove-All {
    $py = Get-Python
    $items = @(
        "工作排程器的「maple-keepalive」(保活)",
        "認證管理員的專用 passkey(maple-cask/maple-login/gamapass)",
        "$Data(session、cmsdl、快取)",
        "$Cfg(設定、上次選的帳號、passkey 安全狀態)"
    )
    Say '會刪掉:'; $items | ForEach-Object { Say "  $_" }
    Say "不會動:遊戲目錄 $($env:GAME_DIR)、這份腳本 $Repo"
    if ((Read-Host '確定?輸入 yes') -ne 'yes') { Say '沒刪任何東西'; return }
    $exe = $py[0]; $pre = @($py | Select-Object -Skip 1)
    & $exe @pre -c "import sys; sys.path.insert(0, r'$Tools'); import maple_win as w; w.keepalive_remove(); w.cred_delete()"
    Remove-Item -Recurse -Force $Data, $Cfg -ErrorAction SilentlyContinue
    # install.ps1 把 %LOCALAPPDATA%\maplestory-tw\bin 加進了使用者 PATH,一併拿掉
    $bin = Join-Path $Data 'bin'
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($userPath) {
        $kept = ($userPath -split ';' | Where-Object { $_ -and ($_.TrimEnd('\') -ne $bin) }) -join ';'
        if ($kept -ne $userPath) { [Environment]::SetEnvironmentVariable('Path', $kept, 'User') }
    }
    Say "已刪除。遊戲與腳本還在;要重新開始:powershell -ExecutionPolicy Bypass -File `"$Here\install.ps1`""
}

# ---------------------------------------------------------------- 分派
$cmd = if ($args.Count) { [string]$args[0] } else { '' }
$rest = @($args | Select-Object -Skip 1)

if ($cmd -match '^-[2-9]$') { Die 'Windows 版還不支援多開(-2 ~ -9)。' 2 }
switch -Regex ($cmd) {
    '^(-h|--help|help)$' {
        Get-Content $PSCommandPath -Encoding UTF8 | Select-Object -Skip 1 |
            ForEach-Object -Begin { $on = $true } -Process { if ($_ -eq '#>') { $on = $false }; if ($on) { $_ } }
        exit 0
    }
    # 更新前要看遊戲在不在跑,得先有 GAME_DIR;還沒設定過就沒有遊戲可查
    '^update$'    { if ($env:GAME_DIR -or (Test-Path $EnvFile)) { Import-Env }; Update-Scripts }
    '^uninstall$' { Remove-All; exit 0 }
    '^fetch$'     { Install-Cmsdl; exit 0 }   # 取得 build/CMSDL_VERSION 那版 cmsdl(install.ps1 / update 用)
}

Initialize-Env
Import-Env

switch ($cmd) {
    ''        {
        if (-not (Start-Game)) { exit 1 }
        $rc = Wait-Login $rest
        if ($rc) { Say '自動登入沒做成,自己登' }
        exit $rc
    }
    'game'    { if (Start-Game) { exit 0 } else { exit 1 } }
    'login'   {
        if (-not (Test-GameRunning)) { Die '遊戲沒在跑;先 maple game' }
        exit (Wait-Login $rest)
    }
    'stop'    { Stop-Game; exit 0 }
    'status'  { Show-Status; exit 0 }
    'install' { Install-Game; exit 0 }
    'qr'      { exit (Invoke-Login 'login' '--qr' @rest) }
    'session' { exit (Invoke-Login 'status' @rest) }
    default   { exit (Invoke-Login $cmd @rest) }   # otp / forget / passkey-setup / --name … 原樣轉給 maple-login
}
