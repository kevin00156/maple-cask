"""Windows 原生的平台層。

maple_passkey.py 與 maple-login 在 os.name == "nt" 時,把「跟作業系統有關」的同名函式換成這裡的實作;
流程本身(QR / passkey / OTP / 恢復規則 / 計數保存)一行都不分叉,只換底下的零件。
Linux 不會用到這個檔,但它要在 Linux 上 import 得起來(離線測試會測裡面的純邏輯)。

| Linux                                   | Windows(這裡)                                                    |
| --------------------------------------- | ------------------------------------------------------------------ |
| session 在 $XDG_RUNTIME_DIR(tmpfs)      | DPAPI 加密檔 + 開機識別:換過開機就當沒有(= 重開機就消失)          |
| Secret Service(secret-tool / gdbus)    | 認證管理員(CredWriteW / CredReadW,只有本機、只有這個使用者)       |
| Chromium CDP 走 fd3/fd4                 | --remote-debugging-io-pipes 繼承兩個 pipe handle,一樣沒有 TCP 埠   |
| Xvfb                                    | 視窗放到畫面外 + 焦點模擬(不用 headless,不改 UA)                  |
| process group + /proc 收屍              | Job Object(KILL_ON_JOB_CLOSE),只收自己開的那一群                  |
| fcntl.flock                             | msvcrt.locking                                                     |
| systemd user timer 保活                 | 工作排程器(每 10 分鐘,pythonw 不跳視窗)                          |
| /proc 找遊戲行程、443 連線              | EnumProcesses / GetExtendedTcpTable                                |
| gamescopectl 截圖                       | PrintWindow(PW_RENDERFULLCONTENT)                                 |
| wine 跑 mapletype.exe                   | 直接跑;加 --foreground(原生 Windows 的 SendInput 只進前景視窗)    |

秘密(私鑰、cookie、token)一樣不寫診斷、不落明文檔。
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from ctypes import wintypes

IS_WINDOWS = os.name == "nt"

# -----------------------------------------------------------------------------
# 路徑
# -----------------------------------------------------------------------------


def _base(var: str, fallback: str) -> str:
    return os.environ.get(var) or os.path.join(os.path.expanduser("~"), *fallback.split("\\"))


def config_dir() -> str:
    """設定、prefs、passkey 安全狀態:%APPDATA%\\maplestory-tw(對應 ~/.config/maplestory-tw)。"""
    return os.path.join(_base("APPDATA", r"AppData\Roaming"), "maplestory-tw")


def local_dir() -> str:
    """cmsdl、快取、log:%LOCALAPPDATA%\\maplestory-tw(對應 ~/.local/share、~/.cache)。"""
    return os.path.join(_base("LOCALAPPDATA", r"AppData\Local"), "maplestory-tw")


def runtime_dir() -> str:
    """對應 $XDG_RUNTIME_DIR/maplestory-tw。不是 tmpfs:要清的東西各自負責清(見 session 與 browser)。"""
    d = os.path.join(local_dir(), "run")
    os.makedirs(d, exist_ok=True)
    return d


# -----------------------------------------------------------------------------
# Win32 小工具
# -----------------------------------------------------------------------------


def _dll(name: str):
    return ctypes.WinDLL(name, use_last_error=True)


def _close(handle) -> None:
    k32 = _dll("kernel32")
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle(handle)


def _err(what: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{what} 失敗(Win32 錯誤 {code})")


# -----------------------------------------------------------------------------
# DPAPI + 開機識別:session 檔
# -----------------------------------------------------------------------------
#
# Linux 把 session 放 tmpfs:不落磁碟、重開機就消失。Windows 沒有 tmpfs,所以拆成兩件事做:
#   不可讀 → DPAPI(綁這個 Windows 使用者;別的使用者、別台電腦解不開)
#   重開機就消失 → 存檔時記下開機以來的毫秒數與牆上時間;讀檔時兩者對不起來 = 中間重開過機 → 刪掉
# DPAPI 擋不住「用你的帳號跑的程式」,這點跟 Linux 的 0600 一樣。

ENTROPY = b"maple-cask session v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(fn_name: str, data: bytes) -> bytes:
    crypt32, k32 = _dll("crypt32"), _dll("kernel32")
    fn = getattr(crypt32, fn_name)
    fn.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB), ctypes.c_void_p,
                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    fn.restype = wintypes.BOOL
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    inp, _keep1 = _blob(data)
    ent, _keep2 = _blob(ENTROPY)
    out = _BLOB()
    if not fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None,
              CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise _err(fn_name)
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        k32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    return _dpapi("CryptProtectData", data)


def unprotect(data: bytes) -> bytes:
    return _dpapi("CryptUnprotectData", data)


def uptime_ms() -> int:
    """開機以來的毫秒數(含睡眠、休眠)。"""
    k32 = _dll("kernel32")
    k32.GetTickCount64.restype = ctypes.c_uint64
    return int(k32.GetTickCount64())


BOOT_SLACK_MS = 5 * 60 * 1000  # 對時(NTP)會讓牆上時間跳幾秒到幾分鐘;差超過這個才當成重開過機


def same_boot(saved_at: float, saved_tick: int, now: float, tick: int, slack: int = BOOT_SLACK_MS) -> bool:
    """存檔那一刻跟現在是不是同一次開機。

    同一次開機時「開機毫秒數」與「牆上時間」走的距離一樣;重開過機的話 tick 從 0 重算,
    一定比預期小很多(就算後來開機時間又超過存檔時的 tick 也一樣)。
    """
    if tick < saved_tick:
        return False
    expected = saved_tick + (now - saved_at) * 1000
    return abs(tick - expected) <= slack


def _boot_path(path: str) -> str:
    return path + ".boot"


def _atomic_write(path: str, data: bytes) -> None:
    """臨時檔 + os.replace(同目錄是原子的)。目標正被另一個行程開著讀時 Windows 會拒絕換檔,稍等重試。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        for i in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == 19:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_session_file(path: str, data: dict) -> None:
    _atomic_write(path, protect(json.dumps(data).encode()))
    # 開機識別不是秘密,另放一個明文小檔:保活要「不解密」就能判斷重開過機
    _atomic_write(_boot_path(path), json.dumps({"saved_at": time.time(), "tick": uptime_ms()}).encode())


