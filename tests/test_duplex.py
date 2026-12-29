"""Exercise streaming and barge-in with a real PCM callback, no hardware or providers."""
from contextlib import ExitStack
import socket
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

import numpy as np

from heybox import assistant, audio, duplex, settings


SILENCE = bytes(audio.FRAME * 2)


def packet(value, count=4800):
    return audio.wav(np.full(count, value, dtype="<i2").tobytes(), audio.OUTPUT_RATE)


class PromptTest(unittest.TestCase):
    def test_cross_packet_reads_and_silence_during_underrun(self):
        stream = duplex.PromptStream(Event())
        self.assertEqual(stream.send(10), b"")
        stream.write(packet(200, 450))
        stream.write(packet(-200, 550))
        stream.finish()
        first = np.frombuffer(stream.send(960), dtype="<i2")
        np.testing.assert_array_equal(first[:900], 200)
        np.testing.assert_array_equal(first[900:], -200)
        self.assertEqual(len(stream.send(960)), 40 * 4)
        with self.assertRaises(StopIteration):
            stream.send(960)

    def test_cancel_releases_backpressure_and_drops_queued_samples(self):
        cancel = Event()
        stream = duplex.PromptStream(cancel)
        thread = Thread(target=stream.write, args=(packet(10, 96000),))
        thread.start()
        try:
            deadline = monotonic() + 2
            while not stream._blocks.full() and monotonic() < deadline:
                sleep(0.001)
            self.assertTrue(stream._blocks.full())
            self.assertTrue(thread.is_alive())
        finally:
            cancel.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        with self.assertRaises(StopIteration):
            stream.send(960)

    def test_wake_words_reasoning_and_fenced_code_stay_out_of_speech(self):
        fragments = ["<think>隐私。", "</think>你好，", "小飞！", "第一句。", "```算法。", "代码。```",
                     "小飞 小飞。", "最后一句"]
        lines = list(duplex._sentences(fragments, settings.WORDS))
        self.assertEqual(lines, ["第一句。", "最后一句"])
        split = duplex._sentences(["你好。", "小飞，请回答。"], settings.WORDS)
        self.assertEqual(list(split), ["你好。", "请回答。"])
        self.assertEqual(list(duplex._sentences("你好小星。", ["你好小星"])), [])

    def test_ready_sentences_share_a_synthesis_request(self):
        for answer in ("第一句。第二句。", ["第一句。第二句。"]):
            self.assertEqual(list(duplex._sentences(answer, [])), ["第一句。第二句。"])


class DuplexTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(duplex, "sleep"))
        self.models = self.enterContext(patch.object(settings, "models")).return_value
        self.player = audio.Player(100)
        self.output = self.player.playback()
        next(self.output)
        self.enterContext(patch.object(self.player.done, "wait", side_effect=self.drain_cue))
        self.status = Mock()
        config = dict(settings.DEFAULTS, dialog="model")
        self.box = assistant.Assistant(config, self.player, self.status)
        self.recorder = Mock()
        self.recorder.speech_frames.side_effect = lambda: iter([SILENCE] * 10)
        self.recorder.frame.side_effect = self.pump
        self.wake = Mock(words=frozenset(settings.WORDS))
        self.wake.feed.return_value = False
        self.turn = duplex.DuplexTurn(self.box, self.recorder, self.wake)
        self.blocks = []
        self.questions = iter(["什么是声波？"])
        self.tokens = []
        self.models.transcribe_stream.side_effect = self.transcribe
        self.models.reply_stream.return_value = ["第一句。"]
        self.models.speak_stream.side_effect = lambda text, *, cancel: [packet(100)]

    def transcribe(self, frames, *, cancel):
        self.tokens.append(cancel)
        list(frames)
        return next(self.questions)

    def drain_cue(self, timeout):
        for _ in range(16):
            self.output.send(960)
            if self.player.done.is_set():
                return True
        return False

    def pump(self):
        if len(self.blocks) > 2000:
            raise RuntimeError("test clock stalled")
        self.blocks.append(np.frombuffer(self.output.send(960), dtype="<i2"))
        sleep(0.001)  # Let the producer advance between simulated 20 ms device callbacks.
        return SILENCE

    def test_live_asr_and_sentence_playback_before_end_of_response(self):
        heard = Event()

        def capture():
            yield SILENCE
            self.assertTrue(heard.wait(2))
            yield SILENCE

        def asr(frames, *, cancel):
            self.assertEqual(next(frames), SILENCE)
            heard.set()
            self.assertEqual(list(frames), [SILENCE])
            return "什么是声波？"

        def answer():
            yield "第一"
            yield "句。"
            self.assertTrue(playing.wait(2))
            yield "第二句"

        playing = Event()
        self.recorder.speech_frames.side_effect = capture
        self.models.transcribe_stream.side_effect = asr
        self.models.reply_stream.return_value = answer()
        self.wake.feed.side_effect = lambda frame: playing.set() if self.blocks[-1].any() else False
        self.assertEqual(self.turn.run(), "")
        self.assertTrue(playing.is_set())
        self.assertEqual([c.args[0] for c in self.models.speak_stream.call_args_list], ["第一句。", "第二句"])
        self.assertNotIn("声波", str(self.status.call_args_list))

    def test_new_keyword_unblocks_music_before_processing_the_next_turn(self):
        # Keep the receiving end blocked, just like a NAS waiting for a slow
        # OpenSubsonic response. No polling of the cancellation flag in recv().
        for stage in ("list", "stream"):
            with self.subTest(stage=stage), ExitStack() as sockets:
                left, right = socket.socketpair()
                sockets.enter_context(left)
                sockets.enter_context(right)
                left.settimeout(1.5)
                reading, closed = Event(), Event()

                def blocked(*args, cancel):
                    cancel.attach(left)
                    try:
                        reading.set()
                        if left.recv(1) == b"":
                            closed.set()
                        cancel.check()
                    finally:
                        cancel.release()

                def interrupt(_):
                    if reading.is_set():
                        reading.clear()
                        return True
                    return False

                music = self.box.harness.music = Mock()
                music.random_songs.return_value = ["track"]
                operation = music.random_songs if stage == "list" else music.download
                operation.side_effect = blocked
                self.questions = iter(["播放音乐", "现在几点"])
                self.wake.feed.side_effect = interrupt
                self.assertEqual(self.turn.run(), "")
                operation.assert_called_once()
                self.assertTrue(closed.is_set())
                self.assertIsNone(self.player.song)
                self.assertIn("现在是", self.models.speak_stream.call_args.args[0])
                self.models.reply_stream.assert_not_called()

    def test_keyword_discards_queued_speech_without_moving_music(self):
        self.player.play(packet(500))
        song = self.player.song
        self.questions = iter(["什么是声波？", "什么是电波？"])
        self.models.reply_stream.side_effect = [["第一句。"], ["第二句。"]]
        self.models.speak_stream.side_effect = [[packet(100, 24000)], [packet(-100)]]
        interrupted = []

        def keyword(frame):
            if not interrupted and self.blocks[-1].any():
                interrupted.append(len(self.blocks))
                return True
            return False

        self.wake.feed.side_effect = keyword
        self.assertEqual(self.turn.run(), "")
        self.assertEqual([token.is_set() for token in self.tokens], [True, False])
        remaining = np.concatenate(self.blocks[interrupted[0]:])
        self.assertFalse((remaining > 0).any())
        self.assertTrue((remaining < 0).any())
        self.assertIs(self.player.song, song)
        self.assertFalse(self.player.duck)
        self.assertIsNone(self.player.prompt)
        self.assertTrue(np.frombuffer(self.output.send(960), dtype="<i2").any())

    def test_only_latest_command_waits_behind_cancelled_inference(self):
        self.player.play(packet(500))
        self.questions = iter(["什么是声波？", "暂停音乐"])
        started, release = Event(), Event()

        def slow_reply(text, *, cancel):
            started.set()
            if release.wait(2):
                yield "这句不能播放。"

        def capture():
            if self.recorder.speech_frames.call_count == 3:
                release.set()
            yield SILENCE

        self.recorder.speech_frames.side_effect = capture
        self.models.reply_stream.side_effect = slow_reply
        self.wake.feed.side_effect = lambda frame: started.is_set() and not release.is_set()
        self.assertEqual(self.turn.run(), "")
        self.assertEqual(self.recorder.speech_frames.call_count, 3)
        self.assertEqual([token.is_set() for token in self.tokens], [True, False])
        self.models.speak_stream.assert_not_called()
        self.assertTrue(self.player.paused)
        self.assertFalse(self.player.duck)

    def test_interrupt_synthesis_of_reminder_with_local_action(self):
        self.questions = iter(["音乐静音"])
        started, stopped = Event(), Event()

        def speak(text, *, cancel):
            started.set()
            if cancel.wait(2):
                stopped.set()
            yield packet(100)

        self.models.speak_stream.side_effect = speak
        self.wake.feed.side_effect = lambda frame: started.is_set() and not self.recorder.speech_frames.called
        self.assertEqual(self.turn.run("时间到了。"), "")
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.player.music_level(), "已静音")
        self.models.reply_stream.assert_not_called()
        self.models.transcribe_stream.assert_called_once()
        self.assertFalse(np.concatenate(self.blocks).any())

    def test_silence_and_unknown_provider_failure(self):
        self.recorder.speech_frames.side_effect = lambda: iter(())
        self.assertIn("没听清", self.turn.run())
        self.models.transcribe_stream.assert_not_called()
        self.recorder.speech_frames.side_effect = lambda: iter([SILENCE])
        self.models.reply_stream.side_effect = RuntimeError("upstream secret")
        self.assertEqual(self.turn.run(), "语音处理异常，请重新唤醒")
        self.assertNotIn("secret", str(self.status.call_args_list))
        self.assertTrue(self.tokens[0].is_set())
        self.models.speak_stream.assert_not_called()
        self.assertFalse(self.player.duck)

    def test_turn_stats_separate_failed_recognition_from_bridge_failure(self):
        self.recorder.prefix_ms = 260
        self.questions = iter(["", "播放音乐"])
        self.box.harness.music = Mock()
        self.box.harness.music.random_songs.side_effect = duplex.MusicError("音桥超时")
        self.assertIn("没有识别到指令", self.turn.run())
        self.assertIn("音桥超时", self.turn.run())
        reports = [call.args[1] for call in self.status.call_args_list if call.args[0] == "本轮统计"]
        self.assertEqual([(r["route"], r["result"]) for r in reports],
                         [("待识别", "识别未完成"), ("随机点歌", "音乐处理失败")])
        self.assertNotIn("播放音乐", str(reports))
        self.assertNotIn("音桥超时", str(reports))
        self.models.reply_stream.assert_not_called()
        read = self.box.harness.music.random_songs
        read.assert_called_once()
        with self.assertRaisesRegex(duplex.MusicError, "取消"):
            read.call_args.kwargs["cancel"].check()


