"""Live settings over the private panel socket, with no actual audio process."""
from concurrent.futures import ThreadPoolExecutor
import os
import stat
import threading
import unittest
from unittest.mock import patch

from heybox import server, settings
from tests import test_panel


class LivePanelTest(unittest.TestCase):
    # Share the socket fixture and its secret-leak assertions, not its test cases.
    request = test_panel.PanelTest.request

    def setUp(self):
        test_panel.PanelTest.setUp(self)
        self.reload = self.enterContext(patch.object(self.worker, "reload", autospec=True))

    def start(self):
        self.assertTrue(self.request("/start", payload={})["running"])
        return self.request("/settings")

    def assert_still_running(self):
        self.assertTrue(self.request("/state")["running"])
        self.spawn.assert_called_once()
        self.spawn.return_value.stdin.close.assert_not_called()

    def test_revision_and_legacy_save_while_stopped(self):
        original = self.request("/settings")
        self.assertIsInstance(original["revision"], str)
        self.assertTrue(original["revision"])
        self.assertEqual(self.request("/state")["revision"], original["revision"])
        saved = self.request("/save", payload={"volume": 24})
        self.assertNotEqual(saved["revision"], original["revision"])
        self.assertEqual(self.request("/settings"), saved)
        self.assertEqual(self.request("/state")["revision"], saved["revision"])
        self.assertNotIn("revision", saved["settings"])
        self.assertEqual(set(saved["settings"]), settings.DEFAULTS.keys() - settings.SECRETS)
        self.assertEqual(saved["words"], settings.WORDS)
        stale = self.request("/save", 400, {"revision": original["revision"], "volume": 25})
        self.assertTrue(stale["error"])
        self.assertEqual(self.request("/settings"), saved)
        self.reload.assert_not_called()
        self.spawn.assert_not_called()

    def test_running_requires_current_revision_and_valid_changes(self):
        original = self.start()
        for changes in ({"volume": 23}, {"autorun": True}, {"revision": None, "volume": 22},
                        {"revision": "private-marker", "agent_key": "private-marker"},
                        {"revision": original["revision"], "volume": 0}):
            with self.subTest(fields=list(changes)):
                self.assertTrue(self.request("/save", 400, changes)["error"])
        self.assertEqual(self.request("/settings"), original)
        self.assertFalse(settings.path().exists())
        self.reload.assert_not_called()
        self.assert_still_running()

    def test_unchanged_and_autorun_only_do_not_reload(self):
        self.request("/save", payload={"volume": 26})
        current = self.start()
        form = {**current["settings"], "revision": current["revision"]}
        with patch.object(settings, "save", wraps=settings.save) as write:
            self.assertEqual(self.request("/save", payload=form), current)
            write.assert_not_called()
        updated = self.request("/save", payload={**form, "autorun": True})
        self.assertTrue(settings.load()["autorun"])
        self.assertNotEqual(updated["revision"], current["revision"])
        self.assertEqual(self.request("/state")["revision"], updated["revision"])
        self.reload.assert_not_called()
        self.assert_still_running()

    def test_wait_for_worker_and_reject_a_second_editor(self):
        first = self.start()
        second = self.request("/settings")
        entered, release = threading.Event(), threading.Event()

        def acknowledge():
            entered.set()
            if not release.wait(1):
                raise server.PanelError("等待确认超时")

        self.reload.side_effect = acknowledge
        with ThreadPoolExecutor(max_workers=2) as pool:
            update = pool.submit(self.request, "/save", 200, {
                "revision": first["revision"], "volume": 51, "wake": [first["words"][0]],
            })
            try:
                self.assertTrue(entered.wait(1))
                self.assertFalse(update.done())
                self.assertEqual(self.request("/settings"), first)
                self.assertEqual(self.request("/state")["revision"], first["revision"])
                self.assertEqual(settings.load(candidate=True)["volume"], 51)
                self.assertEqual(stat.S_IMODE(settings.pending_path().stat().st_mode), 0o600)
                stale = pool.submit(self.request, "/save", 400, {
                    "revision": second["revision"], "volume": 63,
                })
            finally:
                release.set()
            saved = update.result()
            self.assertTrue(stale.result()["error"])
        self.assertNotEqual(first["revision"], saved["revision"])
        self.assertEqual(saved, self.request("/settings"))
        self.assertEqual(saved["revision"], self.request("/state")["revision"])
        self.assertEqual(settings.load()["volume"], 51)
        self.assertEqual(settings.load()["wake"], [first["words"][0]])
        self.assertFalse(settings.pending_path().exists())
        self.reload.assert_called_once_with()
        self.assert_still_running()

    def test_live_secret_change_is_private_and_invalidates_old_revision(self):
        self.request("/save", payload={**test_panel.CREDS, "music_username": "listener"})
        original = self.start()
        saved = self.request("/save", payload={
            "revision": original["revision"], "chat_key": "private-marker",
        })
        self.assertEqual(saved["settings"], original["settings"])
        self.assertEqual(set(saved["saved"]), settings.SECRETS)
        self.assertNotEqual(saved["revision"], original["revision"])
        self.assertEqual(settings.load()["chat_key"], "private-marker")
        self.request("/save", 400, {"revision": original["revision"], "chat_key": ""})
        self.assertEqual(self.request("/settings"), saved)
        self.assertEqual(self.request("/state")["revision"], saved["revision"])
        self.reload.assert_called_once_with()
        self.assert_still_running()

    def test_rejected_reload_restores_bytes_and_secrets(self):
        self.request("/save", payload={**test_panel.CREDS, "music_username": "listener"})
        original = self.start()
        before = settings.path().read_bytes()
        self.reload.side_effect = server.PanelError("设备无法使用")
        failure = self.request("/save", 400, {
            "revision": original["revision"], "mic": "new microphone",
            "chat_url": "https://example.org/v1", "music_password": "private-marker",
        })
        self.assertTrue(failure["error"])
        self.assertEqual(settings.path().read_bytes(), before)
        self.assertFalse(settings.pending_path().exists())
        self.assertEqual(self.request("/settings"), original)
        self.assertEqual(self.request("/state")["revision"], original["revision"])
        self.reload.assert_called_once_with()
        self.assert_still_running()

    def test_first_rejected_reload_keeps_configuration_absent(self):
        original = self.start()
        self.assertFalse(settings.path().exists())
        self.reload.side_effect = server.PanelError("配置未应用")
        self.request("/save", 400, {"revision": original["revision"], "volume": 56})
        self.assertFalse(settings.path().exists())
        self.assertFalse(settings.pending_path().exists())
        self.assertEqual(self.request("/settings"), original)
        self.reload.assert_called_once_with()
        self.assert_still_running()

    def test_commit_failure_after_ack_stops_uncommitted_worker(self):
        self.request("/save", payload={"volume": 27})
        original = self.start()
        replace = os.replace

        def reject_commit(source, destination):
            if source == settings.pending_path():
                raise OSError("private-marker")
            return replace(source, destination)

        with patch.object(os, "replace", side_effect=reject_commit):
            error = self.request("/save", 400, {
                "revision": original["revision"], "chat_key": "private-marker",
            })
        self.assertTrue(error["error"])
        self.reload.assert_called_once_with()
        self.assertFalse(self.request("/state")["running"])
        self.spawn.return_value.stdin.close.assert_called_once()
        self.assertEqual(self.request("/settings"), original)
        self.assertFalse(settings.pending_path().exists())