def read_session_file(path: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read()
    return json.loads(unprotect(raw).decode())


def drop_if_rebooted(path: str) -> None:
    """session 檔是上一次開機留下的(或沒有開機識別)就刪掉:等同 Linux 的 tmpfs 重開機清空。"""
    if not os.path.exists(path):
        return
    try:
        with open(_boot_path(path)) as f:
            boot = json.load(f)
        if same_boot(float(boot["saved_at"]), int(boot["tick"]), time.time(), uptime_ms()):
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for p in (path, _boot_path(path)):
        with contextlib.suppress(OSError):
            os.unlink(p)


# -----------------------------------------------------------------------------
# 認證管理員:專用 passkey
# -----------------------------------------------------------------------------

CRED_TARGET = "maple-cask/maple-login/gamapass"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2   # 只存本機、不跟漫遊設定檔走
ERROR_NOT_FOUND = 1168


class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", _FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR)]


def cred_read() -> bytes | None:
    adv = _dll("advapi32")
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    adv.CredFree.argtypes = [ctypes.c_void_p]
    pc = ctypes.POINTER(_CREDENTIAL)()
    if not adv.CredReadW(CRED_TARGET, CRED_TYPE_GENERIC, 0, ctypes.byref(pc)):
        if ctypes.get_last_error() == ERROR_NOT_FOUND:
            return None
        raise _err("CredReadW")
    try:
        c = pc.contents
        return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
    finally:
        adv.CredFree(pc)


def cred_write(blob: bytes) -> None:
    adv = _dll("advapi32")
    adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    c = _CREDENTIAL()
    c.Type = CRED_TYPE_GENERIC
    c.TargetName = CRED_TARGET
    c.Comment = "maple-login GamaPass passkey"
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    c.Persist = CRED_PERSIST_LOCAL_MACHINE
    c.UserName = "gamapass"
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise _err("CredWriteW")


def cred_delete() -> bool:
    adv = _dll("advapi32")
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    if adv.CredDeleteW(CRED_TARGET, CRED_TYPE_GENERIC, 0):
        return True
    if ctypes.get_last_error() == ERROR_NOT_FOUND:
        return False
    raise _err("CredDeleteW")


def _p():
    """maple_passkey(已載入)。用模組屬性呼叫,測試 patch 得到。"""
    return sys.modules["maple_passkey"]


def keyring_available() -> bool:
    """有沒有專用 passkey。認證管理員沒有「鎖住」這回事(登入 Windows 就是解鎖),只看存在與否。"""
    P = _p()
    try:
        return cred_read() is not None
    except OSError:
        raise P.UserActionRequired("無法確認認證管理員狀態；請使用者確認") from None


def keyring_store_ready() -> None:
    """Linux 要先確認預設 keyring 沒鎖;Windows 的認證管理員登入後一定可寫,不必檢查。"""


def secret(action, value=None):
    """同 Linux 的 secret():lookup 回驗證過的憑證或 None;store 寫入後讀回比對。"""
    P = _p()
    if action == "store":
        P.keyring_store_ready()
        try:
            cred_write(json.dumps(value).encode())
        except OSError:
            raise P.UserActionRequired("認證管理員保存失敗；請使用者確認") from None
        if secret("lookup") != value:
            raise P.PasskeyError("keyring 保存驗證失敗")
        return None
    if not P.keyring_available():
        return None
    try:
        raw = cred_read()
    except OSError:
        raise P.UserActionRequired("認證管理員讀取失敗；請使用者確認") from None
    if raw is None:
        return None
    return P.parse_credential(raw)


# -----------------------------------------------------------------------------
# 瀏覽器
# -----------------------------------------------------------------------------

# 預設瀏覽器的 ProgId → 我們認得的 Chromium 系。只解析已知的安裝路徑,不執行任意登錄檔裡的指令
PROGIDS = (("MSEdgeHTM", "msedge"), ("ChromeHTML", "chrome"), ("BraveHTML", "brave"), ("ChromiumHTM", "chromium"))
BROWSER_PATHS = {
    "chrome": r"Google\Chrome\Application\chrome.exe",
    "brave": r"BraveSoftware\Brave-Browser\Application\brave.exe",
    "chromium": r"Chromium\Application\chrome.exe",
    "msedge": r"Microsoft\Edge\Application\msedge.exe",
}
ORDER = ("chrome", "brave", "chromium", "msedge")   # 同 Linux:預設瀏覽器優先,其餘照這個順序;Edge 一定在,放最後


def default_browser() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    for scheme in ("https", "http"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\Windows\Shell\Associations"
                                rf"\UrlAssociations\{scheme}\UserChoice") as k:
                progid = winreg.QueryValueEx(k, "ProgId")[0]
        except OSError:
            continue
        for prefix, name in PROGIDS:
            if progid.startswith(prefix):
                return name
    return None


def browser_candidates(preferred: str | None, environ=None) -> list[str]:
    env = os.environ if environ is None else environ
    names = list(ORDER)
    if preferred in names:
        names.remove(preferred)
        names.insert(0, preferred)
    roots = [env.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    return [os.path.join(r, *BROWSER_PATHS[n].split("\\")) for n in names for r in roots if r]


def browser_executable() -> str:
    for exe in browser_candidates(default_browser()):
        if os.path.isfile(exe):
            return exe
    raise _p().PasskeyUnavailable("沒有可用的 Chromium 系瀏覽器（Edge / Chrome / Brave）")


class Pipe:
    """同 maple_passkey.Pipe(NUL 分隔 JSON、同步、每一步都有硬 deadline),但不靠 select ——
    Windows 的 select 只吃 socket。讀:背景執行緒一直讀進佇列;寫:在執行緒裡寫,主執行緒等到 deadline。"""

    def __init__(self, read_fd, write_fd, focus_emulation=False):
        self.read_fd, self.write_fd = read_fd, write_fd
        self.buffer = b""
        self.seq = 0
        self.on_event = lambda message: None
        self.focus_emulation = focus_emulation
        self._chunks: queue.Queue = queue.Queue()
        self._eof = False
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                chunk = os.read(self.read_fd, 65536)
            except OSError:
                chunk = b""
            self._chunks.put(chunk)
            if not chunk:
                return

    def _write(self, data, remaining):
        done, failed = threading.Event(), []

        def run():
            try:
                view = memoryview(data)
                while view:
                    n = os.write(self.write_fd, view)
                    if not n:
                        raise OSError("pipe closed")
                    view = view[n:]
            except OSError:
                failed.append(True)
            finally:
                done.set()

        threading.Thread(target=run, daemon=True).start()
        if not done.wait(remaining()):
            raise _p().PasskeyError("CDP 寫入逾時")
        if failed:
            raise _p().PasskeyError("瀏覽器 pipe 已關閉")

    def call(self, method, params=None, sid=None, timeout=15):
        P = _p()
        if method == "WebAuthn.enable" and sid and self.focus_emulation:
            # 畫面外的視窗沒有焦點,WebAuthn 會拒絕(document 沒有 focus)。Linux 的 Xvfb 裡它永遠有焦點;
            # 這裡用 CDP 的焦點模擬補上同一個條件。不改 UA、不改任何網站看得到的指紋。
            self.call("Emulation.setFocusEmulationEnabled", dict(enabled=True), sid, timeout)
        self.seq += 1
        ident = self.seq
        msg = dict(id=ident, method=method, params=params or {})
        if sid:
            msg["sessionId"] = sid
        end = time.monotonic() + timeout

        def remaining():
            left = end - time.monotonic()
            if left <= 0:
                raise P.PasskeyError("CDP 指令逾時")
            return left

        if self._eof:
            raise P.PasskeyError("瀏覽器 pipe 已關閉")
        self._write(json.dumps(msg).encode() + b"\0", remaining)
        while True:
            remaining()
            while b"\0" in self.buffer:
                remaining()
                raw, self.buffer = self.buffer.split(b"\0", 1)
                m = json.loads(raw)
                if m.get("id") == ident:
                    if "error" in m:
                        raise P.PasskeyError("CDP 指令失敗")
                    return m.get("result", {})
                if "method" in m:
                    self.on_event(m)
            try:
                chunk = self._chunks.get(timeout=remaining())
            except queue.Empty:
                raise P.PasskeyError("CDP 回應逾時") from None
            if not chunk:
                self._eof = True
                raise P.PasskeyError("瀏覽器 pipe 已關閉")
            self.buffer += chunk


# Job Object:瀏覽器與它開的所有子行程都在裡面,收拾時一次收掉,不碰使用者原本開著的瀏覽器
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9
CREATE_SUSPENDED = 0x4


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]


class _EXT_LIMIT(ctypes.Structure):
    _fields_ = [("Basic", _BASIC_LIMIT), ("Io", _IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _ACCOUNTING(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


def _job_new():
    k32 = _dll("kernel32")
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise _err("CreateJobObjectW")
    info = _EXT_LIMIT()
    info.Basic.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)):
        _close(job)
        raise _err("SetInformationJobObject")
    return job


def _job_active(job) -> int:
    k32 = _dll("kernel32")
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD, ctypes.c_void_p]
    info = _ACCOUNTING()
    if not k32.QueryInformationJobObject(job, JobObjectBasicAccountingInformation, ctypes.byref(info),
                                         ctypes.sizeof(info), None):
        raise _err("QueryInformationJobObject")
    return info.ActiveProcesses


def _job_start(job, proc) -> None:
    """行程是 CREATE_SUSPENDED 開的:先放進 job 再讓它跑,子行程才不會漏在 job 外面。"""
    k32, ntdll = _dll("kernel32"), _dll("ntdll")
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    handle = int(proc._handle)
    if not k32.AssignProcessToJobObject(job, handle):
        raise _err("AssignProcessToJobObject")
    if ntdll.NtResumeProcess(handle) != 0:
        raise OSError("NtResumeProcess 失敗")


def stop_child(proc, job=None, cdp=None, grace=5):
    """先請瀏覽器自己關(= SIGTERM),等不到就整個 job 終止(= SIGKILL)。確認 job 裡一個都不剩才算收完。"""
    if proc is None:
        return
    k32 = _dll("kernel32")
    if job is None:
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait(timeout=5)
        return
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    try:
        if cdp is not None and not cdp._eof:
            with contextlib.suppress(Exception):
                cdp.call("Browser.close", timeout=2)
        end = time.monotonic() + grace
        while _job_active(job) and time.monotonic() < end:
            time.sleep(.05)
        if _job_active(job):
            k32.TerminateJobObject(job, 1)
        end = time.monotonic() + 5
        while _job_active(job) and time.monotonic() < end:
            time.sleep(.05)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        if _job_active(job):
            raise _p().PasskeyError("自己的瀏覽器子行程未能清理")
    finally:
        _close(job)


# 不顯示視窗(對應 Linux 的 Xvfb):放到畫面外,並關掉「被遮住就降速」—— 不然頁面會被當成背景分頁節流
HIDDEN_ARGS = ["--window-position=-32000,-32000", "--window-size=1280,800",
               "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
               "--disable-features=CalculateNativeWinOcclusion"]


def browser_args(exe: str, profile: str, read_handle: int, write_handle: int, visible: bool) -> list[str]:
    args = [exe, "--remote-debugging-pipe", f"--remote-debugging-io-pipes={read_handle},{write_handle}",
            "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check"]
    if not visible and os.environ.get("MAPLE_PASSKEY_WINDOW") != "visible":
        args += HIDDEN_ARGS
    return args + ["about:blank"]


def hidden(visible: bool) -> bool:
    return not visible and os.environ.get("MAPLE_PASSKEY_WINDOW") != "visible"


@contextlib.contextmanager
def browser(runtime, visible=False):
    """同 maple_passkey.browser():我們自己的瀏覽器、全新臨時 profile、CDP 走 pipe、離開時全部收乾淨。

    profile 放 %LOCALAPPDATA%\\maplestory-tw\\run\\passkey-*(只有這個使用者讀得到),用完整個刪掉。
    Linux 要求 tmpfs 是因為 Chromium 會把 cookie 寫進 profile;Windows 沒有 tmpfs,改成「用完一定刪」。
    """
    import msvcrt

    P = _p()
    exe = P.browser_executable()
    os.makedirs(runtime, exist_ok=True)
    proc = job = cdp = None
    fds: list[int] = []
    with tempfile.TemporaryDirectory(prefix="passkey-", dir=runtime, ignore_cleanup_errors=True) as profile:
        try:
            r_in, w_in = os.pipe()      # 我們寫 → 瀏覽器讀
            r_out, w_out = os.pipe()    # 瀏覽器寫 → 我們讀
            fds += [r_in, w_in, r_out, w_out]
            h_read, h_write = msvcrt.get_osfhandle(r_in), msvcrt.get_osfhandle(w_out)
            for h in (h_read, h_write):
                os.set_handle_inheritable(h, True)
            si = subprocess.STARTUPINFO()
            si.lpAttributeList = {"handle_list": [h_read, h_write]}   # 只繼承這兩個,不漏別的 handle
            job = _job_new()
            proc = subprocess.Popen(browser_args(exe, profile, h_read, h_write, visible),
                                    startupinfo=si, close_fds=True, creationflags=CREATE_SUSPENDED,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            _job_start(job, proc)
            for fd in (r_in, w_out):
                os.close(fd)
                fds.remove(fd)
            cdp = Pipe(r_out, w_in, focus_emulation=hidden(visible))
            cdp.call("Browser.getVersion")
            yield cdp
        finally:
            try:
                stop_child(proc, job, cdp)
            finally:
                for fd in fds:
                    with contextlib.suppress(OSError):
                        os.close(fd)


def lock_nb(fd: int) -> None:
    """對應 fcntl.flock(LOCK_EX | LOCK_NB):拿不到鎖就丟 OSError。關檔即釋放。"""
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


# -----------------------------------------------------------------------------
# 遊戲行程
# -----------------------------------------------------------------------------

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 0x102


def _open(pid: int, access: int):
    k32 = _dll("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    return k32.OpenProcess(access, False, pid)


def process_ids() -> list[int]:
    psapi = _dll("psapi")
    n = 4096
    while True:
        arr = (wintypes.DWORD * n)()
        got = wintypes.DWORD()
        if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got)):
            raise _err("EnumProcesses")
        count = got.value // ctypes.sizeof(wintypes.DWORD)
        if count < n:
            return [arr[i] for i in range(count) if arr[i]]
        n *= 2


def process_image(pid: int) -> str | None:
    k32 = _dll("kernel32")
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    h = _open(pid, PROCESS_QUERY_LIMITED_INFORMATION)
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        _close(h)


def under(path: str, directory: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    d = os.path.normcase(os.path.abspath(directory)).rstrip("\\/")
    return p.startswith(d + os.sep)


def game_pids() -> list[str]:
    """執行檔在 $GAME_DIR 底下的行程(MapleStory.exe、BlackCipher 等),同 Linux 的「誰 map 了遊戲目錄」。"""
    game_dir = os.environ.get("GAME_DIR")
    if not game_dir:
        return []
    out = []
    for pid in process_ids():
        image = process_image(pid)
        if image and under(image, game_dir):
            out.append(str(pid))
    return out


def is_game_exe(pid) -> bool:
    image = process_image(int(pid))
    return bool(image) and os.path.basename(image).lower() == "maplestory.exe"


def pid_alive(pid: int) -> bool:
    k32 = _dll("kernel32")
    h = _open(int(pid), SYNCHRONIZE)
    if not h:
        return False
    try:
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
    finally:
        _close(h)


def alive(pid) -> bool:
    """maple 剛開的遊戲還在不在。MapleStory.exe 起來後可能換一個行程接手(更新器、反作弊),
    所以「我開的那個行程還在」或「遊戲目錄底下還有任何行程」都算還在。"""
    return pid_alive(int(pid)) or bool(game_pids())


# --- 443 連線 ---
AF_INET, AF_INET6 = 2, 23
TCP_TABLE_OWNER_PID_ALL = 5
MIB_TCP_STATE_ESTAB = 5


def tcp_rows(family: int) -> list[tuple[int, int, int]]:
    """(狀態, 對方 port, pid) 的清單。"""
    iphlp = _dll("iphlpapi")
    iphlp.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                          wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    size = wintypes.DWORD(0)
    iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_ALL, 0)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buf))
        rc = iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_ALL, 0)
        if rc == 0:
            return parse_tcp_table(buf.raw, family)
        if rc != 122:   # ERROR_INSUFFICIENT_BUFFER
            return []
    return []


