# patches/

套在上游 wine-10.16 release tarball 上(`build/build-wine.sh` 用 `patch -p1 -F0`,不准 fuzz:
套不上就表示上游動過那段,要人看過再說)。每個 patch 的檔頭是完整的 commit message,寫著問題、根因與實測。

| | 檔案 | 用途 | 上游? |
|---|---|---|---|
| 0001 | `kernelbase` `.msf` sidecar | BlackCipher 乾淨複本比對(沒有它就黑畫面;每輪產生 8 個 `.msf`、一個 `.tmp` 都沒有)。作法來自 Nexon 依 LGPL 公開的 CrossOver 原始碼樹,見 [how-it-works §2](../docs/how-it-works.md) | 遊戲專屬,不送 |
| 0002 | `kernelbase` `CreateFileA("ws2_32.dll")` 重導向 | 同上,BlackCipher 用裸檔名開 ws2_32 | 遊戲專屬,不送 |
| 0003 | `win32u` GASP 在有次像素能力的系統上也生效 | 字型:新細明體的 1-bit 點陣 strike 才會被用 | **通用 bug,待送** |
| 0004 | `win32u` 點陣基礎字型不做抗鋸齒 | 字型:不污染 font-link 鏈的 aa_flags | **通用 bug,待送** |
| 0005 | `kernelbase` `CharPrevExA` NULL 解參考 | `CharPrevExA(950, NULL, NULL, 0)` 會炸;上游 11.17 已修,本 base(10.16)仍需要 | 上游已修 |
| 0007 | `ntdll` 新執行緒堆疊清零 960KB(10.0 的值;10.16 是 60KB) | **未證實有效**,診斷時留下的候選 | 不送 |
| 0008 | `winex11` 每-app 關掉 `_NET_ACTIVE_WINDOW` 請求 | 不經 gamescope 時遊戲每幾秒把桌面焦點搶回去;鍵設在 `AppDefaults\<exe>\X11 Driver`,預設維持上游行為(實測 28/30 → **0/30**) | 通用機制,可考慮送上游 |
| 0009 | `win32u` 純水平縮放時保留點陣 strike 並自己壓縮 | 字型:遊戲九成的字送 `System h=16 w=7`,wine 只要有縮放矩陣就丟掉內嵌點陣、改走外框,筆畫斷裂。對 Windows 實測墨水像素 1700 → **2003**(Windows 1986),advance 一致。細節 [how-it-works §7](../docs/how-it-works.md) | **通用 bug,待送** |
| 0010 | `win32u` IME 通知繞過被 subclass 的 IME 視窗 | 遊戲內打中文(遊戲換掉了 Default IME 視窗的 wndproc) | 可考慮送上游 |
| 0011 | `imm32` IME UI 視窗隨 owner 死掉後重建 | 遊戲內打中文(wine bug:`imc->ui_hwnd` 指向死 handle) | **通用 bug,待送** |
| 0012 | `winex11` 由 wineserver 做 Windows 式 auto-repeat;driver 一讀到放開就通知 server 收回多排的連發 | 綁在 Shift / Ctrl / Alt 的技能按住會連發(X server 寫死修飾鍵不 repeat);換圖時不會替已放開的 Enter 補連發(MC-20) | 可考慮送上游 |
| 0013 | `server` 跨行程讀記憶體改用 `process_vm_readv`,不再 ptrace 停住目標 | 2026-10-21 遊戲更新後的卡頓:BlackCipher 大量 `ReadProcessMemory`,每次都把遊戲主執行緒停住(被讀的執行緒實測只剩 46-55% 速度 → **98-99%**) | **通用 bug,待送** |
| 0014 | `winex11` 有 owner 的 popup 一顯示就交給視窗管理員(`WINE_X11_MANAGE_OWNED_POPUPS=1`,預設關) | 聊天室獨立視窗(MC-34):沒有它聊天室不會獨立,所以 `gs-run.sh` 缺了就不開這個功能。選單、下拉清單、提示框都是置頂的,不受影響 | 遊戲專屬,不送 |
| gamescope-0001 | gamescope 畫輸入法的 override-redirect 視窗(當 decoration 畫,不拿鍵盤焦點) | 中文輸入法候選窗 | gamescope,可考慮送 |
| gamescope-0002 | gamescope 收到 `_NET_WM_STATE` client message 後把屬性寫回(EWMH) | 視窗模式進拍賣場:wine 等這個寫回才縮小視窗,沒有就只畫在左上角 | **通用 bug,待送** |
| gamescope-0003 | 不改幾何的 ConfigureRequest 回一個合成 ConfigureNotify(ICCCM 4.1.5) | 同上:登入 1366→1920 那次 wine 的請求沒回應,之後所有視窗變更都被 wine 延後(需 0002) | **通用 bug,待送** |
| gamescope-0004 | 有擁有者的對話框各開一個桌面視窗(`--virtual-connector-strategy PerDialog`,預設關) | 聊天室獨立視窗(選用,`MAPLE_DETACH_CHAT=1`) | 焦點追蹤與 use-after-free 的部分是**通用 bug,可考慮送** |
| gamescope-0005 | 還原 wlroots bb1f8673,不用 libwayland 1.24 才有的 `wl_resource_post_error_vargs` | 同一份 gamescope 要能在 Debian 13(libwayland 1.23)上跑(MC-21);不支援 Debian 13 之後可拿掉 | 不送 |
| gamescope-0006 | 主視窗隱藏後,等桌面回 configure 才再送畫面(移植上游 3.17.0 的三個 commit,補一個 buffer 沒歸還的洞) | 遊戲途中 gamescope 突然死掉,log 有 `protocol error 3 on xdg_surface`(MC-21) | 上游已修;沒歸還的部分是**通用 bug,待送** |
| gamescope-0007 | 子行程收完後 `_exit(0)`,跳過 exit handler | 關遊戲後 gamescope 在 NVIDIA driver 的 destructor 裡崩潰、偶爾卡住,留 core dump、桌面跳崩潰通知(MC-25;遊戲本身已經關了,不影響) | 繞過 NVIDIA driver 的問題,不送 |

量測用的探針在 [`tools/dev/`](../tools/dev/README.md)。
