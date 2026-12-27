"""Exercise the one-shot probe without audio hardware, model weights or sockets."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from queue import Empty
import unittest
from unittest.mock import call, patch

from heybox import audio, local, models, probe, settings, stream_remote


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.config = dict(settings.DEFAULTS, speaker="output", mic="input", volume=80,
                           dialog="model", chat_model="mock-chat", wake=settings.WORDS.copy())
        self.events = []
        self.answer = "蓝光更容易被空气分子散射。"
        self.wake = self.enterContext(patch.object(probe, "_PresetWake"))
        self.detect = self.wake.return_value.detected
        self.detect.return_value = True
        self.enterContext(patch.object(probe, "_stimulus_tts"))
        self.render = self.enterContext(patch.object(probe, "_render", return_value=bytes(640)))
        self.transcribe = self.enterContext(patch.object(local, "transcribe", return_value=probe.QUESTION))
        self.speak = self.enterContext(patch.object(local, "speak", return_value=b"speech"))
        self.player = self.enterContext(patch.object(audio, "Player"))
        self.player.return_value.error = None
        self.player.return_value.done.is_set.return_value = True
        self.player.return_value.done.wait.return_value = True
        self.recorder = self.enterContext(patch.object(audio, "Recorder")).return_value
        self.recorder.q.get.return_value = b"\x34\x00" * 110000
        self.devices = self.enterContext(patch.object(audio, "open_devices", side_effect=self.open_devices))
        self.enterContext(patch.object(audio, "devices", return_value={"speaker": {"output": None}}))
        self.enterContext(patch.object(audio.ma, "PlaybackDevice"))
        self.capture = self.enterContext(patch.object(audio.ma, "CaptureDevice"))
        self.enterContext(patch.object(probe, "sleep"))
        self.enterContext(patch.object(models, "Timer"))
        self.post = self.enterContext(patch.object(models.Endpoint, "post", side_effect=self.chat))
        self.stream = self.enterContext(patch.object(stream_remote, "post", side_effect=self.stream_chat))

    def open_devices(self, stack, config, recorder, player):
        self.events.append("open")
        stack.callback(self.events.append, "close")

    def chat(self, *args, **kwargs):
        self.events.append("chat")
        return json.dumps({"choices": [{"message": {"content": self.answer}}]}).encode()

    def stream_chat(self, *args, **kwargs):
        self.events.append("stream")
        yield self.answer[:2]
        yield self.answer[2:]

    def probe(self, **changes):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            report = probe.run(dict(self.config, **changes))
        self.assertEqual(output.getvalue(), "")
        self.assertIs(type(report), dict)
        self.assertEqual(set(report), {
            "config_ok", "digital_wake", "digital_question", "volume", "devices_opened",
            "devices_closed", "stimulus_played", "capture_complete", "capture_ms", "peak",
            "floor_rms", "correlation", "lag_ms", "reference_found", "rechecked",
            "aligned_wake", "aligned_question",
            "rms", "acoustic_wake", "acoustic_question", "chat_attempted", "chat_ok",
            "chat_ms", "answer_tts", "answer_played",
        })
        self.assertTrue(all(type(value) in (int, bool) for value in report.values()))
        self.assertNotIn("无关室内语音", json.dumps(report, ensure_ascii=False))
        self.capture.assert_not_called()  # No second microphone during the answer.
        return report

    def assert_no_request(self):
        self.post.assert_not_called()
        self.stream.assert_not_called()
        self.speak.assert_not_called()

    def test_needs_local_speech_model_dialog_explicit_devices_and_preset(self):
        for changes in ({"local_asr": False}, {"local_tts": False}, {"dialog": "openclaw"},
                        {"dialog": "off"}, {"volume": True}, {"volume": 0}, {"volume": 101},
                        {"wake": []}, {"wake": ["我的音箱"]}, {"mic": ""}, {"speaker": ""}):
            with self.subTest(changes=changes):
                self.assertFalse(self.probe(**changes)["config_ok"])
        self.wake.assert_not_called()
        self.devices.assert_not_called()
        self.assert_no_request()

    def test_unrecognized_digital_wake_never_opens_audio(self):
        self.detect.return_value = False
        self.assertFalse(self.probe()["digital_wake"])
        self.transcribe.assert_not_called()
        self.devices.assert_not_called()
        self.assert_no_request()

    def test_main_arms_timeout_and_collects_samples(self):
        with patch.object(probe, "__name__", "__main__"), patch.object(probe.signal, "alarm") as alarm:
            report = self.probe()
        self.assertEqual(alarm.call_args_list, [call(10), call(0)])
        self.assertEqual(self.events, ["open", "close", "chat"])
        self.assertEqual((report["peak"], report["rms"]), (52, 52))
        self.assertTrue(report["answer_played"])

    def test_main_clears_timeout_on_device_failure(self):
        self.devices.side_effect = OSError()
        with patch.object(probe, "__name__", "__main__"), patch.object(probe.signal, "alarm") as alarm:
            report = self.probe()
        self.assertEqual(alarm.call_args_list, [call(10), call(0)])
        self.assertFalse(report["devices_opened"])
        self.assert_no_request()

    def test_digital_question_must_be_an_exact_match(self):
        for transcript in ("", probe.QUESTION + "？", " " + probe.QUESTION, "无关室内语音"):
            with self.subTest(transcript=transcript):
                self.transcribe.return_value = transcript
                report = self.probe()
                self.assertTrue(report["digital_wake"])
                self.assertFalse(report["digital_question"])
        self.devices.assert_not_called()
        self.assert_no_request()

    def test_room_audio_stays_local_even_on_acoustic_mismatch(self):
        self.transcribe.side_effect = [probe.QUESTION, "无关室内语音"]
        self.detect.side_effect = [True, False]
        report = self.probe()
        self.assertTrue(report["capture_complete"])
        self.assertFalse(report["acoustic_wake"])
        self.assertFalse(report["acoustic_question"])
        self.assertEqual(self.transcribe.call_count, 2)
        self.assertEqual(self.events, ["open", "close", "chat"])
        self.post.assert_called_once()
        self.stream.assert_not_called()
        _, route, data, _ = self.post.call_args.args
        self.assertEqual(route, "/chat/completions")
        body = json.loads(data)
        self.assertEqual(set(body), {"model", "messages"})
        self.assertEqual(body["messages"][1:], [{"role": "user", "content": "为什么天空是蓝色的"}])
        self.assertNotIn("无关室内语音", str(body))
        self.assertTrue(report["chat_ok"] and report["answer_played"])
        self.assertEqual(report["volume"], 15)
        self.assertTrue(all(call.args[0] == 15 for call in self.player.call_args_list))

    def test_stream_chat_uses_selected_preset_and_keeps_lower_volume(self):
        self.answer += "不要播报下一句。"
        report = self.probe(volume=4, stream_chat=True, wake=["小飞小飞"])
        self.assertEqual(self.render.call_args_list[0].args[1], "小飞小飞")
        self.assertTrue(report["acoustic_wake"] and report["acoustic_question"])
        self.assertEqual(self.events, ["open", "close", "stream"])
        self.post.assert_not_called()
        self.stream.assert_called_once()
        body = json.loads(self.stream.call_args.args[3])
        self.assertTrue(body["stream"])
        self.assertEqual(body["messages"][1:], [{"role": "user", "content": "为什么天空是蓝色的"}])
        self.assertTrue(report["chat_ok"] and report["answer_played"])
        self.speak.assert_called_once_with("蓝光更容易被空气分子散射。")
        self.assertEqual(report["volume"], 4)
        self.assertTrue(all(call.args[0] == 4 for call in self.player.call_args_list))

    def test_retries_only_synthetic_speech_and_limits_reply_length(self):
        self.detect.side_effect = [False, True, True]
        self.transcribe.side_effect = ["不匹配", probe.QUESTION, probe.QUESTION]
        self.answer = "<think>不应播出</think>" + "蓝" * 120
        report = self.probe()
        self.assertEqual(self.transcribe.call_count, 3)
        self.assertTrue(report["digital_wake"] and report["digital_question"])
        self.assertTrue(report["answer_played"])
        self.devices.assert_called_once()
        self.post.assert_called_once()
        self.speak.assert_called_once_with("蓝" * 36 + "。")

    def test_capture_timeout_releases_devices_before_model_call(self):
        self.recorder.q.get.side_effect = Empty
        report = self.probe()
        self.assertTrue(report["devices_opened"] and report["devices_closed"])
        self.assertFalse(report["capture_complete"] or report["acoustic_question"])
        self.assertEqual(self.events, ["open", "close", "chat"])

    def test_offline_recheck_never_replaces_raw_results_or_sends_room_text(self):
        self.transcribe.side_effect = [probe.QUESTION, "无关室内语音", probe.QUESTION]
        self.detect.side_effect = [True, False, True]
        with patch.object(probe, "_alignment", return_value=(160, 380)):
            report = self.probe()
        self.assertEqual((report["lag_ms"], report["correlation"]), (10, 380))
        self.assertTrue(report["reference_found"] and report["rechecked"])
        self.assertFalse(report["acoustic_wake"] or report["acoustic_question"])
        self.assertTrue(report["aligned_wake"] and report["aligned_question"])
        self.assertEqual(self.detect.call_args.args[0][:2], b"\xd0\x00")
        self.post.assert_called_once()
        self.assertEqual(json.loads(self.post.call_args.args[2])["messages"][-1]["content"],
                         probe.QUESTION)

    def test_low_correlation_skips_diagnostic_and_hides_unreliable_lag(self):
        self.transcribe.side_effect = [probe.QUESTION, ""]
        self.detect.side_effect = [True, False]
        with patch.object(probe, "_alignment", return_value=(3400, 32)):
            report = self.probe()
        self.assertEqual((report["lag_ms"], report["correlation"]), (0, 32))
        self.assertFalse(report["reference_found"] or report["rechecked"])
        self.assertEqual(self.transcribe.call_count, 2)
        self.assertEqual(self.detect.call_count, 2)

    def test_partial_open_failure_releases_devices_without_network(self):
        def fail(stack, *args):
            self.open_devices(stack, *args)
            raise OSError("private device label")

        self.devices.side_effect = fail
        report = self.probe()
        self.assertEqual(self.events, ["open", "close"])
        self.assertFalse(report["devices_opened"] or report["chat_attempted"])
        self.assert_no_request()

    def test_close_failure_blocks_both_chat_transports(self):
        def fail():
            raise OSError("private device label")

        def opened(stack, *args):
            stack.callback(fail)

        self.devices.side_effect = opened
        for stream in (False, True):
            with self.subTest(stream=stream):
                report = self.probe(stream_chat=stream)
                self.assertTrue(report["devices_opened"])
                self.assertFalse(report["devices_closed"] or report["chat_attempted"])
        self.assert_no_request()

    def test_chat_failure_does_not_expose_details_or_synthesize(self):
        self.post.side_effect = OSError("无关室内语音")
        report = self.probe()
        self.assertTrue(report["chat_attempted"])
        self.assertFalse(report["chat_ok"] or report["answer_played"])
        self.speak.assert_not_called()