def parse_tcp_table(raw: bytes, family: int) -> list[tuple[int, int, int]]:
    """MIB_TCPTABLE_OWNER_PID / MIB_TCP6TABLE_OWNER_PID → (狀態, 對方 port, pid)。port 是網路位元組序。"""
    count = struct.unpack_from("<I", raw, 0)[0]
    rows = []
    if family == AF_INET:
        # dwState, dwLocalAddr, dwLocalPort, dwRemoteAddr, dwRemotePort, dwOwningPid
        size, off = 24, 4
        for i in range(count):
            state, _la, _lp, _ra, rp, pid = struct.unpack_from("<6I", raw, off + i * size)
            rows.append((state, socket_port(rp), pid))
    else:
        # ucLocalAddr[16], dwLocalScopeId, dwLocalPort, ucRemoteAddr[16], dwRemoteScopeId, dwRemotePort,
        # dwState, dwOwningPid
        size, off = 56, 4
        for i in range(count):
            base = off + i * size
            rp, state, pid = struct.unpack_from("<3I", raw, base + 16 + 4 + 4 + 16 + 4)
            rows.append((state, socket_port(rp), pid))
    return rows


def socket_port(dw: int) -> int:
    return ((dw & 0xFF) << 8) | ((dw >> 8) & 0xFF)


