"""Worker reload protocol and transactional device switches without opening hardware."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from queue import SimpleQueue
import select
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

from heybox import __main__ as worker
from heybox import assistant, audio, settings
from heybox.volume import parse_volume


class WorkerPipeTest(unittest.TestCase):
    def test_actual_pipe_accepts_multiple_lines_before_eof(self):
        # Test just the worker's pipe reader. No audio device or worker startup.
        code = """
from heybox.__main__ import watch_parent
class Commands:
    def put(self, ack):
        ack(True)
watch_parent(Commands())
"""
        with subprocess.Popen([sys.executable, "-B", "-c", code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as child:
            try:
                for _ in range(2):
                    child.stdin.write(b"reload\n")
                    child.stdin.flush()
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                    self.assertEqual(json.loads(child.stdout.readline()), {"applied": True})
                child.stdin.close()
                self.assertEqual(child.wait(timeout=3), 0)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_only_complete_reload_lines_acknowledge_and_eof_always_stops(self):
        requests = SimpleQueue()
        with patch.object(worker, "os") as system:
            system.fdopen.return_value = io.BytesIO(b"bad\nreload\nreload unexpected\nreload\nreloa")
            worker.watch_parent(requests)
            system._exit.assert_called_once_with(0)
        output = io.StringIO()
        with redirect_stdout(output):
            requests.get_nowait()(True)
            requests.get_nowait()(False)
        self.assertTrue(requests.empty())
        self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()],
                         [{"applied": True}, {"applied": False}])


class OutputReadyTest(unittest.TestCase):
    def test_driver_requests_first_block_before_input_starts(self):
        recorder = audio.Recorder()
        with patch.object(audio, "devices", return_value={"speaker": {"out": 1}, "mic": {"in": 2}}), \
                patch.object(audio.ma, "PlaybackDevice") as output, \
                patch.object(audio.ma, "CaptureDevice") as mic, ExitStack() as stack:
            def play(callback):
                self.assertEqual(callback.send(480), bytes(480 * 4))
                mic.return_value.__enter__.return_value.start.assert_not_called()

            output.return_value.__enter__.return_value.start.side_effect = play
            mic.return_value.__enter__.return_value.start.side_effect = lambda sink: sink.send(bytes(640))
            audio.open_devices(stack, {"speaker": "out", "mic": "in"}, recorder, audio.Player(35))
            self.assertEqual(recorder.frame(), bytes(640))

    def test_no_playback_callback_never_starts_capture(self):
        player = audio.Player(35)
        with patch.object(audio, "devices", return_value={"mic": {}, "speaker": {}}), \
                patch.object(audio.ma, "PlaybackDevice") as output, \
                patch.object(audio.ma, "CaptureDevice") as mic, \
                patch.object(audio.threading, "Event") as event:
            event.return_value.wait.return_value = False
            with self.assertRaises(audio.AudioError), ExitStack() as stack:
                audio.open_devices(stack, settings.DEFAULTS, audio.Recorder(), player)
            mic.return_value.__enter__.return_value.start.assert_not_called()
            output.return_value.__exit__.assert_called_once()
            mic.return_value.__exit__.assert_called_once()


class LiveAudioTest(unittest.TestCase):
    def setUp(self):
        self.config = dict(settings.DEFAULTS, dialog="model", mic="old", speaker="old", music_username="stub", network="")
        self.status = Mock()
        self.events = []
        self.load = self.enterContext(patch.object(settings, "load"))
        self.wake = self.enterContext(patch.object(assistant, "Wake", side_effect=lambda _, **kw: Mock()))
        self.record = self.enterContext(patch.object(assistant, "Recorder", side_effect=Mock))
        for name in ("agent", "models", "music"):
            self.enterContext(patch.object(settings, name, side_effect=lambda _: Mock()))
        self.open = self.enterContext(patch.object(assistant, "open_devices", side_effect=self.connect))

    def connect(self, stack, config, recorder, player, *, on_demand=False):
        self.assertTrue(on_demand)
        device = config["mic"], config["speaker"]
        self.events.append(("open", device))
        stack.callback(self.events.append, ("close", device))
        if "denied" in device:
            raise PermissionError("private marker")
        if "silent" in device:
            recorder.frame.side_effect = audio.AudioError("private marker")

    def session(self):
        session = assistant.LiveAudio(self.config, self.status, self.enterContext(ExitStack()))
        session.player.play(audio.cue())
        session.player.adjust_music(parse_volume("声音小一点"))
        session.assistant.harness.tracks = ["first", "second"]
        session.assistant.harness.index = 1
        return session

    def test_start_without_microphone_frames_never_reports_ready(self):
        self.config["mic"] = "silent"
        with self.assertRaises(audio.AudioError):
            assistant.run(self.config, self.status)
        self.status.assert_not_called()
        self.assertEqual(self.events, [("open", ("silent", "old")), ("close", ("silent", "old"))])

    def test_first_input_frame_precedes_ready_and_reaches_wake(self):
        recorder, wake = Mock(), Mock()
        self.record.side_effect = lambda: recorder
        self.wake.side_effect = lambda _, **kw: wake
        frame = bytes([1]) * 640
        recorder.frame.side_effect = [frame, StopIteration]
        wake.feed.return_value = False
        self.status.side_effect = lambda *_: recorder.frame.assert_called_once()
        with self.assertRaises(StopIteration):
            assistant.run(self.config, self.status)
        self.status.assert_called_once()
        wake.feed.assert_called_once_with(frame)

    def test_timer_alert_suspends_playback_and_discards_echo_even_if_speech_fails(self):
        session = self.session()
        song = session.player.song
        session.player.paused = True
        session.assistant.models.speak.return_value = audio.cue()
        with patch.object(session.player, "say", side_effect=lambda _: self.assertTrue(session.player.duck)) as say:
            session.alert("倒计时结束了。")
            self.assertEqual(say.call_count, 2)
            session.assistant.models.speak.assert_called_once_with("倒计时结束了。")
            session.assistant.models.speak.side_effect = assistant.ModelError("合成失败")
            with self.assertRaises(assistant.ModelError):
                session.alert("闹钟时间到了。")
        self.assertEqual(session.recorder.flush.call_count, 2)
        self.assertEqual(session.wake.reset.call_count, 2)
        self.assertTrue(session.player.paused)
        self.assertFalse(session.player.duck)
        self.assertIs(session.player.song, song)

    def test_wake_sensitivity_reload_keeps_the_session_and_streams(self):
        session = self.session()
        old = session.assistant, session.player.song, session.recorder
        self.wake.assert_called_once_with(settings.WORDS, boost=False, keep_tail=True)
        for flag in (True, False):
            wake = session.wake
            self.load.return_value = dict(session.config, wake_boost=flag)
            self.assertTrue(session.reload())
            self.wake.assert_called_with(settings.WORDS, boost=flag, keep_tail=True)
            self.assertIsNot(wake, session.wake)
            self.assertEqual((session.assistant, session.player.song, session.recorder), old)
            self.open.assert_called_once()

    def test_local_voice_handoff_keeps_history_and_releases_old_worker(self):
        self.config["duplex"] = False
        session = self.session()
        prior = session.assistant, session.player.song, session.recorder, session.wake
        with patch("heybox.mili.worker.close") as close, patch("heybox.local.release_vits") as release:
            for voice in ("luchuan", "vits"):
                self.load.return_value = dict(session.config, local_voice=voice)
                self.assertTrue(session.reload())
                self.assertEqual(session.assistant.models.local_voice, voice)
                self.assertEqual((session.assistant, session.player.song, session.recorder, session.wake), prior)
                session.assistant.models.reset.assert_not_called()
                session._choose_voice()
            release.assert_called_once_with()
            close.assert_called_once_with()
        self.open.assert_called_once()

    def test_duplex_without_echo_keeps_preference_but_uses_original_until_ready(self):
        self.config.update(local_voice="luchuan", duplex=True, aec=False)
        session = self.session()
        self.assertEqual(session.assistant.models.local_voice, "vits")
        self.assertEqual(session.config["local_voice"], "luchuan")
        with patch("heybox.echo.EchoCanceller") as echo, patch("heybox.mili.worker.close") as close:
            echo.return_value.active = False
            self.load.return_value = dict(session.config, aec=True)
            self.assertTrue(session.reload())
            self.assertEqual(session.assistant.models.local_voice, "vits")
            self.load.return_value = dict(session.config, aec=False)
            self.assertTrue(session.reload())
            echo.return_value.active = True
            self.load.return_value = dict(session.config, aec=True)
            self.assertTrue(session.reload())
            self.assertEqual(session.assistant.models.local_voice, "luchuan")
            session.echo.active = False
            with patch.object(assistant, "DuplexTurn"):
                session.converse()
            self.assertEqual(session.assistant.models.local_voice, "vits")
            self.assertEqual(session.config["local_voice"], "luchuan")
            close.assert_called_once_with()
        self.open.assert_called_once()

    def test_external_switch_releases_models_only_after_success(self):
        session = self.session()
        with patch("heybox.local.release_vits") as release, patch("heybox.local.recognizer") as asr:
            self.load.return_value = dict(session.config, local_tts=False, local_asr=False, speaker="denied")
            self.assertFalse(session.reload())
            release.assert_not_called()
            asr.cache_clear.assert_not_called()
            self.load.return_value = dict(session.config, local_tts=False, local_asr=False)
            self.assertTrue(session.reload())
            release.assert_called_once_with()
            asr.cache_clear.assert_called_once_with()

    def test_failed_switch_does_not_leave_an_unused_recognizer_loaded(self):
        self.config["local_asr"] = False
        session = self.session()
        previous = session.assistant
        self.load.return_value = dict(session.config, local_asr=True, speaker="denied")
        with patch("heybox.local.recognizer") as asr:
            self.assertFalse(session.reload())
            self.assertIs(session.assistant, previous)
            self.assertFalse(session.config["local_asr"])
            asr.cache_clear.assert_called_once_with()

    def test_provider_change_discards_local_history_and_prepares_recognition(self):
        session = self.session()
        session.assistant.models.prepare_asr.assert_called_once_with()
        for local in (False, True):
            old = session.wake
            self.load.return_value = dict(session.config, local_asr=local)
            self.assertTrue(session.reload())
            self.wake.assert_called_with(settings.WORDS, boost=False, keep_tail=local)
            self.assertIsNot(session.wake, old)
            self.assertEqual(session.assistant.local_asr, local)
            session.recorder.flush.assert_called_with()
            session.assistant.models.prepare_asr.assert_called_once_with()
        self.assertEqual(session.recorder.flush.call_count, 2)
        self.open.assert_called_once()

    def test_staged_settings_preserve_playback_and_reset_changed_services(self):
        session = self.session()
        old = session.assistant
        wake = session.wake
        song = session.player.song
        session.player.paused = True
        self.load.return_value = dict(session.config, wake=["你好小星"])
        self.assertTrue(session.reload())
        self.load.assert_called_once_with(candidate=True)
        self.assertIsNot(session.wake, wake)
        self.assertIs(session.assistant, old)
        for changes in [dict(dialog="off"), dict(network="eth1"), dict(chat_model="different")]:
            with self.subTest(changes=changes):
                previous = session.assistant
                self.load.return_value = dict(session.config, **changes)
                self.assertTrue(session.reload())
                previous.models.reset.assert_called_once()
                previous.harness.agent.reset.assert_called_once()
                self.assertIsNot(session.assistant.models, previous.models)
                self.assertIsNot(session.assistant.harness.music, previous.harness.music)
                self.assertEqual(session.assistant.harness.tracks, ["first", "second"])
                self.assertEqual(session.assistant.harness.index, 1)
        self.load.return_value = dict(session.config, music_username="another")
        self.assertTrue(session.reload())
        self.assertFalse(session.assistant.harness.tracks)
        self.assertIs(session.player.song, song)
        self.assertTrue(session.player.paused)
        self.assertEqual(session.player.music_level(), "25%")
        self.open.assert_called_once()

    def test_only_changed_volume_overrides_music_and_prompt_levels(self):
        session = self.session()
        box = session.assistant
        session.player.adjust_music(parse_volume("静音"))
        self.load.return_value = dict(self.config, autorun=True)
        self.assertTrue(session.reload())
        self.assertEqual(session.player.music_level(), "已静音")
        session.recorder.flush.assert_not_called()
        self.load.return_value = dict(self.config, volume=61)
        self.assertTrue(session.reload())
        self.assertEqual(session.player.music_level(), "61%")
        self.assertEqual(session.player.gain, .61)
        self.assertIs(session.assistant, box)
        self.wake.assert_called_once()
        self.open.assert_called_once()

    def test_invalid_staging_and_wake_never_take_down_audio(self):
        session = self.session()
        old = session.wake
        self.load.side_effect = FileNotFoundError("private marker")
        self.assertFalse(session.reload())
        self.load.side_effect = None
        self.load.return_value = dict(self.config, wake=["你好小星"], speaker="other", volume=80)
        self.wake.side_effect = RuntimeError("private marker")
        self.assertFalse(session.reload())
        self.assertIs(session.wake, old)
        self.assertEqual(session.player.music_level(), "25%")
        self.open.assert_called_once()
        self.status.assert_not_called()

    def test_device_handover_keeps_decoder_at_exact_sample(self):
        session = self.session()
        old_recorder = session.recorder
        before = session.player.playback()
        next(before)
        first = before.send(480)
        before.close()
        self.load.return_value = dict(self.config, mic="new", speaker="new")
        self.assertTrue(session.reload())
        self.assertEqual(self.events, [("open", ("old", "old")), ("close", ("old", "old")),
                                       ("open", ("new", "new"))])
        self.assertIsNot(session.recorder, old_recorder)
        session.recorder.frame.assert_called_once()
        after = session.player.playback()
        next(after)
        reference = audio.Player(25)
        reference.play(audio.cue())
        uninterrupted = reference.playback()
        next(uninterrupted)
        self.assertEqual(first, uninterrupted.send(480))
        self.assertEqual(after.send(480), uninterrupted.send(480))
        after.close()
        uninterrupted.close()

    def test_failed_handover_closes_partial_pair_and_restores_exactly_once(self):
        session = self.session()
        old = session.assistant
        session.player.paused = True
        self.load.return_value = dict(self.config, mic="silent", speaker="new", volume=70, dialog="off")
        self.assertFalse(session.reload())
        self.assertEqual(self.events, [("open", ("old", "old")), ("close", ("old", "old")),
                                       ("open", ("silent", "new")), ("close", ("silent", "new")),
                                       ("open", ("old", "old"))])
        self.assertIs(session.assistant, old)
        self.assertEqual(session.config, self.config)
        self.assertFalse(session.player.duck)
        self.assertTrue(session.player.paused)
        self.assertEqual(session.player.music_level(), "25%")
        old.models.reset.assert_not_called()

    def test_fatal_device_failure_acknowledges_once_and_stops_without_retry(self):
        requests = SimpleQueue()
        ack = Mock()
        requests.put(ack)
        self.load.return_value = dict(self.config, speaker="denied")
        self.open.side_effect = [None, PermissionError("private marker"), OSError("private marker")]
        with self.assertRaises(audio.AudioError) as err:
            assistant.run(self.config, self.status, requests)
        self.assertNotIn("private marker", str(err.exception))
        ack.assert_called_once_with(False)
        self.assertEqual(self.open.call_count, 3)
        self.assertEqual([c.args[1]["speaker"] for c in self.open.call_args_list], ["old", "denied", "old"])

    def test_download_survives_device_and_dialog_handover(self):
        session = self.session()
        previous = session.assistant.harness
        previous.order, previous.index = "normal", 0
        session.player.stop()
        session.player.finished.set()
        previous.advance(Mock())
        pending = previous.pending
        self.load.return_value = dict(self.config, mic="new", dialog="off")
        self.assertTrue(session.reload())
        self.assertIsNone(previous.pending)
        self.assertIs(session.assistant.harness.pending, pending)
        pending.token.check()
        session.assistant.harness.handle("停止音乐")
        with self.assertRaises(assistant.MusicError):
            pending.token.check()

    def test_audio_error_cancels_download_before_executor_shutdown(self):
        session = self.session()
        harness = session.assistant.harness
        harness.order, harness.index = "normal", 0
        session.player.stop()
        session.player.finished.set()
        client, peer = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(peer.close)
        peer.settimeout(3)
        started, disconnected = threading.Event(), threading.Event()

        def download(track, *, cancel):
            cancel.attach(client)
            try:
                started.set()
                if not peer.recv(1):
                    disconnected.set()
            finally:
                cancel.release()

        def fail():
            self.assertTrue(started.wait(2))
            raise audio.AudioError("设备已断开")

        harness.music.download.side_effect = download
        session.recorder.frame.side_effect = fail
        with patch.object(assistant, "LiveAudio", return_value=session), self.assertRaises(audio.AudioError):
            assistant.run(self.config, self.status)
        self.assertTrue(disconnected.is_set())
        self.assertIsNone(harness.pending)

    def test_command_in_progress_finishes_before_reload(self):
        self.config["duplex"] = False
        requests = SimpleQueue()
        ack = Mock()
        recorder, wake = Mock(), Mock()
        recorder.frame.side_effect = [bytes(640), bytes(640), StopIteration]
        self.record.side_effect = lambda: recorder
        self.wake.side_effect = lambda _, **kw: wake
        wake.feed.side_effect = [True, False]
        self.load.return_value = dict(self.config, volume=65)

        def turn(_):
            requests.put(ack)
            self.load.assert_not_called()
            ack.assert_not_called()
            return ""

        with patch.object(assistant.Assistant, "turn", side_effect=turn), self.assertRaises(StopIteration):
            assistant.run(self.config, self.status, requests)
        ack.assert_called_once_with(True)
        self.assertEqual(self.status.call_args_list, [call("等待唤醒 · 音乐35%", ""),
                                                      call("等待唤醒 · 音乐65%", "")])