class LiveDuplexTest(unittest.TestCase):
    def test_echo_receives_final_output_and_can_be_detached_without_reopening(self):
        config = dict(settings.DEFAULTS, duplex=True, aec=True, volume=50)
        filtered = b"\x01\x00" * audio.FRAME
        echo = Mock(active=True)
        echo.process.return_value = filtered
        with patch("heybox.echo.EchoCanceller", return_value=echo), patch.object(assistant, "Wake"), \
                patch.object(assistant, "open_devices") as devices, ExitStack() as stack:
            session = assistant.LiveAudio(config, Mock(), stack)
            session.recorder.q.put(SILENCE)
            self.assertEqual(session.recorder.frame(), filtered)
            echo.process.assert_called_once_with(SILENCE)
            session.player.play(packet(500))
            output = session.player.playback()
            next(output)
            rendered = output.send(960)
            np.testing.assert_array_equal(np.frombuffer(rendered, dtype="<i2"), 250)
            echo.render.assert_called_once_with(rendered)
            with patch.object(settings, "load", return_value=dict(config, aec=False)):
                self.assertTrue(session.reload())
            self.assertIsNone(session.player.echo)
            self.assertIsNone(session.recorder.echo)
            devices.assert_called_once()
            with patch.object(assistant, "DuplexTurn") as turn:
                session.converse("时间到了。")
                turn.return_value.run.assert_called_once_with("时间到了。")
        echo.close.assert_called_once()