def has_https(pid) -> bool:
    pid = int(pid)
    return any(state == MIB_TCP_STATE_ESTAB and port == 443 and owner == pid
               for family in (AF_INET, AF_INET6) for state, port, owner in tcp_rows(family))


# --- 截圖:判斷登入表單出現了沒 ---
PW_RENDERFULLCONTENT = 2
GAME_CLASSES = ("MapleStoryClass",)   # 同 Beanfun 的 auto_paste:MapleStoryClass / MapleStoryClassTW


def game_window(pid: int):
    user32 = _dll("user32")
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def on_window(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if any(cls.value.startswith(c) for c in GAME_CLASSES):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(on_window), 0)
    return found[0] if found else None


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def capture_client(hwnd) -> tuple[int, int, bytes] | None:
    """遊戲視窗客戶區的 BGRA 像素(上到下)。被遮住也拍得到(PW_RENDERFULLCONTENT);最小化拍不到。"""
    user32, gdi32 = _dll("user32"), _dll("gdi32")
    for fn in ("GetDC", "CreateCompatibleDC", "CreateCompatibleBitmap", "SelectObject"):
        getattr(user32 if fn == "GetDC" else gdi32, fn).restype = wintypes.HANDLE
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HANDLE]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.UINT]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HANDLE]
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    gdi32.GetDIBits.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteDC.argtypes = [wintypes.HANDLE]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    if user32.IsIconic(hwnd):
        return None
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right, rect.bottom
    if w < 320 or h < 240:
        return None
    wdc = user32.GetDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(wdc)
    bmp = gdi32.CreateCompatibleBitmap(wdc, w, h)
    old = gdi32.SelectObject(mdc, bmp)
    try:
        if not user32.PrintWindow(hwnd, mdc, PW_RENDERFULLCONTENT | 1):   # 1 = PW_CLIENTONLY
            return None
        bih = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bih), 0) != h:
            return None
        return w, h, buf.raw
    finally:
        gdi32.SelectObject(mdc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mdc)
        user32.ReleaseDC(hwnd, wdc)


