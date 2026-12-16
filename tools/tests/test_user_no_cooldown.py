"""User commands ignore legacy quota; temporary files and fake services only."""
import contextlib
import json
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from test_passkey import cli, p, CRED
import test_passkey_flow as flow


class ClickDrivenCDP(flow.FakeCDP):
    """First normal input has no effect; second release navigates to RP."""
    def __init__(self):
        super().__init__([], assertion=True)
        self.host = 'login.beanfun.com'
        self.releases = 0

    def call(self, method, params=None, sid=None):
        result = super().call(method, params, sid)
        if method == 'Input.dispatchMouseEvent' and params['type'] == 'mouseReleased':
            self.releases += 1
            if self.releases == 2:
                self.host = p.RP
        if method == 'Runtime.evaluate' and params['expression'] == p.CLICK_PASS:
            self.host = 'tw.beanfun.com'
        return result


class UserNoCooldownTests(unittest.TestCase):
    def legacy(self, dirty=False):
        return dict(count=3, last=time.time(), dirty=dirty)

    def test_count3_second_pointer_confirms_navigation_without_wait(self):
        helper = flow.FlowTests()
        for _ in range(4):  # independent user commands, not an AI remote budget
            cdp = ClickDrivenCDP()
            result, records = helper.run_flow(cdp, timeout=10, initial_state=self.legacy())
            self.assertIsInstance(result, tuple)
            self.assertEqual(cdp.releases, 2)
            self.assertTrue(any(r.get('navigation_confirmed') for r in records))
            self.assertEqual(records[-1], dict(assertions=1))
            self.assertEqual(helper.store_calls, 1)
            self.assertTrue(all(delay <= .3 for delay in helper.sleep_calls))

    def test_qr_count3_and_dirty_do_not_reject_or_sleep(self):
        with tempfile.TemporaryDirectory() as d:
            state = self.legacy(dirty=True)
            path = Path(d, 'passkey-state.json'); path.write_text(json.dumps(state))
            with patch.object(cli, 'config_dir', return_value=d), patch.object(cli, '_qr_login', return_value='qr') as qr, patch.object(p.time, 'sleep') as sleep:
                for _ in range(4):
                    self.assertEqual(cli.qr_login(10), 'qr')
                self.assertEqual(qr.call_count, 4); sleep.assert_not_called()
            self.assertEqual(json.loads(path.read_text()), state)

    def test_setup_count3_reaches_navigation_and_leaves_legacy_file(self):
        with tempfile.TemporaryDirectory() as d:
            state = self.legacy(dirty=True)
            path = Path(d, 'passkey-state.json'); path.write_text(json.dumps(state))
            pages = Mock(); pages.refresh.return_value = [dict(type='page', targetId='t')]
            pages.attached = {'t': ('s', 'a')}; pages.credentials.return_value = [CRED.copy()]
            cdp = Mock()
            with patch.object(p, 'keyring_store_ready'), patch.object(p, 'secret', side_effect=[None, None]), patch.object(p, 'Pages', return_value=pages), patch.object(p, 'browser', return_value=contextlib.nullcontext(cdp)), patch.object(p.time, 'sleep') as sleep, patch('builtins.print'):
                p.setup(Mock(PORTAL_BASE='https://invalid/'), d, '/unused')
                sleep.assert_not_called()
            self.assertTrue(any(c.args[0] == 'Page.navigate' for c in cdp.call.call_args_list))
            self.assertEqual(json.loads(path.read_text()), state)

    def test_legacy_state_file_never_blocks(self):
        # 第一筆是 2026-12-16 實際把人鎖在外面的檔案。
        for text in ('{"count": 3, "last": 1790871581.9077392, "dirty": true}', '{}', '[]', 'null', '{broken'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                Path(d, 'passkey-state.json').write_text(text)
                with patch.object(p, 'secret', return_value=CRED.copy()), patch.object(p, 'browser', side_effect=p.PasskeyError('reached browser')):
                    with self.assertRaisesRegex(p.PasskeyError, 'reached browser'):
                        p.login(Mock(), d, '/unused', diagnostic=lambda record: None)
                with patch.object(cli, 'config_dir', return_value=d), patch.object(cli, '_qr_login', return_value='qr'):
                    self.assertEqual(cli.qr_login(10), 'qr')

    def test_every_run_can_retry_and_never_reuses_a_count(self):
        # 不管上一次怎麼結束(逾時、Ctrl-C、瀏覽器死掉),下一次都能登入,而且計數一定更大。
        keyring = CRED.copy()
        def secret(action, value=None):
            if action == 'store': keyring.update(value)
            else: return keyring.copy()
        seen = [CRED['signCount']]
        class Counting(flow.FakeCDP):
            def call(self, method, params=None, sid=None):
                if method == 'WebAuthn.addCredential':
                    start = params['credential']['signCount']
                    assert start > seen[-1], (start, seen)
                    seen.append(start + 2)  # 最多點兩次 Passkey
                result = super().call(method, params, sid)
                if method == 'Runtime.evaluate' and params['expression'] == p.CLICK_PASS and self.end:
                    raise self.end
                return result
        with tempfile.TemporaryDirectory() as d, patch.object(p, 'secret', side_effect=secret), patch.object(p.time, 'sleep'):
            for end in (KeyboardInterrupt(), p.PasskeyError('瀏覽器 pipe 已關閉'), None):
                hosts = ['other', 'login.beanfun.com', p.RP] + ([] if end else ['tw.beanfun.com'])
                cdp = Counting(hosts); cdp.end = end
                api = Mock(PORTAL_BASE='https://tw.beanfun.com/')
                with patch.object(p, 'browser', return_value=contextlib.nullcontext(cdp)):
                    run = lambda: p.login(api, d, '/unused', timeout=5, diagnostic=lambda record: None)
                    if end:
                        with self.assertRaises(type(end)): run()
                    else:
                        self.assertEqual(len(run()), 3)
        self.assertEqual(len(seen), 4)

    def test_held_credential_lock_still_rejects_qr(self):
        # Existing subprocess lock test verifies cross-process flock; this checks
        # the QR callsite cannot run its service while the same lock is held.
        with tempfile.TemporaryDirectory() as d, p.Gate(d):
            with patch.object(cli, 'config_dir', return_value=d), patch.object(cli, '_qr_login') as qr:
                with self.assertRaisesRegex(p.PasskeyError, '正在使用憑證'):
                    cli.qr_login(10)
                qr.assert_not_called()
