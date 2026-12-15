# Windows 原生

同一份 repo、同一套流程,只是遊戲直接跑在 Windows 上:打 `maple` → 遊戲有新版先用 cmsdl 更新 → 開遊戲 →
等登入表單出現 → 鑄 OTP(已存 session → 專用 passkey → QR)→ 自動打進 sid 與 OTP。
沒有 wine、gamescope、prefix、字型、輸入法要處理。

> 狀態:平台層在 CI(windows-latest)上測過 DPAPI、認證管理員、Job Object 與「真的開 Edge 走 pipe 掛虛擬 authenticator」;
> **對真的遊戲與真的 beanfun 登入還沒實測**。第一次請用 `maple login --no-submit`(填好不送出)確認兩欄都對。

## 安裝
需要 Windows 10 / 11、git。不需要系統管理員。

```powershell
git clone https://github.com/kevin00156/maple-cask
powershell -ExecutionPolicy Bypass -File maple-cask\tools\windows\install.ps1
```

`install.ps1` 會:裝 Python 3.10+(沒有就問要不要用 winget 裝)與 `requests`、`cryptography`;
拿 `mapletype.exe`(Release 有附就下載並對 `SHA256SUMS`,沒有就用 gcc 編);下載釘住版本的 cmsdl 並驗 sha256;
把 `maple` 指令放進 `%LOCALAPPDATA%\maplestory-tw\bin` 並加進使用者 PATH。每一步都可以重跑。

裝完開一個**新的**終端機(Windows Terminal 最好,QR 畫得出來):

```powershell
maple passkey-setup        # 一次就好:註冊專用 passkey,之後 maple 自動登入
maple                      # 開遊戲 → 等表單 → 自動打進去
maple login --no-submit    # 第一次建議:填好但不按登入,確認兩欄都對再自己按
maple help                 # 全部指令
```

第一次跑 `maple` 會問遊戲目錄;沒有遊戲就問要不要用 cmsdl 下載(約 70GB)。

## 專用 passkey:不用每次授權
跟 Linux 一樣:`maple passkey-setup` 開一個新視窗,你自己登入、處理確認 / CAPTCHA,再新增一把 **maple-login 專用**的 passkey。
工具從 CDP 虛擬 authenticator 拿到這把新憑證,存進 **Windows 認證管理員**(`maple-cask/maple-login/gamapass`,只存本機、
只有你這個 Windows 使用者讀得到),並讀回驗證。之後 session 失效時,`maple` 會在背景開一個看不到的瀏覽器、
讓網站自己的 JS 跑完 GamaPass 登入、由虛擬 authenticator 出示這把 passkey —— **不跳 Windows Hello、不用掃 QR**。

- 不沿用你在 Edge / Chrome / Windows Hello 裡原本的 passkey:那些私鑰拿不出來,每次都要你按 PIN 或指紋。
- signCount 與 dirty 防護、CAPTCHA 一律停下、OTP 一次恢復的規則都跟 Linux 同一份程式碼(`tools/maple_passkey.py`)。
- 安全性的代價:這把 passkey 的私鑰在認證管理員裡,任何「用你的帳號跑的程式」都讀得到(Linux 的 Secret Service 也一樣)。
  要撤銷:到 Gamania 帳號的安全性設定刪掉這把 passkey,再 `maple uninstall` 或在認證管理員刪掉那筆。

背景瀏覽器看不到是因為視窗放在畫面外。如果 passkey 登入一直逾時,可以設 `$env:MAPLE_PASSKEY_WINDOW = 'visible'`
讓它顯示出來看卡在哪(寫進 `%APPDATA%\maplestory-tw\env.ps1` 就每次都顯示)。

## 跟 Linux 的對照
程式流程一行不分叉:`maple-login` 與 `maple_passkey.py` 在 Windows 上把碰作業系統的函式換成 `tools/maple_win.py` 的同名實作。

| Linux | Windows |
|---|---|
| `tools/maple`(bash) | `tools/windows/maple.ps1`(子命令相同;多開 `-2`~`-9` 還沒做) |
| `~/.config/maplestory-tw/env.sh` | `%APPDATA%\maplestory-tw\env.ps1`(只認 `$env:名稱 = '值'`) |
| session 在 tmpfs,重開機消失 | DPAPI 加密檔;另記開機識別,重開機後第一次讀到就刪掉 |
| Secret Service | 認證管理員 |
| Chromium CDP 走 fd3/fd4 | `--remote-debugging-io-pipes` 繼承兩個 pipe handle,一樣不開 TCP 除錯埠 |
| Xvfb | 視窗放畫面外 + CDP 焦點模擬;不用 headless、不改 UA |
| process group 收屍 | Job Object,只收自己開的瀏覽器 |
| systemd user timer 保活 | 工作排程器「maple-keepalive」,每 10 分鐘,pythonw 不跳視窗 |
| `/proc` 找遊戲、看 443 連線 | EnumProcesses、GetExtendedTcpTable |
| gamescopectl 截圖判斷表單 | PrintWindow(被遮住也拍得到;最小化或獨佔全螢幕拍不到 → 退回「443 + 3 秒」) |
| wine 跑 `mapletype.exe` | 直接跑,多一個 `--foreground`:先把遊戲叫到前景,途中前景換人就停手 |
| 剪貼簿 klipper / xclip / wl-copy | `clip.exe` |
| `maple-game sync` 的 `SEEK_HOLE` | 看 `MapleStory.exe` 結尾是不是一整片 0 |

## 為什麼 mapletype 在 Windows 要 `--foreground`
`mapletype.c` 檔頭寫了不碰 `SetForegroundWindow` 的理由:**wine 的** dinput 會因此 unacquire、鍵盤全死。
原生 Windows 沒有這個問題(Beanfun 的 auto_paste 也是先 `SetForegroundWindow` 再打),反而有另一個:
沒有 gamescope 讓遊戲永遠有焦點,`SendInput` 只進前景視窗。所以 Windows 上:

- 動手前遊戲不在前景就叫它到前景;Windows 不准(你正在別的視窗打字時常見)就整個不做,改用剪貼簿。
- 打到一半前景換人就立刻停手(回 5),不會把 Ctrl+A / Enter 送進別的程式。

## 解除安裝
`maple uninstall`:列出要刪的(保活排程、認證管理員那筆 passkey、`%LOCALAPPDATA%\maplestory-tw`、`%APPDATA%\maplestory-tw`、
PATH 那一條)問過再刪。遊戲目錄與 repo 不動。

## 已知限制
- 多開還沒做。
- 表單偵測假設登入畫面是 1366x768 等比填滿客戶區(同 Linux 的取樣點);全螢幕加黑邊的話會判不到,
  等滿 240 秒後提示用 `maple otp` 手動鑄。
- `MAPLE_SESSION_FILE` 覆寫路徑時,保活排程不會帶上它(排程沒有你終端機的環境變數)。