def bgra_to_png(w: int, h: int, bgra: bytes) -> bytes:
    """最小的 PNG 編碼(RGB、無過濾)。maple-login 的 login_form_visible 吃 PNG,不想為了 Windows 另寫一份判斷。"""
    rows = bytearray()
    for y in range(h):
        row = bgra[y * w * 4:(y + 1) * w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]
        rows += b"\0" + rgb

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 1)) + chunk(b"IEND", b""))


def all_black(bgra: bytes) -> bool:
    """獨佔全螢幕的 DirectX 視窗 PrintWindow 只會拍到黑的;這種圖不能拿來判斷,當成拍不到。"""
    return not any(bgra[i] or bgra[i + 1] or bgra[i + 2] for i in range(0, len(bgra), 4 * 97))


def game_screenshot(pid) -> bytes | None:
    hwnd = game_window(int(pid))
    if not hwnd:
        return None
    shot = capture_client(hwnd)
    if shot is None or all_black(shot[2]):
        return None
    return bgra_to_png(*shot)


# -----------------------------------------------------------------------------
# 終端機、剪貼簿、通知、看圖
# -----------------------------------------------------------------------------


def console_setup() -> None:
    """UTF-8 輸出 + 開 ANSI(QR 用白底色碼)。Windows Terminal 本來就開;傳統主控台要自己開。"""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # 縮放不是 100% 時,沒宣告 DPI aware 的行程量到的是縮小過的視窗,PrintWindow 只截到左上角,表單永遠判不到
    with contextlib.suppress(OSError, AttributeError):
        u32 = _dll("user32")
        u32.SetProcessDpiAwarenessContext.argtypes = [wintypes.HANDLE]
        u32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4))   # PER_MONITOR_AWARE_V2
    with contextlib.suppress(OSError, AttributeError):
        k32 = _dll("kernel32")
        k32.GetStdHandle.restype = wintypes.HANDLE
        for std in (-11, -12):   # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            h = k32.GetStdHandle(std)
            mode = wintypes.DWORD()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x0004)   # ENABLE_VIRTUAL_TERMINAL_PROCESSING


