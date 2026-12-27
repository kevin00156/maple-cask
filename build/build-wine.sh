#!/bin/bash
# 建 MapleStory TW 用的 wine runner:
#   上游 wine release tarball(dl.winehq.org,版本釘在 build/WINE_VERSION、
#   校驗碼釘在 build/WINE_SHA256)+ patches/,WoW64(i386 + x86_64),
#   再放進 GE-Proton 的 DXVK / vkd3d-proton 二進位。
#
# 用法:  build/build-wine.sh                       # build 目錄預設在 ~/.local/share/maplestory-tw/build
#        BUILD_DIR=/path JOBS=8 build/build-wine.sh
#        GE_DIR=/path/to/GE-ProtonXX-Y build/build-wine.sh   # 已經有解開的 GE-Proton 就指過去,省下載
#        GAMESCOPE_DIR=<build-gamescope.sh 的 GS_PREFIX> build/build-wine.sh   # 把 gamescope 一起放進 runner(Release 都有)
# 產出:  $BUILD_DIR/out/                                     # 直接可當 WINE_ROOT
#        $BUILD_DIR/maplestory-tw-wine-<version>.tar.xz      # Lutris / Heroic 的 wine runner
#        tools/*.exe                                         # 輔助工具,不進 git
#
# 每次執行都會重新解開原始碼樹再套 patch,所以可以重跑;
# $BUILD_DIR/wine-<版本>/ 與 $BUILD_DIR/obj/ 裡的東西會被丟掉。
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
BUILD_DIR=${BUILD_DIR:-${MAPLE_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/maplestory-tw}/build}
BUILD_DIR=$(mkdir -p "$BUILD_DIR" && cd "$BUILD_DIR" && pwd)
WINE_VERSION=$(cat "$REPO/build/WINE_VERSION")
WINE_SHA256=$(cat "$REPO/build/WINE_SHA256")
SRC=$BUILD_DIR/wine-$WINE_VERSION
OBJ=$BUILD_DIR/obj
OUT=$BUILD_DIR/out
TARBALL=$BUILD_DIR/wine-$WINE_VERSION.tar.xz
URL=https://dl.winehq.org/wine/source/${WINE_VERSION%%.*}.x/wine-$WINE_VERSION.tar.xz
JOBS=${JOBS:-$(nproc)}
GE_VERSION=$(cat "$REPO/build/GE_PROTON_VERSION")
GE_SHA512=$(cat "$REPO/build/GE_PROTON_SHA512")
GE_DIR=${GE_DIR:-$HOME/.steam/root/compatibilitytools.d/${GE_VERSION}-x86_64}
VERSION=$(git -C "$REPO" describe --tags --match 'v*' --always 2>/dev/null || echo dev)

echo "== 0. build 依賴 =="
missing=""
for tool in x86_64-w64-mingw32-gcc i686-w64-mingw32-gcc pkg-config curl sha256sum tar patch; do
    command -v "$tool" >/dev/null || missing="$missing $tool"
done
if [ -n "$missing" ]; then
    echo "缺:$missing"
    echo "Ubuntu/Debian:sudo apt install build-essential pkg-config mingw-w64 curl xz-utils,再加上編上游 wine 需要的那些(見 docs/building.md)"
    exit 1
fi

echo "== 1. 原始碼:上游 wine-$WINE_VERSION =="
# 上游 release tarball 自帶 configure 與所有生成檔,不需要 autoreconf /
# make_vulkan / make_specfiles / make_requests —— 那些是 Valve 樹才缺的東西。
if [ ! -f "$TARBALL" ]; then
    echo "   下載 $URL"
    curl -fL --retry 3 -o "$TARBALL.part" "$URL"
    mv "$TARBALL.part" "$TARBALL"
fi
echo "$WINE_SHA256  $TARBALL" | sha256sum -c -
rm -rf "$SRC"
tar -C "$BUILD_DIR" -xJf "$TARBALL"
[ -x "$SRC/configure" ] || { echo "解開後找不到 $SRC/configure"; exit 1; }

echo "== 2. patches =="
# tarball 沒有 .git,所以用 patch 而不是 git apply。-F0 = 不准 fuzz:
# patch 一旦要靠 fuzz 才套得上,就表示上游動過那段程式碼,要人看過再說。
for p in "$REPO"/patches/[0-9]*.patch; do
    echo "   $(basename "$p")"
    (cd "$SRC" && patch -p1 -F0 < "$p")
done

echo "== 3. configure + make(WoW64:i386 + x86_64,$JOBS jobs)=="
# $OBJ 每次清掉重建:$SRC 是重新解開的,tarball 保留的是上游的 mtime(比既有的 .o 舊),
# 增量 make 會把舊 .o 當成最新的而不重編 —— 換 base 的時候那會把上一棵樹的產物連進來。
case $OBJ in */obj) rm -rf "$OBJ" ;; *) echo "OBJ 路徑不對:$OBJ"; exit 1 ;; esac
mkdir -p "$OBJ" && cd "$OBJ"
# ntsync(/dev/ntsync)要 configure 時看得到 linux/ntsync.h,否則 wine 悄悄退回 wineserver 同步、什麼都不報;
# CI 的 ubuntu-24.04 就沒有。所以一律用 build/include 裡那份(kernel 7.0 的 UAPI header,原樣複製),
# build 主機有沒有都一樣;沒抓到就停,不要再發一版沒有 ntsync 的 runner(2026-10-23)。
"$SRC/configure" --enable-archs=i386,x86_64 --disable-tests --prefix="$OUT" \
    CPPFLAGS="-I$REPO/build/include ${CPPFLAGS:-}"
