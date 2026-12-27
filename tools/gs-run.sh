#!/bin/bash
# 在 gamescope 裡跑楓之谷。這是建議(實際上是必要)的啟動方式,理由見 docs/known-issues.md「一定要經 gamescope」:
#   - 直接跑在桌面的 X 上,常常還沒畫出登入畫面就「與登入伺服器連線中斷」(實測 1/7);經 gamescope 10/10。
#   - 遊戲活在 gamescope 自己的 Xwayland 裡,永遠是唯一有焦點的視窗:不會搶你桌面的焦點,
#     你切去別的視窗時它也不會收到 deactivate。
# 前提:遊戲已關、wineserver 已死(wine 的 explorer desktop 得在 gamescope 的 Xwayland 上重生)。
#   沒給 GS_ARGS 時照遊戲自己存的設定挑(docs/known-issues.md「拍賣場被拉伸」):
#     遊戲是「視窗模式」→ -w/-h(遊戲選單能選的上限)固定 1920x1080,-W/-H(gamescope 視窗)= 遊戲設定的解析度。
#                        gamescope 把遊戲視窗縮放成 -W/-H ÷ 視窗大小,跟 -w/-h 無關,所以照樣 1:1;
#                        兩者若綁在一起,選了 1366 下次就只開 1366、選單選不回 1920。遊戲裡換解析度,重開才回到 1:1。
#     遊戲是「全螢幕」  → 固定 1366x768 = 登入畫面的解析度。換別的,登入畫面要切非原生模式 → 卡死斷線(實測 1/12)。
#   要自己指定:GS_ARGS="-W 1366 -H 768 -f" tools/gs-run.sh
#   gamescope 用 runner 附的那份(有 patches/gamescope-*:中文候選窗、聊天室獨立視窗……)。要用別的:
#     自建的 → 把它的 bin/ 放進 PATH 最前面(env.sh 裡設);發行版的 → MAPLE_GAMESCOPE=system
set -euo pipefail
HERE=$(dirname "$(readlink -f "$0")")
# shellcheck source=tools/maple-lib.sh
source "$HERE/maple-lib.sh"
if [ -z "${WINE_ROOT:-}" ]; then
    # shellcheck source=/dev/null  # 使用者自己的設定檔,不在 repo 裡
    source "${MAPLE_ENV:-$CFG/env.sh}"
fi
: "${WINE_ROOT:?請設定 WINE_ROOT(見 env.example)}" "${WINEPREFIX:?請設定 WINEPREFIX}"
command -v gamescope >/dev/null || { echo "缺 gamescope,各發行版的套件名見 README「需求」" >&2; exit 1; }
# runner 附的 gamescope 只取代發行版的,PATH 上是使用者自己編的就不動。--help 能跑 = 這台的函式庫都對得上
# (LD_BIND_NOW:缺函式當場失敗,不要玩到一半才死);對不上、或 runner 沒附(v1.0.4 以前、自己 build 的)就用發行版的
GS_BIN=$WINE_ROOT/gamescope/bin
case $(command -v gamescope) in
/usr/bin/* | /usr/games/*)
    if [ "${MAPLE_GAMESCOPE:-}" != system ] && LD_BIND_NOW=1 "$GS_BIN/gamescope" --help >/dev/null 2>&1; then
        export PATH=$GS_BIN:$PATH      # 放 PATH 而不是寫死路徑:gamescope 靠 PATH 找 gamescopereaper
    fi ;;
esac
# 只看「這個 prefix」的 wineserver:多開時別的實例(別的 prefix)在跑不相干
if prefix_has "$WINEPREFIX" -x wineserver; then
    echo "這個 prefix 的 wineserver 還活著;先關遊戲,再 WINEPREFIX=$WINEPREFIX \"$WINE_ROOT/bin/wineserver\" -k,不然 explorer 的 desktop 留在桌面的 display" >&2; exit 2
fi
# 遊戲把畫面設定存在 HKLM\Software\Wow6432Node\Wizet\MapleStory;soScreenMode 1 = 視窗
game_size() {
    local reg=$WINEPREFIX/system.reg w h
    grep -q '^"soScreenMode"=dword:00000001' "$reg" 2>/dev/null || { echo "-W 1366 -H 768"; return; }
    w=$(sed -n 's/^"soResolutionWidth"=dword:\([0-9a-f]*\).*/\1/p' "$reg")
    h=$(sed -n 's/^"soResolutionHeight"=dword:\([0-9a-f]*\).*/\1/p' "$reg")
    [ -n "$w" ] && [ -n "$h" ] && echo "-w 1920 -h 1080 -W $((16#$w)) -H $((16#$h))" || echo "-W 1366 -H 768"
}
GS_ARGS=${GS_ARGS:-$(game_size)}
# 聊天室獨立視窗(MC-34):要 gamescope-0004、runner 的 0014 與 Wayland 桌面,缺一個就照舊畫在遊戲裡,不擋開遊戲
if [ "${MAPLE_DETACH_CHAT:-0}" = 1 ]; then
    if [ -n "${WAYLAND_DISPLAY:-}" ] && [[ $(gamescope --help 2>&1) == *PerDialog* ]] &&
       grep -qaF WINE_X11_MANAGE_OWNED_POPUPS "$WINE_ROOT/lib/wine/x86_64-unix/winex11.so"; then
        GS_ARGS+=" --virtual-connector-strategy PerDialog"
        export WINE_X11_MANAGE_OWNED_POPUPS=1      # 沒有它聊天室會停在看不見的第二個螢幕
    else
        echo "提示:MAPLE_DETACH_CHAT=1 需要 Wayland 桌面和 v1.0.5 以後的 runner(maple update);有自己編 gamescope 或 wine 的話要重編。這次照舊畫在遊戲裡" >&2
    fi
fi
echo "gamescope $GS_ARGS"
export MAPLE_LOG=${MAPLE_LOG:-$CACHE/gs-$(date +%m%d-%H%M%S).log}
echo "log → $MAPLE_LOG"
# maple-timens:wine 看到的開機時間從 0 開始,開機超過 24.8 天才不會卡「伺服器連線中」(MC-27)。
# 只包 run.sh 不包 gamescope:時間只有 wine 需要動,gamescope 留在外面
# shellcheck disable=SC2086  # GS_ARGS 是多個參數,要靠字詞分割拆開
exec gamescope $GS_ARGS -- "$HERE/maple-timens" "$HERE/../run.sh"