def to_clipboard(text: str) -> str | None:
    """clip.exe 每台 Windows 都有。sid / OTP 都是 ASCII,不必管主控台字碼頁。"""
    try:
        subprocess.run(["clip"], input=text.encode("ascii", "replace"), check=True,
                       capture_output=True, timeout=10)
        return "clip"
    except (OSError, subprocess.SubprocessError):
        return None


def open_image(path: str) -> str | None:
    try:
        os.startfile(path)   # type: ignore[attr-defined]
        return "預設看圖程式"
    except OSError:
        return None


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def notify(title: str, body: str) -> None:
    """Windows 通知(toast)。做不到就算了 —— 跟 Linux 沒有 notify-send 一樣,降級但不中斷。"""
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
        "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$x=$t.GetElementsByTagName('text');"
        f"$x.Item(0).AppendChild($t.CreateTextNode({_ps_quote(title)})) > $null;"
        f"$x.Item(1).AppendChild($t.CreateTextNode({_ps_quote(body)})) > $null;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($t))")
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, timeout=20, creationflags=0x08000000)   # CREATE_NO_WINDOW


# -----------------------------------------------------------------------------
# 保活:工作排程器
# -----------------------------------------------------------------------------

TASK = "maple-keepalive"


def pythonw() -> str:
    """排程用 pythonw.exe:沒有主控台視窗,不會每 10 分鐘閃一下。"""
    exe = sys.executable or "python.exe"
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return cand if os.path.isfile(cand) else exe


