# 自己 build

不想用 Releases 上的 tarball,或要改 patch,就自己 build。

## wine runner
```bash
build/build-wine.sh                      # BUILD_DIR=… JOBS=… 可覆寫
```
build 依賴(Ubuntu 24.04 / 26.04 實測;其他發行版對應同名套件):
```
sudo apt install build-essential bison flex pkg-config python3 perl mingw-w64 curl xz-utils \
  libx11-dev libxext-dev libxrandr-dev libxi-dev libxcursor-dev libxrender-dev libxfixes-dev \
  libxcomposite-dev libxinerama-dev libfreetype-dev libfontconfig-dev libvulkan-dev libgnutls28-dev \
  libasound2-dev libpulse-dev libgl-dev libegl-dev libudev-dev libunwind-dev libglib2.0-dev libsdl2-dev
```
腳本做的事:
1. 從 `dl.winehq.org` 下載上游的 wine release tarball(版本釘在 `build/WINE_VERSION`、sha256 釘在
   `build/WINE_SHA256`,下載後一定校驗)
2. 用 `patch -p1 -F0` 套 [`patches/`](../patches/README.md)
3. 以 `--enable-archs=i386,x86_64`(WoW64)編;ntsync 一律用 repo 內的 `build/include/linux/ntsync.h`(kernel UAPI header 原樣複製),
   configure 沒抓到就停 —— build 主機有沒有這個 header 都 build 出同樣有 ntsync 的 runner
4. 放進 GE-Proton 的 DXVK / vkd3d-proton(版本釘在 `build/GE_PROTON_VERSION`、sha512 釘在 `build/GE_PROTON_SHA512`(抄自官方 .sha512sum),下載後一定校驗;
   已經有解開的 GE-Proton 就用 `GE_DIR=…` 指過去)
5. 編 `tools/*.c`(mingw)
6. 打成 `maplestory-tw-wine-<版本>.tar.xz`,裡面附 patch 與 base 版本 + sha256(LGPL 義務)

產出的 `out/` 直接就是 `WINE_ROOT`。原始碼樹與 `obj/` 每次重跑都會重建,所以這支腳本可以無狀態地重複執行。

## gamescope(選用:要看得到中文輸入法候選窗)
發行版的 gamescope 能玩,只是看不到候選窗。要候選窗就自己編:
```bash
sudo apt install meson ninja-build glslang-tools libsdl2-dev libinput-dev libluajit-5.1-dev   # 加上 gamescope 上游 README 的依賴
build/build-gamescope.sh                 # 裝到 ~/.local/share/maplestory-tw/gamescope
```
然後在 `env.sh` 加 `export PATH=$HOME/.local/share/maplestory-tw/gamescope/bin:$PATH`
(gamescope 靠 PATH 找 `gamescopereaper`,找不到會秒退)。Ubuntu 26.04 實測;24.04 的系統函式庫太舊,不建議。
為什麼需要 gamescope、這個 patch 做什麼:[how-it-works §13](how-it-works.md)。

自己 build 的 runner 用法:`env.sh` 的 `WINE_ROOT` 指向 `build/out`。`maple update` 看到 `WINE_ROOT`
不是 `runners/current` 就只更新腳本,runner 由你自己負責。

## 發版(CI)
Releases 上的 tarball 就是 `build/build-wine.sh` 在 GitHub Actions(ubuntu-24.04)上跑出來的:
推 `v*` tag(major.minor.patch,例如 `v0.0.2`)會觸發 [`.github/workflows/release.yml`](../.github/workflows/release.yml),
build 完連同 `SHA256SUMS` 掛到該版的 Release。在 Actions 頁手動 Run workflow 則只 build、不發版,產物放在 workflow artifact。

發完 Release 會接著跑 [`mirror.yml`](../.github/workflows/mirror.yml),把同一份檔案放到 Cloudflare R2
(`https://dl.qazsskevin.org/<tag>/<檔名>`):GitHub Release 的 CDN 在台灣常只有幾十 KB/s。`maple update` 先試鏡像,
不通或校驗不符才回 GitHub;校驗碼只信 GitHub 上那份 `SHA256SUMS`。設 `MAPLE_MIRROR=`(空字串)就只用 GitHub。
舊版本要補鏡像:Actions 頁手動跑 mirror、填 tag。

## 檔案放哪
repo 只放腳本、patch、文件;大檔預設在 `~/.local/share/maplestory-tw/`(可用 `MAPLE_DATA` 改):
```
~/.local/share/maplestory-tw/runners/     maple update 下載的 runner(跟腳本同版的 Release):current → 在用的版本,previous → 上一版(--rollback 用)
~/.local/share/maplestory-tw/synced-version  runner / prefix 最後一次同步到的腳本版本;跟腳本版本不同時 maple 會問要不要同步
~/.local/share/maplestory-tw/build/       build/build-wine.sh 的 build 目錄(out/ = wine runner)
~/.local/share/maplestory-tw/gamescope/   build/build-gamescope.sh 的安裝目錄
~/.local/share/maplestory-tw/instances/   多開的第 2~9 組(maple -N setup)
~/.local/share/maplestory-tw/cmsdl/       maple update 下載的 cmsdl(版本見 build/CMSDL_VERSION),下載 / 更新遊戲用。
                                          換 CMSDL_VERSION 時兩個 sha 都要換:CMSDL_SHA256(Linux 版)與 CMSDL_SHA256_WINDOWS(Windows 版)
~/.config/maplestory-tw/env.sh            WINE_ROOT / WINEPREFIX / GAME_DIR / FONTS_DIR(第一次 maple 從 env.example 產生)
$GAME_DIR/.maple-cask-owned               這份遊戲是 maple install 下載的(maple uninstall 才會問要不要刪)
~/.cache/maplestory-tw/                   每次開遊戲的 log
$XDG_RUNTIME_DIR/maplestory-tw/           beanfun session(tmpfs,重開機就消失 —— 刻意的)
```
