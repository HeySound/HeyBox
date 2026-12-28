"""Exercise the worker control protocol over anonymous pipes without launching audio."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import select
import subprocess
import unittest
from unittest.mock import Mock, patch

from heybox.server import PanelError, Worker


class WorkerPipeTest(unittest.TestCase):
    def setUp(self):
        self.worker = Worker()
        # Two stdout readers may overlap while an old worker drains after stop.
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=3))
        self.addCleanup(self.worker.applied.set)  # Unblock a waiter even on test failure.

    def child(self):
        child = Mock()
        child.poll.return_value = None
        read, write = os.pipe()
        child.commands = self.enterContext(os.fdopen(read, "rb", buffering=0))
        child.stdin = self.enterContext(os.fdopen(write, "wb"))
        read, write = os.pipe()
        child.stdout = self.enterContext(os.fdopen(read, "rb"))
        child.reports = self.enterContext(os.fdopen(write, "wb", buffering=0))
        self.worker.process = child
        child.reader = self.pool.submit(self.worker._watch, child)
        self.addCleanup(child.reader.result, timeout=2)
        self.addCleanup(child.reports.close)
        return child

    def begin_reload(self, child):
        change = self.pool.submit(self.worker.reload)
        self.assertTrue(select.select([child.commands], [], [], 2)[0])
        self.assertEqual(child.commands.read(64), b"reload\n")
        self.assertFalse(change.done())
        return change

    def test_only_boolean_ack_completes_each_request(self):
        child = self.child()
        change = self.begin_reload(child)
        child.reports.write(
            b'not json\n{"applied":0}\n{"applied":false,"extra":true}\n'
            b'{"state":"ready","detail":""}\n{"applied":true}\n'
        )
        change.result(timeout=2)
        self.assertEqual(self.worker.status()["state"], "ready")
        change = self.begin_reload(child)
        child.reports.write(b'{"applied":"true"}\n{"applied":false}\n')
        with self.assertRaises(PanelError):
            change.result(timeout=2)
        self.assertTrue(self.worker.status()["running"])
        self.assertIsNone(self.worker.pending)
        retry = self.begin_reload(child)
        child.reports.write(b'{"applied":true}\n')
        retry.result(timeout=2)

    def test_alsa_start_timeout_kills_only_blocked_worker(self):
        child = self.child()
        self.worker.start_timer = Mock()
        self.worker._start_expired(Mock())
        self.assertTrue(self.worker.status()["running"])
        self.worker._start_expired(child)
        self.assertFalse(self.worker.status()["running"])
        self.assertTrue(child.stdin.closed)
        self.assertIn("超时", self.worker.status()["detail"])

    def test_start_timeout_disarmed_by_ready_message(self):
        child = self.child()
        timer = self.worker.start_timer = Mock()
        change = self.begin_reload(child)
        child.reports.write(b'{"state":"ready","detail":""}\n{"applied":true}\n')
        change.result(timeout=2)
        timer.cancel.assert_called_once()
        self.worker._start_expired(child)
        self.assertTrue(self.worker.status()["running"])

    def test_eof_rejects_pending_change(self):
        child = self.child()
        change = self.begin_reload(child)
        child.reports.close()
        child.reader.result(timeout=2)
        with self.assertRaises(PanelError):
            change.result(timeout=2)
        self.assertFalse(self.worker.status()["running"])
        self.assertIsNone(self.worker.pending)
        self.assertTrue(child.stdin.closed)

    def test_stop_releases_waiter_before_eof_and_old_ack_is_ignored(self):
        old = self.child()
        pending = self.begin_reload(old)
        self.worker.stop()
        with self.assertRaises(PanelError):
            pending.result(timeout=2)
        self.assertTrue(old.stdin.closed)
        current = self.child()
        change = self.begin_reload(current)
        before = self.worker.status()
        old.reports.write(b'{"applied":true}\n{"state":"obsolete","detail":""}\n')
        old.reports.close()
        old.reader.result(timeout=2)
        self.assertFalse(self.worker.applied.is_set())
        self.assertIs(self.worker.pending, current)
        self.assertEqual(self.worker.status(), before)
        current.reports.write(b'{"applied":true}\n')
        change.result(timeout=2)

    def test_timeout_stops_worker_and_reaps_unresponsive_child(self):
        child = self.child()
        child.wait.side_effect = [subprocess.TimeoutExpired("stub", 2), 0, 0]
        with patch.object(self.worker.applied, "wait", return_value=False) as wait:
            with self.assertRaises(PanelError):
                self.worker.reload()
        wait.assert_called_once()
        self.assertTrue(child.stdin.closed)
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_count, 2)
        self.assertFalse(self.worker.status()["running"])
        self.assertIsNone(self.worker.pending)

    def test_failed_flush_and_close_still_reap_child(self):
        child = self.child()
        # The buffered writer retries a failed flush during close.
        child.commands.close()
        with self.assertRaises(PanelError):
            self.worker.reload()
        self.assertTrue(child.stdin.closed)
        child.wait.assert_called_once()
        self.assertFalse(self.worker.status()["running"])
        self.assertIsNone(self.worker.pending)

    def test_watcher_retains_startup_failure_even_when_close_fails(self):
        child = self.child()
        child.stdin.write(b"unflushed")
        child.commands.close()
        child.reports.write('{"state":"未启动","detail":"设备不可用"}\n'.encode())
        child.reports.close()
        child.reader.result(timeout=2)
        self.assertIsNone(self.worker.process)
        self.assertTrue(child.stdin.closed)
        self.assertEqual(self.worker.status()["detail"], "设备不可用")

    def test_no_live_child_never_waits(self):
        with patch.object(self.worker.applied, "wait") as wait:
            with self.assertRaises(PanelError):
                self.worker.reload()
            child = self.child()
            child.poll.return_value = 1
            with self.assertRaises(PanelError):
                self.worker.reload()
            wait.assert_not_called()

    def test_bounded_anonymous_turns_drop_sensitive_fields_and_expire_on_stop(self):
        child = self.child()
        turn = dict(route="随机点歌", result="已处理", prefix_ms=280,
                    capture_ms=1200, finish_ms=30, total_ms=1600)
        event = '{"state":"正在聆听","detail":""}\n'.encode()
        report = json.dumps({"turn": turn}).encode() + b"\n"
        invalid = json.dumps({"turn": dict(turn, text="private")}).encode() + b"\n"
        change = self.begin_reload(child)
        child.reports.write((event + report) * 13 + invalid + b'{"applied":true}\n')
        change.result(timeout=2)
        self.assertEqual(self.worker.status()["turns"],
                         [dict(turn, number=i) for i in range(13, 1, -1)])
        self.worker.stop()
        self.assertEqual(self.worker.status()["turns"], [])
        self.child()
        child.reports.write(event + report)
        child.reports.close()
        child.reader.result(timeout=2)
        self.assertEqual(self.worker.status()["turns"], [])

    def test_wake_count_survives_short_turns_but_not_stop_or_stale_child(self):
        child = self.child()
        event = '{"state":"请在提示音后说话","detail":""}\n'.encode()
        change = self.begin_reload(child)
        child.reports.write(event + '{"state":"正在提醒","detail":""}\n'.encode() + event +
                            '{"state":"等待唤醒","detail":""}\n{"applied":true}\n'.encode())
        change.result(timeout=2)
        self.assertEqual(self.worker.status()["wake_count"], 2)
        self.worker.stop()
        self.assertEqual(self.worker.status()["wake_count"], 0)
        self.child()
        child.reports.write(event)
        child.reports.close()
        child.reader.result(timeout=2)
        self.assertEqual(self.worker.status()["wake_count"], 0)
