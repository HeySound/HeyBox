"""Exercise the real playback generator without opening a host sound card."""
from contextlib import ExitStack
import unittest
from unittest.mock import patch

from heybox import audio


class IdleOutputTest(unittest.TestCase):
    def setUp(self):
        self.available = {"mic": {"input": 3}, "speaker": {"out": 1}}
        self.enterContext(patch.object(audio, "devices", return_value=self.available))
        self.clock = self.enterContext(patch.object(audio, "monotonic", return_value=0))
        self.driver = self.enterContext(patch.object(audio.ma, "PlaybackDevice"))
        self.mic = self.enterContext(patch.object(audio.ma, "CaptureDevice"))
        self.driver.return_value.__enter__.return_value.start.side_effect = self.start
        self.closed = self.driver.return_value.__exit__
        self.stack = self.enterContext(ExitStack())
        self.player = audio.Player(35)
        self.connect()

    def start(self, callback):
        self.callback = callback
        self.assertEqual(callback.send(480), bytes(1920))

    def connect(self, speaker="out"):
        audio.open_devices(self.stack, {"mic": "input", "speaker": speaker},
                           audio.Recorder(), self.player, on_demand=True)

    def drain(self):
        self.player.release_idle()
        self.clock.return_value += 0.31
        self.player.release_idle()

    def test_capture_alone_never_opens_output(self):
        self.mic.return_value.__enter__.return_value.start.assert_called_once()
        self.drain()
        self.driver.assert_not_called()
        self.assertTrue(self.player.output_released)

    def test_prompt_tail_and_second_prompt_share_then_release(self):
        for _ in range(2):
            self.player.start_prompt(audio.Player.decode(audio.cue()))
            self.drain()
            self.assertFalse(self.player.output_released)
            self.assertTrue(any(self.callback.send(480)))
            for _ in range(12):
                self.callback.send(480)
            self.assertTrue(self.player.done.is_set())
            self.player.release_idle()
            self.clock.return_value += 0.12
            self.player.release_idle()
            self.closed.assert_not_called()
        self.drain()
        self.assertTrue(self.player.output_released)
        self.driver.assert_called_once()
        self.closed.assert_called_once()
        self.mic.return_value.__exit__.assert_not_called()

    def test_pause_releases_and_resume_preserves_exact_position(self):
        ref = audio.Player(35)
        ref.play(audio.cue())
        blocks = ref.playback()
        next(blocks)
        self.player.play(audio.cue())
        self.assertEqual(self.callback.send(480), blocks.send(480))
        self.player.duck = True
        self.drain()
        self.closed.assert_not_called()
        self.player.duck = False
        self.player.paused = True
        self.drain()
        self.closed.assert_called_once()
        self.driver.side_effect = audio.ma.MiniaudioError("private driver detail")
        with self.assertRaisesRegex(audio.AudioError, "音箱被占用") as caught:
            self.player.resume()
        self.assertNotIn("private", str(caught.exception))
        self.assertTrue(self.player.paused)
        self.driver.side_effect = None
        self.player.resume()
        self.assertEqual(self.callback.send(480), blocks.send(480))
        self.player.stop()
        self.drain()
        self.assertEqual(self.closed.call_count, 2)

    def test_unplug_never_redirects_and_replug_uses_fresh_device(self):
        self.available["speaker"].clear()
        with self.assertRaisesRegex(audio.AudioError, "找不到"):
            self.player.play(audio.cue())
        self.driver.assert_not_called()
        self.assertIsNone(self.player.song)
        self.available["speaker"]["out"] = 42
        self.player.play(audio.cue())
        self.assertEqual(self.driver.call_args.kwargs["device_id"], 42)
        self.stack.close()
        self.closed.assert_called_once()

    def test_driver_timeout_rolls_back_then_retries(self):
        with patch.object(audio.threading, "Event") as ready:
            ready.return_value.wait.return_value = False
            with self.assertRaisesRegex(audio.AudioError, "没有请求"):
                self.player.start_prompt(object())
        self.closed.assert_called_once()
        self.assertTrue(self.player.output_released)
        self.assertIsNone(self.player.prompt)
        self.player.play(audio.cue())
        self.assertTrue(any(self.callback.send(480)))

    def test_switch_only_opens_new_route_for_playing_music(self):
        self.stack.close()
        self.connect("")
        self.driver.assert_not_called()
        self.player.play(audio.cue())
        self.assertIsNone(self.driver.call_args.kwargs["device_id"])
        self.player.duck = True
        self.stack.close()
        self.connect("out")
        self.assertEqual(self.driver.call_count, 2)
        self.assertEqual(self.driver.call_args.kwargs["device_id"], 1)
        self.player.paused = True
        self.stack.close()
        self.connect("")
        self.assertTrue(self.player.output_released)
        self.assertEqual(self.driver.call_count, 2)
