"""Windows 平台層(tools/maple_win.py)的離線測試。

純邏輯在任何平台都跑;碰 Win32 的(DPAPI、認證管理員、瀏覽器 pipe、Job Object)只在 Windows 跑 ——
CI 的 windows-latest 會跑到。不連任何網站、不讀真的 session / passkey(認證管理員用測試專用的名稱)。
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import maple_passkey as p  # noqa: E402
import maple_win as w  # noqa: E402

loader = importlib.machinery.SourceFileLoader('maple_login_win_test', str(TOOLS/'maple-login'))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cli
loader.exec_module(cli)

WINDOWS = os.name == 'nt'
CRED = dict(credentialId='dummy-id', rpId=p.RP, privateKey='dummy-key', userHandle='dummy-user', signCount=3)


class Boot(unittest.TestCase):
    def test_same_boot(self):
        self.assertTrue(w.same_boot(1000.0, 50_000, 1060.0, 110_000))
        self.assertTrue(w.same_boot(1000.0, 50_000, 1060.0, 110_000 + 60_000))   # 對時誤差在容忍內

    def test_rebooted(self):
        self.assertFalse(w.same_boot(1000.0, 50_000, 1060.0, 20_000))               # tick 歸零重算
        # 重開機後開了很久,tick 又超過存檔時的值:仍要看得出來
        self.assertFalse(w.same_boot(1000.0, 50_000, 1000.0 + 86400, 60_000_000))

    def test_drop_if_rebooted(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'session.json')
            Path(path).write_bytes(b'x')
            Path(path + '.boot').write_text(json.dumps({'saved_at': time.time(), 'tick': 10**12}))
            with patch.object(w, 'uptime_ms', return_value=1000):
                w.drop_if_rebooted(path)
            self.assertFalse(os.path.exists(path))
            self.assertFalse(os.path.exists(path + '.boot'))

    def test_keep_same_boot(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'session.json')
            Path(path).write_bytes(b'x')
            Path(path + '.boot').write_text(json.dumps({'saved_at': time.time(), 'tick': 5000}))
            with patch.object(w, 'uptime_ms', return_value=5000):
                w.drop_if_rebooted(path)
            self.assertTrue(os.path.exists(path))

    def test_missing_boot_record_drops(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'session.json')
            Path(path).write_bytes(b'x')
            w.drop_if_rebooted(path)
            self.assertFalse(os.path.exists(path))


class Tcp(unittest.TestCase):
    def test_port_byte_order(self):
        self.assertEqual(w.socket_port(0xBB01), 443)

    def test_parse_v4(self):
        rows = [(5, 0, 0, 0, 0xBB01, 1234), (2, 0, 0, 0, 0xBB01, 1234), (5, 0, 0, 0, 0x5000, 99)]
        raw = struct.pack('<I', len(rows)) + b''.join(struct.pack('<6I', *r) for r in rows)
        self.assertEqual(w.parse_tcp_table(raw, w.AF_INET), [(5, 443, 1234), (2, 443, 1234), (5, 80, 99)])

    def test_parse_v6(self):
        row = b'\0' * 16 + struct.pack('<II', 0, 0) + b'\0' * 16 + struct.pack('<IIII', 0, 0xBB01, 5, 77)
        raw = struct.pack('<I', 1) + row
        self.assertEqual(w.parse_tcp_table(raw, w.AF_INET6), [(5, 443, 77)])

    def test_has_https(self):
        with patch.object(w, 'tcp_rows', side_effect=lambda fam: [(5, 443, 7)] if fam == w.AF_INET6 else [(5, 80, 7)]):
            self.assertTrue(w.has_https('7'))
            self.assertFalse(w.has_https('8'))


class Png(unittest.TestCase):
    def test_roundtrip_through_login_decoder(self):
        width, height = 5, 3
        bgra = bytearray()
        for y in range(height):
            for x in range(width):
                bgra += bytes((x * 10, y * 20, 200, 255))   # B, G, R, A
        png = w.bgra_to_png(width, height, bytes(bgra))
        got = cli.png_rgb(png)
        self.assertIsNotNone(got)
        gw, gh, rgb = got
        self.assertEqual((gw, gh), (width, height))
        self.assertEqual(rgb(4, 2), (200, 40, 40))

    def test_form_detection_uses_same_rule(self):
        # 照 FORM_BUTTON / FORM_FIELDS 的取樣點畫一張「表單」,Windows 截圖編出來的 PNG 要判得出來
        width, height = 200, 100
        px = bytearray(width * height * 4)
        for (color, pts) in (cli.FORM_BUTTON, cli.FORM_FIELDS):
            r, g, b = color
            for fx, fy in pts:
                i = (int(fy * height) * width + int(fx * width)) * 4
                px[i:i + 4] = bytes((b, g, r, 255))
        self.assertTrue(cli.login_form_visible(w.bgra_to_png(width, height, bytes(px))))
        self.assertFalse(cli.login_form_visible(w.bgra_to_png(width, height, bytes(width * height * 4))))

    def test_all_black(self):
        self.assertTrue(w.all_black(bytes(4 * 1000)))
        self.assertFalse(w.all_black(bytes((0, 0, 9, 255)) * 1000))


class Config(unittest.TestCase):
    def test_parse_env_only_simple_assignments(self):
        text = ("# 註解\n$env:GAME_DIR = 'D:\\Games\\Maple''s'\n"
                "$env:MAPLE_X='1'\nRemove-Item C:\\ -Recurse\n$env:BAD = \"$(evil)\"\n")
        self.assertEqual(w.parse_env(text), {'GAME_DIR': "D:\\Games\\Maple's", 'MAPLE_X': '1'})

    def test_env_file_instance(self):
        with patch.dict(os.environ, {'APPDATA': 'A', 'MAPLE_INSTANCE': '3'}, clear=False):
            os.environ.pop('MAPLE_ENV', None)
            self.assertEqual(w.env_file(), os.path.join('A', 'maplestory-tw', 'env-3.ps1'))

    def test_task_xml_roundtrip(self):
        cmd, args = 'C:\\Py "x"\\pythonw.exe', '"C:\\maple cask\\tools\\maple-login" keepalive'
        xml = w.task_xml(cmd, args, 10)
        self.assertIn('PT10M', xml)
        self.assertEqual(w.task_exec(xml), (cmd, args))
        self.assertIsNone(w.task_exec('<nope'))

    def test_browser_order(self):
        env = {'ProgramFiles': 'P', 'ProgramFiles(x86)': 'X', 'LOCALAPPDATA': 'L'}
        first = w.browser_candidates('brave', env)[0]
        self.assertEqual(first, os.path.join('P', 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'))
        self.assertTrue(w.browser_candidates(None, env)[-1].endswith('msedge.exe'))

    def test_hidden_args(self):
        args = w.browser_args('e.exe', 'prof', 11, 22, visible=False)
        self.assertIn('--remote-debugging-io-pipes=11,22', args)
        self.assertIn('--remote-debugging-pipe', args)
        self.assertFalse(any(a.startswith('--remote-debugging-port') for a in args))
        self.assertFalse(any('headless' in a or 'user-agent' in a for a in args))
        self.assertIn('--window-position=-32000,-32000', args)
        self.assertNotIn('--window-position=-32000,-32000', w.browser_args('e', 'p', 1, 2, visible=True))
        with patch.dict(os.environ, {'MAPLE_PASSKEY_WINDOW': 'visible'}):
            self.assertNotIn('--window-position=-32000,-32000', w.browser_args('e', 'p', 1, 2, visible=False))


class FakeBrowser(threading.Thread):
    """在 pipe 另一端扮 Chromium:收 NUL 分隔的 JSON,照 handler 回。"""

    def __init__(self, read_fd, write_fd, handler):
        super().__init__(daemon=True)
        self.read_fd, self.write_fd, self.handler = read_fd, write_fd, handler
        self.seen = []

    def run(self):
        buf = b''
        while True:
            try:
                chunk = os.read(self.read_fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b'\0' in buf:
                raw, buf = buf.split(b'\0', 1)
                m = json.loads(raw)
                self.seen.append(m)
                for out in self.handler(m):
                    os.write(self.write_fd, json.dumps(out).encode() + b'\0')


class WinPipe(unittest.TestCase):
    def pipe(self, handler, **kw):
        a_r, a_w = os.pipe()   # 我們 → 瀏覽器
        b_r, b_w = os.pipe()   # 瀏覽器 → 我們
        fake = FakeBrowser(a_r, b_w, handler)
        fake.start()
        self.addCleanup(lambda: [os.close(fd) for fd in (a_w, b_w) if self._safe_close(fd)])
        return w.Pipe(b_r, a_w, **kw), fake, b_w

    @staticmethod
    def _safe_close(fd):
        try:
            os.fstat(fd)
            return True
        except OSError:
            return False

    def test_result_and_events(self):
        events = []

        def handler(m):
            yield dict(method='WebAuthn.credentialAsserted', params=dict(credential=dict(signCount=4)))
            yield dict(id=m['id'], result=dict(ok=m['method']))

        cdp, fake, _ = self.pipe(handler)
        cdp.on_event = events.append
        self.assertEqual(cdp.call('Browser.getVersion'), dict(ok='Browser.getVersion'))
        self.assertEqual(events[0]['method'], 'WebAuthn.credentialAsserted')

    def test_timeout(self):
        cdp, _, _ = self.pipe(lambda m: [])
        with self.assertRaisesRegex(p.PasskeyError, '逾時'):
            cdp.call('Browser.getVersion', timeout=.05)

    def test_error(self):
        cdp, _, _ = self.pipe(lambda m: [dict(id=m['id'], error=dict(message='secret detail'))])
        with self.assertRaises(p.PasskeyError) as ctx:
            cdp.call('X')
        self.assertNotIn('secret', str(ctx.exception))

    def test_eof(self):
        cdp, _, b_w = self.pipe(lambda m: [])
        os.close(b_w)
        with self.assertRaisesRegex(p.PasskeyError, '已關閉'):
            cdp.call('X', timeout=2)
        with self.assertRaisesRegex(p.PasskeyError, '已關閉'):
            cdp.call('Y', timeout=2)

    def test_focus_emulation_before_webauthn(self):
        cdp, fake, _ = self.pipe(lambda m: [dict(id=m['id'], result={})], focus_emulation=True)
        cdp.call('WebAuthn.enable', dict(enableUI=False), 'S1')
        self.assertEqual([(m['method'], m.get('sessionId')) for m in fake.seen],
                         [('Emulation.setFocusEmulationEnabled', 'S1'), ('WebAuthn.enable', 'S1')])

    def test_no_focus_emulation_when_visible(self):
        cdp, fake, _ = self.pipe(lambda m: [dict(id=m['id'], result={})])
        cdp.call('WebAuthn.enable', dict(enableUI=False), 'S1')
        self.assertEqual([m['method'] for m in fake.seen], ['WebAuthn.enable'])


class Secret(unittest.TestCase):
    """Windows 版 secret() 的語意要跟 Linux 版一樣(lookup / store 讀回比對 / 格式驗證)。"""

    def setUp(self):
        self.store = {}
        stack = [patch.object(w, 'cred_read', side_effect=lambda: self.store.get('v')),
                 patch.object(w, 'cred_write', side_effect=lambda b: self.store.__setitem__('v', b)),
                 patch.object(p, 'keyring_available', side_effect=w.keyring_available),
                 patch.object(p, 'keyring_store_ready', side_effect=w.keyring_store_ready)]
        for s in stack:
            s.start()
            self.addCleanup(s.stop)

    def test_lookup_missing(self):
        self.assertIsNone(w.secret('lookup'))

    def test_store_and_lookup(self):
        w.secret('store', dict(CRED))
        self.assertEqual(w.secret('lookup'), CRED)

    def test_invalid_format(self):
        self.store['v'] = json.dumps(dict(CRED, rpId='evil.example')).encode()
        with self.assertRaisesRegex(p.PasskeyError, '格式無效'):
            w.secret('lookup')

    def test_readback_mismatch(self):
        with patch.object(w, 'cred_write'):   # 寫了但沒寫進去
            with self.assertRaisesRegex(p.PasskeyError, '驗證'):
                w.secret('store', dict(CRED))


class LoginWiring(unittest.TestCase):
    """Windows 的 maple-login 換掉的只有平台零件;流程函式還是同一份。"""

    def test_platform_seams_exist(self):
        for name in ('write_session_file', 'read_session_file', 'is_game_exe', 'session_path',
                     'mapletype_cmd', 'wine_ready', 'keepalive_ensure', 'keepalive_state'):
            self.assertTrue(callable(getattr(cli, name)), name)

    def test_session_roundtrip_linux_format(self):
        if WINDOWS:
            self.skipTest('Windows 走 DPAPI,另測')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.json')
            cli.write_session_file(path, {'a': 1})
            self.assertEqual(cli.read_session_file(path), {'a': 1})


@unittest.skipUnless(WINDOWS, '只在 Windows 跑')
class OnWindows(unittest.TestCase):
    def test_dpapi_roundtrip(self):
        blob = w.protect(b'cookie jar')
        self.assertNotIn(b'cookie', blob)
        self.assertEqual(w.unprotect(blob), b'cookie jar')

    def test_session_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'session.json')
            w.write_session_file(path, {'web_token': 'T', 'cookies': []})
            self.assertNotIn(b'web_token', Path(path).read_bytes())
            w.drop_if_rebooted(path)
            self.assertTrue(os.path.exists(path))
            self.assertEqual(w.read_session_file(path)['web_token'], 'T')

    def test_credential_manager_roundtrip(self):
        with patch.object(w, 'CRED_TARGET', 'maple-cask/test/' + str(os.getpid())):
            try:
                self.assertIsNone(w.cred_read())
                w.cred_write(b'{"x": 1}')
                self.assertEqual(w.cred_read(), b'{"x": 1}')
            finally:
                w.cred_delete()
            self.assertIsNone(w.cred_read())

    def test_lock_excludes_second_holder(self):
        with tempfile.TemporaryDirectory() as d:
            with p.CredentialLock(d):
                with self.assertRaises(p.PasskeyError):
                    with p.CredentialLock(d):
                        pass

    def test_processes_and_tcp(self):
        me = os.getpid()
        self.assertIn(me, w.process_ids())
        self.assertTrue(w.pid_alive(me))
        self.assertTrue(w.process_image(me).lower().endswith('.exe'))
        w.tcp_rows(w.AF_INET)   # 不丟例外就好

    def test_real_browser_over_pipe(self):
        """真的開 Edge / Chrome:pipe 通、虛擬 authenticator 掛得上、收完 job 裡一個不剩。不連網站。"""
        try:
            p.browser_executable()
        except p.PasskeyUnavailable:
            self.skipTest('沒有 Chromium 系瀏覽器')
        with tempfile.TemporaryDirectory() as runtime:
            with p.browser(runtime) as cdp:
                self.assertIn('product', cdp.call('Browser.getVersion'))
                pages = p.Pages(cdp)
                targets = pages.refresh()
                self.assertTrue(any(t['type'] == 'page' for t in targets))
                sid, auth = next(iter(pages.attached.values()))
                self.assertTrue(auth)
                self.assertEqual(cdp.call('WebAuthn.getCredentials', dict(authenticatorId=auth), sid)['credentials'], [])
            self.assertEqual([e for e in os.listdir(runtime) if e.startswith('passkey-')], [])


if __name__ == '__main__':
    unittest.main()
