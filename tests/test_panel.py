"""Exercise the fnOS panel through a private Unix socket. No devices or providers."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from heybox import server, settings

ADMIN = (("X-Trim-Userid", "42"), ("X-Trim-Isadmin", "true"))
JSON = ("Content-Type", "application/json")
MARKER = ("X-HeyBox", "1")
WRITE = (JSON, MARKER, ("Sec-Fetch-Site", "same-origin"))
MIC = dict(ms=8000, level=100, peak=1200, rms=300, speech_ms=500, clipped_ms=0, hits=1, boosted_hits=3)
CREDS = {name: "stub-" + name for name in settings.SECRETS}
PROBE = dict(config_ok=True, digital_wake=True, digital_question=True, volume=15,
             devices_opened=True, devices_closed=True, stimulus_played=True,
             capture_complete=True, capture_ms=5000, peak=3200, rms=300,
             floor_rms=15, correlation=55, lag_ms=0, reference_found=False,
             rechecked=False, aligned_wake=False, aligned_question=False,
             acoustic_wake=False, acoustic_question=False, chat_attempted=True,
             chat_ok=True, chat_ms=1420, answer_tts=True, answer_played=True)


class PanelTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.config = root / "etc"
        self.config.mkdir()
        self.enterContext(patch.dict(os.environ, TRIM_PKGETC=str(self.config)))
        self.worker = server.Worker()
        self.enterContext(patch.object(self.worker, "_watch"))
        self.spawn = self.enterContext(patch.object(server.subprocess, "Popen"))
        self.spawn.return_value.poll.return_value = None
        self.devices = self.enterContext(patch.object(server.subprocess, "run"))
        self.music = self.enterContext(patch.object(settings.Music, "_post"))
        self.address = str(root / "test.sock")
        panel = self.enterContext(server.Server(self.address, self.worker))
        thread = threading.Thread(target=panel.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(panel.shutdown)

    def request(self, route, status=200, payload=None, *, auth=ADMIN, headers=WRITE, length=None):
        method = "GET" if payload is None else "POST"
        lines = [f"{method} /app/heybox{route} HTTP/1.0", "Host: localhost"]
        lines.extend(f"{k}: {v}" for k, v in auth)
        data = b""
        if payload is not None:
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            lines.extend(f"{k}: {v}" for k, v in headers)
            lines.append(f"Content-Length: {len(data) if length is None else length}")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(2)
            sock.connect(self.address)
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                self.assertEqual(response.status, status)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                body = response.read()
                for secret in CREDS.values():
                    self.assertNotIn(secret.encode(), body)
                self.assertNotIn(b"private-marker", body)
                return json.loads(body) if response.headers.get_content_type() == "application/json" else body

    def test_sound_diagnostics_require_current_admin_saved_settings_and_explicit_post(self):
        args = {"revision":self.worker.revision}
        for route in ("/mic-check", "/sound-info", "/mic-cancel", "/speaker-check", "/voice-check"):
            self.request(route, 404)
            self.request(route, 403, args, auth=())
            self.request(route, 403, args, headers=(JSON, MARKER, ("Sec-Fetch-Site", "cross-site")))
            self.request(route, 400, {"revision":"old"})
            self.request(route, 400, {**args, "mic":"unapproved"})
        with patch.object(server.mixer, "inspect", return_value={"pair":"USB"}) as info:
            self.assertEqual(self.request("/sound-info", payload=args), {"pair":"USB"})
            info.assert_called_once_with(settings.load())
        self.request("/mic-check", 400, args)
        self.request("/speaker-check", 400, {**args, "volume":15})
        self.spawn.assert_not_called()
        self.devices.assert_not_called()
        self.assertFalse(settings.path().exists())

    def test_mic_test_only_sends_saved_input_and_words_and_leaves_no_report(self):
        settings.save(dict(settings.DEFAULTS, mic="USB", chat_key=CREDS["chat_key"], agent_key=CREDS["agent_key"],
                           dialog="openclaw", local_asr=False, local_tts=False))
        args = {"revision":self.worker.revision}
        before = settings.path().read_bytes()
        child = self.spawn.return_value
        child.returncode = child.poll.return_value = 0
        child.stdout = io.BytesIO((json.dumps(MIC)+"\n"+json.dumps({"finished":MIC})).encode())
        self.assertEqual(self.request("/mic-check", payload=args), MIC)
        self.assertEqual(self.spawn.call_args.args[0], [sys.executable, "-m", "heybox.mic_check"])
        self.assertEqual(json.loads(child.stdin.write.call_args.args[0]), {"mic":"USB", "wake":settings.WORDS})
        self.assertTrue(child.stdout.closed)
        state = self.request("/state")
        self.assertFalse(state["running"])
        self.assertNotIn("mic_check", state)
        self.assertIsNone(self.worker.mic_id)
        self.assertEqual(settings.path().read_bytes(), before)
        self.devices.assert_not_called()
        self.music.assert_not_called()

    def test_mic_abort_is_immediate_and_scoped_to_one_process(self):
        settings.save(dict(settings.DEFAULTS, mic="USB"))
        args = {"revision":self.worker.revision}
        child = self.spawn.return_value
        ready, cancelled = threading.Event(), threading.Event()
        def poll():
            yield json.dumps(MIC)
            ready.set()
            cancelled.wait(1.5)
            yield json.dumps({"finished":MIC})
        child.stdout.__iter__.side_effect = poll
        child.kill.side_effect = cancelled.set
        with ThreadPoolExecutor(max_workers=1) as http:
            future = http.submit(self.request, "/mic-check", 400, args)
            self.assertTrue(ready.wait(1))
            state = self.request("/state")
            self.assertEqual(state["mic_check"], MIC)
            self.assertTrue(state["testing"] and state["running"])
            self.request("/mic-check", 400, args)
            self.request("/audio-check", 400, args)
            self.request("/speaker-check", 400, {**args, "volume":15})
            self.request("/save", 400, {**args, "volume":25})
            self.request("/mic-cancel", 400, {**args, "mic_id":"older"})
            child.kill.assert_not_called()
            stop = {**args, "mic_id":state["mic_id"]}
            self.assertFalse(self.request("/mic-cancel", payload=stop)["running"])
            self.assertIn("已停止", future.result()["error"])
            self.request("/mic-cancel", 400, stop)
        child.kill.assert_called_once()
        self.assertTrue(child.wait.called)
        self.assertIsNone(self.worker.mic_reading)
        self.assertFalse(self.worker.testing_chat.locked())
        self.devices.assert_not_called()

    def test_mic_check_rejects_busy_worker_or_queued_recording(self):
        settings.save(dict(settings.DEFAULTS, mic="USB"))
        args = {"revision":self.worker.revision}
        with self.worker.edit:
            self.request("/mic-check", 400, args)
            self.request("/audio-check", 400, args)
        for attr in ("process", "probe"):
            with patch.object(self.worker, attr, self.spawn.return_value):
                self.request("/mic-check", 400, args)
                self.request("/mic-cancel", 400, args)
        self.spawn.assert_not_called()
        self.spawn.return_value.kill.assert_not_called()
        self.assertFalse(self.worker.testing_chat.locked())

    def test_mic_check_rejects_bad_events_and_reaps_invalid_or_failed_children(self):
        settings.save(dict(settings.DEFAULTS, mic="USB"))
        args = {"revision":self.worker.revision}
        child = self.spawn.return_value
        for bad in (dict(raw="private-marker"), dict(ms=True), dict(ms=8001), dict(ms=0),
                    dict(level=-1), dict(rms=4000), dict(hits=4), dict(boosted_hits=8),
                    dict(peak=32769), dict(speech_ms=3401), dict(clipped_ms=8120)):
            for terminal in (False, True):
                data = {**MIC, **bad}
                child.stdout = io.BytesIO(json.dumps({"finished":data} if terminal else data).encode())
                child.returncode = 0
                self.request("/mic-check", 400, args)
                self.assertFalse(self.worker.testing_chat.locked() or self.worker.status()["running"])
                self.assertTrue(child.stdout.closed)
        self.assertTrue(child.kill.called and child.wait.called)
        child.stdout = io.BytesIO()
        child.stdin.write.side_effect = BrokenPipeError("private-marker")
        self.request("/mic-check", 400, args)
        self.assertTrue(child.stdout.closed)
        self.spawn.side_effect = OSError("private-marker")
        self.request("/mic-check", 400, args)
        self.assertFalse(self.worker.testing_chat.locked() or self.worker.edit.locked())

    def test_mic_watchdog_and_failed_device_release_lock(self):
        settings.save(dict(settings.DEFAULTS, mic="USB"))
        args = {"revision":self.worker.revision}
        child = self.spawn.return_value
        child.stdout = io.BytesIO()
        with patch.object(server.threading, "Timer") as timer:
            timer.return_value.start.side_effect = lambda: timer.call_args.args[1]()
            self.assertIn("超时", self.request("/mic-check", 400, args)["error"])
            timer.return_value.cancel.assert_called_once()
            child.kill.assert_called()
        child.returncode = child.poll.return_value = 3
        child.stdout = io.BytesIO()
        self.assertIn("找不到", self.request("/mic-check", 400, args)["error"])
        self.assertFalse(self.worker.testing_chat.locked() or self.worker.edit.locked())

    def test_speaker_voice_only_uses_saved_output_and_bounded_gain(self):
        settings.save(dict(settings.DEFAULTS, mic="mic", speaker="USB", volume=22, tts_key=CREDS["tts_key"]))
        before = settings.path().read_bytes()
        args = {"revision":self.worker.revision, "volume":30}
        for bad in (dict(volume=True), dict(volume=30.0), dict(volume=85), dict(revision="old"),
                    dict(speaker="other"), dict(text="private-marker")):
            self.request("/speaker-check", 400, {**args, **bad})
        with self.worker.edit:
            self.request("/speaker-check", 400, args)
        self.devices.assert_not_called()
        report = dict(played=True, peak=5300, frames=90000, pcm_active=True,
                      hw_moved=True, mixer_mute=False, mixer_percent=30)
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(report).encode()
        self.assertEqual(self.request("/speaker-check", payload=args), report)
        self.assertEqual(self.devices.call_args.args[0][1:], ["-m", "heybox.music_check", "--voice"])
        self.assertEqual(json.loads(self.devices.call_args.kwargs["input"]), dict(limit=30, speaker="USB", volume=22))
        self.request("/speaker-check", 400, {**args, "volume":15})
        self.devices.return_value.stdout = json.dumps(dict(report, peak=7500)).encode()
        self.request("/speaker-check", 400, args)
        self.devices.side_effect = subprocess.TimeoutExpired("private-marker", 20)
        self.assertIn("超时", self.request("/speaker-check", 400, args)["error"])
        self.assertEqual(settings.path().read_bytes(), before)
        self.music.assert_not_called()
        self.spawn.assert_not_called()

    def test_silent_voice_check_uses_only_selected_id_and_strict_report(self):
        args = {"revision":self.worker.revision, "local_voice":"luchuan"}
        for extra in ({"text":"custom"}, {"local_voice":"../other"}, {"revision":"stale"}, {"play":True}):
            self.request("/voice-check", 400, {**args, **extra})
        with patch.object(self.worker, "status", return_value={"running": True}):
            self.request("/voice-check", 400, args)
        self.devices.assert_not_called()
        sample = dict(voice="luchuan", rate=24000, duration_ms=2800, elapsed_ms=490)
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(sample).encode()
        self.assertEqual(self.request("/voice-check", payload=args), sample)
        self.assertEqual(self.devices.call_args.args[0][1:], ["-m", "heybox.music_check", "--synthesis"])
        self.assertEqual(self.devices.call_args.kwargs["input"], b"luchuan")
        for bad in ({"voice":"vits"}, {"rate":8000}, {"duration_ms":0}, {"elapsed_ms":True}, {"extra":"private"}):
            self.devices.return_value.stdout = json.dumps({**sample, **bad}).encode()
            self.request("/voice-check", 400, args)
        self.devices.side_effect = subprocess.TimeoutExpired("private-marker", 20)
        self.assertIn("超时", self.request("/voice-check", 400, args)["error"])
        self.assertFalse(settings.path().exists())
        self.spawn.assert_not_called()

    def test_local_voice_is_saved_separately_from_the_remote_voice_then_rolls_back(self):
        with patch("heybox.mili.worker.available", return_value=True):
            result = self.request("/settings")
            self.assertTrue(result["mili_available"])
            self.request("/save", 400, {"local_voice": "../../untrusted"})
            self.request("/save", payload={"local_voice": "luchuan", "voice": "remote-default"})
            self.assertEqual(settings.load()["local_voice"], "luchuan")
            self.request("/save", payload={"local_tts": False})
            saved = self.request("/settings")["settings"]
            self.assertEqual((saved["local_voice"], saved["voice"]), ("luchuan", "remote-default"))
            self.request("/save", payload={"local_tts": True, "local_voice": "vits"})
            self.assertNotIn("local_voice", json.loads(settings.path().read_text()))
            self.assertEqual(settings.load()["local_voice"], "vits")
        self.spawn.assert_not_called()

    def test_saved_local_preview_never_accepts_text_or_forwards_credentials(self):
        settings.save(dict(settings.DEFAULTS, local_voice="luchuan", speaker="USB", music_username="fixture", **CREDS))
        request = dict(revision=self.worker.revision, volume=15)
        self.request("/speaker-check", 400, {**request, "local_voice": "vits"})
        self.devices.assert_not_called()
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(dict(
            played=True, peak=2500, frames=90000, pcm_active=True, hw_moved=True,
            mixer_mute=False, mixer_percent=30)).encode()
        self.request("/speaker-check", payload=request)
        self.assertEqual(json.loads(self.devices.call_args.kwargs["input"]),
                         dict(speaker="USB", volume=35, limit=15, local_voice="luchuan"))

    def test_wake_boost_is_opt_in_and_default_is_omitted_for_rollback(self):
        self.assertFalse(self.request("/settings")["settings"]["wake_boost"])
        self.request("/save", 400, {"wake_boost":1})
        self.request("/save", payload={"wake_boost":True})
        self.assertTrue(settings.load()["wake_boost"])
        self.request("/save", payload={"wake_boost":False})
        self.assertNotIn("wake_boost", json.loads(settings.path().read_text()))

    def test_music_actions_are_admin_only_and_separate_from_settings(self):
        self.request("/music-status", 403, {}, auth=())
        self.request("/music-source", 403, auth=())
        self.request("/music-bind", 403, {}, headers=(JSON, MARKER, ("Sec-Fetch-Site", "cross-site")))
        with patch.object(server.builtin_music, "_call", return_value=b'{"bound":true}') as call:
            args = dict(port="443", spki="a"*64, username="test", password="private-marker",
                        accessCode="private-marker")
            self.assertEqual(self.request("/music-bind", payload=args), {"bound": True})
            call.assert_called_once_with("bind", args)
            self.assertFalse(settings.path().exists())
            self.request("/music-unbind", 400, {"id": "other"})
            self.request("/music-check", 400, {"play": 1})
            self.request("/music-check", 400, {"speaker": "temporary"})
            self.request("/music-check", 400, {"play": True})
            self.worker.probe = self.spawn.return_value
            try:
                self.request("/music-unbind", 400, {})
                self.request("/music-bind", 400, args)
                self.request("/music-check", 400, {"play": True, "speaker": "temporary"})
            finally:
                self.worker.probe = None
            call.assert_called_once()

    def test_music_timings_are_anonymous_bounded_and_stage_specific(self):
        times = dict(session=3, list=8101, search=45, download=100, decode=2)
        ok = dict(found=True, searched=True, decoded=True, seconds=3, played=False,
                  retried=True, retry_stage="list", timings_ms=times)
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(ok).encode()
        self.assertEqual(self.request("/music-check", payload={}), ok)
        for change in ({"timings_ms": dict(times, track="private-marker")},
                       {"timings_ms": dict(times, search=-1)}, {"timings_ms": dict(times, search=True)},
                       {"timings_ms": dict(times, list=65001)}, {"timings_ms": {"list": 0}},
                       {"timings_ms": None}, {"retried": False}, {"retry_stage": "download"},
                       {"retry_stage": "private-marker"}, {"retry_stage": []}, {"found": False}):
            with self.subTest(change=change):
                self.devices.return_value.stdout = json.dumps({**ok, **change}).encode()
                self.request("/music-check", 400, {})

    def test_music_preview_is_ephemeral_and_silent_by_default(self):
        result = dict(found=True, searched=True, decoded=True, seconds=3, played=False)
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(result).encode()
        self.assertEqual(self.request("/music-check", payload={}), result)
        self.assertNotIn("--preview", self.devices.call_args.args[0])
        self.devices.return_value.stdout = json.dumps(dict(result, retried=True)).encode()
        self.assertTrue(self.request("/music-check", payload={})["retried"])
        self.devices.return_value.stdout = json.dumps(dict(result, retried="private-marker")).encode()
        self.request("/music-check", 400, {})
        result["played"] = True
        self.devices.return_value.stdout = json.dumps(result).encode()
        self.request("/music-check", 400, {})
        self.assertEqual(self.request("/music-check", payload={"play": True, "speaker": "USB"}), result)
        self.assertIn("--preview", self.devices.call_args.args[0])
        self.assertEqual(self.devices.call_args.kwargs["input"], b"USB")
        self.assertFalse(settings.path().exists())
        self.devices.return_value.stdout = b'{"song":"private-marker"}'
        self.request("/music-check", 400, {})

    def test_speaker_tone_is_explicit_local_and_ephemeral(self):
        args = {"speaker": "临时音箱"}
        self.request("/music-tone", 403, args, auth=())
        self.request("/music-tone", 403, args, headers=(JSON, MARKER, ("Sec-Fetch-Site", "cross-site")))
        for bad in ({}, {"speaker": ""}, {"speaker": None}, {"speaker": "x\ny"},
                    {**args, "play": False}, {**args, "volume": 99}):
            self.request("/music-tone", 400, bad)
        with patch.object(self.worker, "process", self.spawn.return_value):
            self.request("/music-tone", 400, args)
        with patch.object(self.worker, "probe", self.spawn.return_value):
            self.request("/music-tone", 400, args)
        with self.worker.edit:
            self.request("/music-tone", 400, args)
        self.devices.assert_not_called()
        result = dict(played=True, peak=4200, frames=57063, pcm_active=True,
                      hw_moved=True, mixer_mute=None, mixer_percent=None)
        self.devices.return_value.returncode = 0
        self.devices.return_value.stdout = json.dumps(result).encode()
        self.assertEqual(self.request("/music-tone", payload=args), result)
        self.assertEqual(self.devices.call_args.args[0][1:], ["-m", "heybox.music_check", "--tone"])
        self.assertEqual(self.devices.call_args.kwargs["input"], args["speaker"].encode())
        self.assertEqual(self.devices.call_args.kwargs["timeout"], 12)
        self.assertFalse(settings.path().exists())
        self.music.assert_not_called()

    def test_speaker_tone_rejects_invalid_reports_and_stops_on_timeout(self):
        result = dict(played=True, peak=4200, frames=57063, pcm_active=True,
                      hw_moved=True, mixer_mute=False, mixer_percent=50)
        args = {"speaker": "USB"}
        self.devices.return_value.returncode = 0
        for bad in (dict(peak=0), dict(peak=4916), dict(frames=0), dict(frames=76801),
                    dict(played=1), dict(hw_moved="private-marker"), dict(mixer_percent=-1),
                    dict(mixer_percent=True), dict(mixer_mute=1), dict(extra="private-marker")):
            self.devices.return_value.stdout = json.dumps({**result, **bad}).encode()
            self.request("/music-tone", 400, args)
        self.devices.return_value.stdout = b'{"played":true}'
        self.request("/music-tone", 400, args)
        self.devices.side_effect = subprocess.TimeoutExpired("private-marker", 12)
        self.request("/music-tone", 400, args)
        self.assertFalse(self.worker.edit.locked())
        self.music.assert_not_called()

    def test_basic_is_default_and_preserves_service_settings(self):
        self.assertEqual(self.request("/settings")["settings"]["dialog"], "off")
        self.request("/save", payload={"dialog": "model", "chat_key": CREDS["chat_key"]})
        self.request("/save", payload={"dialog": "off"})
        cfg = self.request("/settings")
        self.assertIn("chat_key", cfg["saved"])
        self.assertEqual(cfg["settings"]["dialog"], "off")
        self.assertFalse(self.request("/state")["running"])
        self.spawn.assert_not_called()

    def test_weather_requires_saved_city_and_admin(self):
        with patch.object(server.weather, "Weather") as weather:
            self.assertIn("广州", self.request("/settings")["cities"])
            self.request("/weather-check", 400, {"weather_city": "广州"})
            self.request("/save", 400, {"weather_city": "invalid"})
            cfg = self.request("/save", payload={"weather_city": "广州市"})
            self.assertEqual(cfg["settings"]["weather_city"], "广州")
            self.request("/weather-check", 403, {}, auth=())
            self.request("/weather-check", 403, {}, headers=())
            weather.assert_not_called()
            weather.return_value.report.return_value = "广州今天晴。"
            result = self.request("/weather-check", payload={"weather_city": "上海"})
            self.assertEqual(result, {"report": "广州今天晴。"})
            weather.assert_called_once_with("广州", "")
            self.request("/save", payload={"weather_city": ""})
            self.assertNotIn("weather_city", json.loads(settings.path().read_bytes()))
            self.assertEqual(settings.load()["weather_city"], "")
            self.request("/weather-check", 400, {})
        self.spawn.assert_not_called()

    def test_model_check_requires_saved_model_and_admin(self):
        with patch.object(settings.Endpoint, "list_models") as lookup:
            self.request("/model-check", 400, {})
            self.request("/save", payload={"dialog": "model"})
            self.request("/model-check", 403, {}, auth=())
            self.request("/model-check", 403, {}, headers=())
            lookup.assert_not_called()

    def test_model_check_reads_saved_catalog_only(self):
        self.request("/save", payload={"dialog": "model"})
        with patch.object(settings.Endpoint, "list_models") as lookup, patch.object(settings.Endpoint, "post") as post:
            for items, matched in [([{"id": settings.DEFAULTS["chat_model"]}], True),
                                   ([{"id": "private-marker"}], False), ([], False)]:
                lookup.return_value = json.dumps({"data": items}).encode()
                self.assertEqual(self.request("/model-check", payload={"chat_model": "private-marker"}),
                                 {"matched": matched})
            for body in (b"invalid", b"{}", b'{"data":"private-marker"}'):
                lookup.return_value = body
                self.request("/model-check", 400, {})
            self.request("/save", payload={"dialog": "off"})
            lookup.reset_mock()
            self.request("/model-check", 400, {})
            lookup.assert_not_called()
            post.assert_not_called()

    def test_dialogue_test_requires_current_direct_model_and_admin(self):
        with patch.object(settings.Models, "reply") as reply:
            revision = self.request("/settings")["revision"]
            self.request("/model-dialogue", 400, {"revision": revision})
            config = self.request("/save", payload={"dialog": "model"})
            self.request("/model-dialogue", 400, {"revision": revision})
            current = {"revision": config["revision"]}
            self.request("/model-dialogue", 403, current, auth=())
            self.request("/model-dialogue", 403, current, headers=())
            self.request("/model-dialogue", 400, {**current, "prompt": "private-marker"})
            with self.worker.testing_chat:
                self.request("/model-dialogue", 400, current)
            reply.assert_not_called()

    def test_dialogue_test_uses_isolated_history_and_reports_only_timings_and_match(self):
        cfg = self.request("/save", payload={"dialog": "model", "chat_key": CREDS["chat_key"]})
        def response(text):
            return json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        for answer, matched in [("栗子。", True), ("private-marker", False)]:
            with patch.object(settings.Endpoint, "post", side_effect=[response("记住了"), response(answer)]) as post:
                result = self.request("/model-dialogue", payload={"revision": cfg["revision"]})
                self.assertEqual(set(result), {"first_ms", "followup_ms", "matched"})
                self.assertIs(result["matched"], matched)
                first, second = (json.loads(c.args[2])["messages"] for c in post.call_args_list)
                self.assertEqual(len(first), 2)
                self.assertIn("栗子", first[1]["content"])
                self.assertEqual(second[:-2], first)
                self.assertEqual(second[-2], {"role": "assistant", "content": "记住了"})
                self.assertNotIn("栗子", second[-1]["content"])
        self.assertEqual(self.request("/settings"), cfg)
        self.spawn.assert_not_called()

    def test_dialogue_test_releases_lock_on_error_and_stops_after_changes(self):
        cfg = self.request("/save", payload={"dialog": "model"})
        data = {"revision": cfg["revision"]}
        with patch.object(settings.Endpoint, "post", return_value=b'invalid'):
            self.request("/model-dialogue", 400, data)
        with patch.object(settings.Models, "reply", side_effect=lambda _: self.worker.update({"dialog": "off"})) as reply:
            self.request("/model-dialogue", 400, data)
            self.assertEqual(reply.call_count, 1)
        self.assertFalse(self.worker.testing_chat.locked())

    def test_dialogue_test_uses_selected_streaming_protocol(self):
        cfg = self.request("/save", payload={"dialog": "model", "stream_chat": True})
        with patch.object(settings.Models, "reply_stream", side_effect=[["记住了"], ["栗", "子"]]) as reply:
            result = self.request("/model-dialogue", payload={"revision": cfg["revision"]})
        self.assertTrue(result["matched"])
        self.assertEqual(reply.call_count, 2)

    def prepare_probe(self, **changes):
        cfg = self.request("/save", payload={"dialog": "model", "mic": "in", "speaker": "out",
                                             "chat_key": CREDS["chat_key"], **changes})
        return {"revision": cfg["revision"]}

    def test_audio_probe_requires_admin_current_revision_and_fixed_request(self):
        old = self.request("/settings")["revision"]
        current = self.prepare_probe()
        for route in ("/audio-check", "/audio-cancel"):
            self.request(route, 404)
            self.request(route, 403, current, auth=())
            self.request(route, 403, current, headers=())
            self.request(route, 403, current, headers=(JSON, MARKER, ("Sec-Fetch-Site", "cross-site")))
        for invalid in [{}, {"revision": old}, {**current, "prompt": "private-marker"},
                        {**current, "volume": 100}, {**current, "mic": "private-marker"}]:
            self.request("/audio-check", 400, invalid)
        with self.worker.testing_chat:
            self.request("/audio-check", 400, current)
        self.spawn.assert_not_called()

    def test_audio_probe_requires_saved_devices_local_speech_and_preset(self):
        tokens = self.config / "tokens.txt"
        tokens.write_text("n 0\nǐ 1\nh 2\nǎo 3\nx 4\niǎo 5\nīng 6\nf 7\nēi 8\n")
        self.enterContext(patch("heybox.wakewords.TOKENS", tokens))
        for changes in ({"mic": ""}, {"speaker": ""}, {"dialog": "off"}, {"local_asr": False},
                        {"local_tts": False}, {"wake": ["你好小星"]}):
            with self.subTest(changes=changes):
                baseline = {"local_asr": True, "local_tts": True, "wake": settings.WORDS}
                current = self.prepare_probe(**{**baseline, **changes})
                self.request("/audio-check", 400, current)
                self.assertFalse(self.worker.testing_chat.locked())
        self.spawn.assert_not_called()

    def test_audio_probe_and_cancel_leave_live_assistant_alone(self):
        current = self.prepare_probe()
        self.request("/start", payload={})
        self.request("/audio-check", 400, current)
        self.assertTrue(self.request("/audio-cancel", payload={})["running"])
        self.spawn.assert_called_once()
        self.spawn.return_value.stdin.close.assert_not_called()
        self.spawn.return_value.kill.assert_not_called()
        self.request("/stop", payload={})

    def test_audio_probe_isolated_process_reports_aggregates_and_preserves_settings(self):
        current = self.prepare_probe(volume=62)
        before = settings.path().read_bytes()
        child = self.spawn.return_value
        child.returncode = child.poll.return_value = 0
        child.communicate.return_value = json.dumps(PROBE).encode(), None
        self.assertEqual(self.request("/audio-check", payload=current), PROBE)
        self.spawn.assert_called_once_with([sys.executable, "-m", "heybox.probe"], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        child.communicate.assert_called_once_with(timeout=95)
        child.kill.assert_not_called()
        self.assertFalse(self.request("/state")["running"])
        self.assertFalse(self.worker.testing_chat.locked())
        self.assertEqual(settings.path().read_bytes(), before)
        self.assertEqual(self.request("/settings")["revision"], current["revision"])

    def test_running_probe_excludes_edits_and_other_tests_and_discards_cancelled_result(self):
        current = self.prepare_probe()
        before = settings.path().read_bytes()
        started, released = threading.Event(), threading.Event()
        child = self.spawn.return_value

        def wait_for_cancel(timeout):
            started.set()
            released.wait(2)
            child.returncode = 0  # A valid but late result still belongs to the cancelled probe.
            return json.dumps(PROBE).encode(), None

        child.communicate.side_effect = wait_for_cancel
        child.kill.side_effect = released.set
        with ThreadPoolExecutor(max_workers=1) as client, patch.object(settings.Models, "reply") as reply:
            pending = client.submit(self.request, "/audio-check", 400, current)
            try:
                self.assertTrue(started.wait(1))
                state = self.request("/state")
                self.assertTrue(state["running"] and state["testing"])
                self.assertEqual(self.request("/start", payload={}), state)
                self.request("/save", 400, {**current, "volume": 99})
                self.request("/model-dialogue", 400, current)
                self.request("/audio-check", 400, current)
                self.request("/audio-cancel", 403, {}, auth=())
                child.kill.assert_not_called()
                self.assertFalse(self.request("/audio-cancel", payload={})["running"])
            finally:
                released.set()
            self.assertIn("停止", pending.result()["error"])
            reply.assert_not_called()
        self.spawn.assert_called_once()
        child.kill.assert_called_once()
        child.wait.assert_called_once()
        self.assertFalse(self.worker.testing_chat.locked())
        self.assertEqual(settings.path().read_bytes(), before)
        self.assertFalse(settings.pending_path().exists())

    def test_audio_probe_spawn_error_releases_locks_without_changing_settings(self):
        current = self.prepare_probe()
        before = settings.path().read_bytes()
        self.spawn.side_effect = OSError("private-marker")
        self.request("/audio-check", 500, current)
        self.assertIsNone(self.worker.probe)
        self.assertFalse(self.worker.testing_chat.locked())
        self.assertFalse(self.worker.edit.locked())
        self.assertEqual(settings.path().read_bytes(), before)

    def test_audio_probe_timeout_reaps_process_and_allows_retry(self):
        current = self.prepare_probe()
        child = self.spawn.return_value
        child.poll.return_value = -9
        child.communicate.side_effect = [subprocess.TimeoutExpired("private-marker", 95),
                                         (b"private-marker", None)]
        self.assertIn("超时", self.request("/audio-check", 400, current)["error"])
        child.kill.assert_called_once()
        self.assertEqual(child.communicate.call_count, 2)
        self.assertFalse(self.request("/state")["running"])
        child.returncode = child.poll.return_value = 0
        child.communicate.side_effect = None
        child.communicate.return_value = json.dumps(PROBE).encode(), None
        self.assertEqual(self.request("/audio-check", payload=current), PROBE)

    def test_audio_probe_rejects_invalid_or_private_child_output(self):
        current = self.prepare_probe()
        child = self.spawn.return_value
        for payload, exit_code in [(b"private-marker", 0), (PROBE, 1), ({}, 0),
                                   ({**PROBE, "private-marker": True}, 0),
                                   ({**PROBE, "peak": "private-marker"}, 0),
                                   ({**PROBE, "chat_ms": -1}, 0), ({**PROBE, "peak": 1.5}, 0),
                                   ({**PROBE, "peak": True}, 0), ({**PROBE, "chat_ok": 1}, 0)]:
            child.returncode = child.poll.return_value = exit_code
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            child.communicate.return_value = raw, None
            self.request("/audio-check", 400, current)
            self.assertIsNone(self.worker.probe)
            self.assertFalse(self.worker.testing_chat.locked())

    def test_v1_defaults_rollback_and_websocket_selection(self):
        cfg = self.request("/save", payload={"local_asr": False, "asr_key": CREDS["asr_key"]})
        self.assertTrue(cfg["settings"]["duplex"] and cfg["settings"]["aec"])
        self.assertNotIn("duplex", json.loads(settings.path().read_text()))
        for url in ("ws://example.com/", "ws://localhost:8080/?token=x", "ws://u@localhost/"):
            self.request("/save", 400, {"asr_url": url})
        self.request("/save", 400, {"chat_url": "ws://localhost:6006"})
        cfg = self.request("/save", payload={"asr_url": "ws://gpu.local:6006/"})
        self.assertNotIn("asr_key", cfg["saved"])
        models = settings.models(settings.load())
        self.assertTrue(models.online_asr)
        self.assertEqual(models.asr.base_url, "http://gpu.local:6006/")
        self.request("/save", 400, {"duplex": False})
        cfg = self.request("/save", payload={"duplex": False, "local_asr": True})
        self.assertFalse(cfg["settings"]["duplex"])
        self.assertFalse(settings.load()["duplex"])

    def test_require_single_admin_identity(self):
        self.assertEqual(self.request("/health", auth=()), b"ok")
        for auth in [(), ADMIN[:1], ADMIN[1:], (ADMIN[0], ("X-Trim-Isadmin", "false")),
                     (("X-Trim-Userid", "abc"), ADMIN[1]), ADMIN + ADMIN[:1], ADMIN + ADMIN[1:]]:
            with self.subTest(auth=auth):
                self.request("/settings?admin=true", 403, auth=auth)
                self.request("/start", 403, {"admin": True}, auth=auth)
        self.spawn.assert_not_called()
        for path in ["-extra/state", "/../settings.json", "/settings.json", "/settings/"]:
            self.request(path, 404)

    def test_post_requires_ui_headers(self):
        for headers in [(JSON,), (MARKER,), (MARKER, ("Content-Type", "text/plain")),
                        (JSON, MARKER, ("Sec-Fetch-Site", "cross-site")),
                        (JSON, MARKER, ("Sec-Fetch-Site", "same-site"))]:
            with self.subTest(headers=headers):
                self.request("/save", 403, {"autorun": True}, headers=headers)
        self.request("/save", 413, b"", length=32769)
        self.request("/save", 400, b'{"chat_key":"private-marker"')
        self.assertFalse(settings.path().exists())

    def test_secrets_never_returned_and_updates_are_scoped(self):
        self.assertFalse(self.request("/settings")["settings"]["autorun"])
        data = self.request("/save", payload={**CREDS, "music_username": "user", "volume": 58})
        self.assertEqual(set(data["saved"]), settings.SECRETS)
        self.assertTrue(settings.SECRETS.isdisjoint(data["settings"]))
        self.assertEqual(self.request("/settings"), data)
        self.assertEqual(stat.S_IMODE(settings.path().stat().st_mode), 0o600)
        self.request("/save", payload={"volume": 22, "wake": [settings.WORDS[-1]]})
        self.assertEqual(settings.load(), {**settings.DEFAULTS, **CREDS, "music_mode": "external", "music_username": "user",
                                           "volume": 22, "wake": [settings.WORDS[-1]]})
        data = self.request("/save", payload={"chat_url": "https://example.org/v1", "asr_key": ""})
        self.assertEqual(set(data["saved"]), {"tts_key", "music_password", "agent_key"})
        self.assertEqual(settings.load()["chat_key"], "")
        self.request("/save", payload={"music_username": "", "music_password": ""})
        self.assertEqual(set(self.request("/settings")["saved"]), {"tts_key", "agent_key"})

    def test_agent_is_opt_in_and_probe_uses_saved_target_only(self):
        self.request("/agent-check", 403, {}, auth=())
        self.request("/agent-check", 400, {})
        self.request("/save", 400, {"dialog": "openclaw"})
        self.request("/save", 400, {"dialog": "invalid"})
        self.request("/save", payload={"dialog": "openclaw", "agent_key": CREDS["agent_key"]})
        with patch.object(settings.Endpoint, "list_models", return_value=b'{"data":[{"id":"openclaw/heybox"}]}') as lookup, \
                patch.object(settings.Endpoint, "post") as post:
            self.request("/agent-check", payload={"agent_model": "openclaw/main"})
            lookup.assert_called_once()
            post.assert_not_called()
        self.request("/save", 400, {"agent_model": "openclaw/other"})
        self.request("/save", payload={"dialog": "off", "agent_url": "https://example.org/v1"})
        self.assertFalse(settings.load()["agent_key"])
        self.assertFalse(settings.load()["chat_key"])

    def test_legacy_wake_migration_preserves_settings_and_secrets(self):
        for legacy in ("你好小盒", "小盒小盒", "你好小音"):
            prior = dict(settings.DEFAULTS, wake=legacy, volume=20, chat_key=CREDS["chat_key"])
            settings.save(prior)
            previous = settings.path().read_bytes()
            result = self.request("/settings")
            self.assertEqual(result["words"], ["你好小飞", "小飞小飞"])
            self.assertEqual(result["settings"]["wake"], result["words"])
            self.assertEqual(settings.path().read_bytes(), previous)
            self.request("/save", payload={"volume": 22})
            self.assertEqual(settings.load(), dict(prior, wake=result["words"], volume=22))

    def test_custom_wake_save_and_rejection(self):
        tokens = self.config / "tokens.txt"
        tokens.write_text("n 0\nǐ 1\nh 2\nǎo 3\nx 4\niǎo 5\nīng 6\nf 7\nēi 8\n")
        self.enterContext(patch("heybox.wakewords.TOKENS", tokens))
        for words in (["你好小星"], settings.WORDS + ["你好小星"], ["小飞小飞"]):
            result = self.request("/save", payload={"wake": words})
            self.assertEqual(result["settings"]["wake"], words)
            self.assertEqual(self.request("/settings")["settings"]["wake"], words)
        previous = settings.path().read_bytes()
        for invalid in [[], [True], [{}], ["小"], ["你好 小飞"], ["星星@星星"], ["星星\n星星"],
                        ["你好小飞", "你好小菲"], ["你好小星", "星星你好"], ["甲乙丙丁戊己庚辛壬"],
                        ["你好小盒"], ["鿽鿽"], ["你好小飞", "你好小飞"]]:
            with self.subTest(invalid=invalid):
                response = self.request("/save", 400, {"wake": invalid})
                self.assertTrue(response["error"])
                self.assertEqual(settings.path().read_bytes(), previous)

    def test_rejected_settings_leave_previous_file_intact(self):
        self.request("/save", payload={"volume": 24})
        previous = settings.path().read_bytes()
        for changes in [[], {"unknown": "private-marker"}, {"autorun": 1}, {"volume": True},
                        {"volume": 0}, {"volume": 101}, {"mic": "x" * 2049}, {"wake": "unknown"},
                        {"voice": "  "}, {"chat_key": "private-marker\n"},
                        {"music_url": "https://example.org/?private-marker"},
                        {"tts_url": "http://example.org/v1"}, {"music_password": "private-marker"}]:
            with self.subTest(changes=changes):
                self.request("/save", 400, changes)
                self.assertEqual(settings.path().read_bytes(), previous)
        with patch.object(settings.os, "replace", side_effect=OSError("private-marker")):
            self.request("/save", 500, {"chat_key": "private-marker"})
        self.assertEqual(list(self.config.iterdir()), [settings.path()])
        self.assertEqual(settings.path().read_bytes(), previous)

    def test_no_queued_start_after_stop_during_a_long_operation(self):
        # Hold the same reservation as the music diagnostic. A late start could
        # otherwise open the microphone after another tab already stopped it.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.worker.edit:
                future = pool.submit(self.request, "/start", 400, {})
                self.assertFalse(self.request("/stop", payload={})["running"])
                self.assertIn("稍后", future.result(timeout=1)["error"])
        self.spawn.assert_not_called()

    def test_start_checks_saved_route_and_stop_counter_independently(self):
        def ticket():
            state = self.request("/state")
            return {k: state[k] for k in ("revision", "stops")}

        old = ticket()
        self.request("/save", payload={"volume": 17})
        self.request("/start", 400, old)
        current = ticket()
        self.request("/stop", payload={})
        self.assertEqual(current["revision"], ticket()["revision"])
        self.request("/start", 400, current)
        self.request("/start", 400, dict(ticket(), stops=True))
        self.request("/start", 400, dict(ticket(), extra=1))
        self.spawn.assert_not_called()
        self.assertTrue(self.request("/start", payload=ticket())["running"])
        self.request("/stop", payload={})

    def test_stop_wins_over_simultaneous_starts_with_the_same_ticket(self):
        # Four open panels may all have read the same state. A start can win
        # the lock first, but it must never outlive a stop for that snapshot.
        def send(gate, ticket, stop):
            gate.wait(timeout=5)
            if stop:
                self.worker.stop()
                return
            try:
                self.worker.start_from_panel(ticket)
            except server.PanelError:
                pass  # Already stopped or another start has the reservation.

        with ThreadPoolExecutor(max_workers=5) as pool:
            for i in range(25):
                gate = threading.Barrier(5)
                state = self.worker.status()
                ticket = {k: state[k] for k in ("revision", "stops")}
                jobs = [pool.submit(send, gate, ticket, n == i % 5) for n in range(5)]
                for job in jobs:
                    job.result(timeout=10)
                final = self.worker.status()
                self.assertFalse(final["running"])
                self.assertEqual(final["stops"], ticket["stops"] + 1)
                self.assertIsNone(self.worker.start_timer)
                with self.assertRaises(server.PanelError):
                    self.worker.start_from_panel(ticket)

    def test_microphone_controls_and_corrupt_settings(self):
        self.assertFalse(self.request("/state")["running"])
        self.assertTrue(self.request("/start", payload={})["running"])
        self.request("/start", payload={})
        self.spawn.assert_called_once()
        self.request("/save", 400, {"volume": 4})
        self.assertFalse(settings.path().exists())
        self.assertFalse(self.request("/stop", payload={})["running"])
        self.spawn.return_value.stdin.close.assert_called_once()
        self.request("/save", payload={"volume": 4})
        settings.path().write_text("private-marker")
        self.request("/settings", 400)
        self.request("/start", 400, {})
        self.spawn.assert_called_once()

    def test_device_and_bridge_failures_are_private(self):
        self.devices.return_value.stdout = b'{"mic":["USB"]}'
        self.assertEqual(self.request("/devices"), {"mic": ["USB"]})
        self.devices.side_effect = subprocess.TimeoutExpired("private-marker", 10)
        self.request("/devices", 400)
        self.request("/ping", 400, {})
        self.music.assert_not_called()
        self.request("/save", payload={"music_username": "user", **CREDS})
        self.music.return_value = b'{"subsonic-response":{"status":"ok"}}'
        self.assertEqual(self.request("/ping", payload={}), {"ok": True})
        self.music.assert_called_once_with("ping")
        self.music.return_value = b"private-marker"
        self.request("/ping", 400, {})