def _xml_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def task_xml(command: str, arguments: str, minutes: int) -> str:
    """每 N 分鐘一次、只在使用者登入時跑、不需要系統管理員、電池模式也跑。"""
    start = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 60))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>maplestory-tw:每 {minutes} 分鐘戳一下 beanfun session 讓它不要過期</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition><Interval>PT{minutes}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{_xml_escape(command)}</Command><Arguments>{_xml_escape(arguments)}</Arguments></Exec>
  </Actions>
</Task>
"""


def keepalive_action(script: str) -> tuple[str, str]:
    return pythonw(), f'"{script}" keepalive'


def schtasks(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["schtasks", *args], capture_output=True, timeout=20,
                              creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError):
        return None


def task_query_xml() -> str | None:
    r = schtasks("/Query", "/TN", TASK, "/XML")
    if not r or r.returncode:
        return None
    raw = r.stdout
    for enc in ("utf-16", "utf-8", "mbcs"):
        with contextlib.suppress(UnicodeDecodeError, LookupError):
            return raw.decode(enc)
    return raw.decode("utf-8", "replace")


def keepalive_install(script: str, minutes: int) -> bool:
    command, arguments = keepalive_action(script)
    fd, path = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(task_xml(command, arguments, minutes).encode("utf-16"))
        r = schtasks("/Create", "/TN", TASK, "/XML", path, "/F")
        return bool(r) and r.returncode == 0
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


def task_exec(xml: str) -> tuple[str, str] | None:
    """排程 XML 裡的 (Command, Arguments)。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", xml.lstrip("\ufeff").strip()))
    except ET.ParseError:
        return None
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    ex = root.find("t:Actions/t:Exec", ns)
    if ex is None:
        return None
    return (ex.findtext("t:Command", "", ns).strip(), ex.findtext("t:Arguments", "", ns).strip())