grep -q '^#define HAVE_LINUX_NTSYNC_H 1' include/config.h || { echo "configure 沒抓到 linux/ntsync.h"; exit 1; }
make -j"$JOBS"
case $OUT in */out) rm -rf "$OUT" ;; *) echo "OUT 路徑不對:$OUT"; exit 1 ;; esac
# install-lib = 只裝執行要的;install 會多帶 include/、.a import lib、winegcc 等開發用的東西(約 160MB)
make install-lib
# 預設是 -g 編的:不剝 tarball 296MB,剝完(加上第 6 步的 xz -9)72MB。GitHub Release 的 CDN 在台灣常只有幾十 KB/s。
# 要 debug 符號就自己 build、跳過這步。strip 碰到 shell script / 資料檔會報錯並原樣跳過,所以不看它的錯誤。
find "$OUT/bin" "$OUT/lib/wine/x86_64-unix" -type f -exec strip --strip-debug {} + 2>/dev/null || true
find "$OUT/lib/wine/x86_64-windows" -type f -exec x86_64-w64-mingw32-strip --strip-debug {} + 2>/dev/null || true
find "$OUT/lib/wine/i386-windows" -type f -exec i686-w64-mingw32-strip --strip-debug {} + 2>/dev/null || true
du -sh "$OUT"

echo "== 4. DXVK + vkd3d-proton(取自 $GE_VERSION)=="
if [ ! -d "$GE_DIR/files/lib/wine/dxvk" ]; then
    mkdir -p "$BUILD_DIR/ge"
    # 資產檔名帶架構後綴(GE-Proton11-6-x86_64.tar.gz)。sha512 釘在 build/GE_PROTON_SHA512(抄自官方同名 .sha512sum):
    # 不在 build 時下載校驗檔 —— 跟 tarball 同一個來源驗不出被換掉,而且 github.com 的 releases/download 會一直 504
    name=$GE_VERSION-x86_64.tar.gz
    base=https://github.com/GloriousEggroll/proton-ge-custom/releases/download/$GE_VERSION
    if [ ! -f "$BUILD_DIR/ge/$name" ]; then
        curl -fL --retry 10 --retry-all-errors -C - -o "$BUILD_DIR/ge/$name.part" "$base/$name"   # 534MB、GitHub CDN 會斷
        mv "$BUILD_DIR/ge/$name.part" "$BUILD_DIR/ge/$name"
    fi
    echo "$GE_SHA512  $BUILD_DIR/ge/$name" | sha512sum -c -
    tar -C "$BUILD_DIR/ge" -xzf "$BUILD_DIR/ge/$name"
    # shellcheck disable=SC2012  # 目錄名是 GE-Proton<版本>,沒有特殊字元
    GE_DIR=$(ls -d "$BUILD_DIR/ge"/GE-Proton*/ | head -1)
fi
cp -a "$GE_DIR/files/lib/wine/dxvk" "$GE_DIR/files/lib/wine/vkd3d-proton" "$OUT/lib/wine/"

echo "== 5. tools/*.exe(mingw)=="
# 建置指令只有一份,寫在各 .c 的檔頭註解裡(旗標每支不一樣:gdi32、-municode…)。
# 這裡撈出來直接跑,免得同一條命令在兩個地方各寫一次、然後走鐘。
for c in "$REPO"/tools/*.c; do
    cmd=$(grep -m1 -o 'x86_64-w64-mingw32-gcc .*' "$c" || true)
    [ -n "$cmd" ] || { echo "$(basename "$c") 檔頭沒有 mingw 建置指令"; exit 1; }
    echo "   $cmd"
    (cd "$REPO/tools" && eval "$cmd")
done

# gs-run.sh 優先用 $WINE_ROOT/gamescope/bin 這份;沒給 GAMESCOPE_DIR 就不附,執行時用發行版的
if [ -n "${GAMESCOPE_DIR:-}" ]; then
    echo "== 5b. gamescope(取自 $GAMESCOPE_DIR)=="
    mkdir -p "$OUT/gamescope/bin"
    install -s -m 755 "$GAMESCOPE_DIR"/bin/{gamescope,gamescopereaper,gamescopectl} "$OUT/gamescope/bin/"
    cp -r "$GAMESCOPE_DIR/share/licenses" "$OUT/gamescope/"
    cp "$REPO"/patches/gamescope-*.patch "$OUT/gamescope/"
    echo "gamescope $(cat "$REPO/build/GAMESCOPE_VERSION") (github.com/ValveSoftware/gamescope)" > "$OUT/gamescope/BASE"
fi

echo "== 6. 打包(LGPL:二進位旁邊附上 patch 與 base 版本)=="
mkdir -p "$OUT/patches"
cp "$REPO"/patches/[0-9]*.patch "$OUT/patches/"
echo "wine-$WINE_VERSION (dl.winehq.org) sha256=$WINE_SHA256" > "$OUT/patches/BASE"
cp "$REPO/LICENSE" "$OUT/LICENSE"
NAME=maplestory-tw-wine-$VERSION
XZ_OPT="-T0 -9" tar -C "$BUILD_DIR" --transform "s,^out,$NAME," -cJf "$BUILD_DIR/$NAME.tar.xz" out
sha256sum "$BUILD_DIR/$NAME.tar.xz"
echo "完成:WINE_ROOT=$OUT"