def keepalive_installed_for(script: str) -> bool | None:
    """None = 沒裝;True = 裝了而且指向這份 maple-login 與這個直譯器;False = 裝了但指向別份。"""
    xml = task_query_xml()
    if xml is None:
        return None
    return task_exec(xml) == keepalive_action(script)


def keepalive_remove() -> None:
    schtasks("/Delete", "/TN", TASK, "/F")


def keepalive_last_result() -> int | None:
    """上一次保活的結束碼(0 = 成功;267011 = 還沒跑過)。語系無關:讀數字,不讀 schtasks 的中文欄名。"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"(Get-ScheduledTaskInfo -TaskName '{TASK}').LastTaskResult"],
                           capture_output=True, text=True, timeout=20, creationflags=0x08000000)
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# -----------------------------------------------------------------------------
# 設定檔
# -----------------------------------------------------------------------------

ENV_LINE = re.compile(r"""^\s*\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*'((?:[^']|'')*)'\s*$""")


def env_file() -> str:
    """%APPDATA%\\maplestory-tw\\env.ps1(第 N 組是 env-N.ps1),由 maple.ps1 產生。對應 Linux 的 env.sh。"""
    n = os.environ.get("MAPLE_INSTANCE", "1")
    return os.environ.get("MAPLE_ENV") or os.path.join(
        config_dir(), "env.ps1" if n in ("", "1") else f"env-{n}.ps1")


def parse_env(text: str) -> dict:
    """只認 maple.ps1 自己寫的那種行:$env:NAME = '值'(單引號、'' 跳脫)。其他行一律不理,不執行任何東西。"""
    out = {}
    for line in text.splitlines():
        m = ENV_LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2).replace("''", "'")
    return out


def load_env() -> None:
    """maple.ps1 已經設好環境變數就不讀。單獨跑 maple-login 時從 env.ps1 補。"""
    if os.environ.get("GAME_DIR"):
        return
    try:
        with open(env_file(), encoding="utf-8-sig") as f:
            values = parse_env(f.read())
    except OSError:
        return
    for k, v in values.items():
        os.environ.setdefault(k, v)


def mapletype_problem(path: str) -> str | None:
    """Windows 沒有 mingw 很正常:mapletype.exe 由 maple.ps1 安裝時下載或由 CI 編好。有 gcc 才當場編。"""
    if os.path.isfile(path):
        return None
    src = path[:-len(".exe")] + ".c"
    gcc = shutil.which("x86_64-w64-mingw32-gcc") or shutil.which("gcc")
    if gcc and os.path.isfile(src):
        r = subprocess.run([gcc, "-O2", "-municode", "-fexec-charset=UTF-8", "-o", path, src],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return None
        print(r.stderr.strip(), file=sys.stderr)
    return (f"沒有 {path}。重跑 tools\\windows\\install.ps1 會下載編好的那份;"
            "或裝 mingw(winget install BrechtSanders.WinLibs.POSIX.UCRT)後重跑 maple。")
