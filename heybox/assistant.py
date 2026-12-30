"""Keep music suspended through one or more keyword-interrupted turns."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from time import sleep

from . import settings
from .audio import AudioError, Player, Recorder, Wake, cue, open_devices
from .duplex import DuplexTurn
from .harness import SpeakerHarness
from .models import ModelError
from .music import MusicError
from .speech_text import make_speakable
from .turns import Turn


class Assistant:
    def __init__(self, config, player, status):
        self.models = settings.models(config)
        self.local_asr = config["local_asr"]
        self.player = player
        self.status = status
        self.harness = SpeakerHarness(config, self.models, player, status)

    def execute(self, text):
        answer = self.harness.handle(text)
        if answer is None:
            return
        self.announce(answer)

    def announce(self, answer):
        spoken = make_speakable(answer)
        if not spoken:
            raise ModelError("回答中没有可朗读的内容")
        self.status("正在合成回答")
        speech = self.models.speak(spoken)
        self.status("正在回答")
        self.player.say(speech)

    def listen(self, recorder):
        if self.local_asr:
            self.status("正在聆听")
            # Capture runs on its own callback. Keep every frame that arrives
            # during the optional cue, including the beginning of a command.
            if recorder.need_cue():
                self.player.say(cue())
        else:
            # External ASR only receives speech captured after the cue.
            self.status("请在提示音后说话")
            self.player.say(cue())
            sleep(0.09)
            recorder.flush()

    def turn(self, recorder):
        self.player.duck = True
        stats = Turn()
        result = "处理失败"
        try:
            self.listen(recorder)
            audio = recorder.utterance()
            stats.captured(recorder)
            if not audio:
                result = "未收到语音"
                return "没听清，请重新唤醒"
            self.status("正在识别")
            text = self.models.transcribe(audio)
            stats.recognized()
            try:
                self.execute(text)
            finally:
                stats.route = self.harness.route
            result = "已处理"
        except AudioError as error:
            result = "音频异常"
            return str(error)
        except (ModelError, MusicError) as error:
            if isinstance(error, MusicError):
                result = "音乐处理失败"
            elif stats.route == "待识别":
                result = "识别未完成"
            try:
                self.player.say(cue(330))
            except AudioError:
                pass
            return str(error)
        finally:
            sleep(0.15)
            recorder.flush()
            self.player.duck = False
            stats.send(self.status, result)
        return ""


class LiveAudio:
    """Keep capture live and borrow the speaker only while producing sound."""
    def __init__(self, config, status, devices):
        self.config = config
        self.status = status
        self.devices = devices
        self.player = Player(config["volume"])
        self.assistant = Assistant(config, self.player, status)
        self.assistant.models.prepare_asr()
        self.wake = Wake(config["wake"], boost=config["wake_boost"], keep_tail=config["local_asr"])
        self.recorder = Recorder()
        self.echo = None
        self._open(config, self.recorder)
        self._active_voice = None
        self._choose_voice()

    def _choose_voice(self):
        # Keep the saved preference. In duplex mode an inactive canceller
        # can make the new voice mask a second wake during playback.
        voice = self.config.get("local_voice", "vits") if self.config.get("local_tts") else None
        if voice and self.config.get("duplex") and (self.echo is None or not self.echo.active):
            voice = "vits"
        if self._active_voice and voice != self._active_voice and voice != "vits":
            from .local import release_vits
            release_vits()
        if self._active_voice == "luchuan" and voice != "luchuan":
            from .mili import worker
            worker.close()
        self._active_voice = voice
        self.assistant.models.local_voice = voice or "vits"

    def _close_echo(self):
        if self.echo is not None:
            self.player.set_echo(None)
            self.recorder.echo = None
            self.echo.close()
            self.echo = None

    def _set_echo(self, config, recorder):
        self._close_echo()
        if config.get("duplex") and config.get("aec", True):
            try:
                from .echo import EchoCanceller
                self.echo = EchoCanceller()
            except (ImportError, OSError):
                return
            if self.echo.active:
                recorder.echo = self.echo
                self.player.set_echo(self.echo)

    def _open(self, config, recorder):
        self.devices.callback(self._close_echo)
        open_devices(self.devices, config, recorder, self.player, on_demand=True)
        self._set_echo(config, recorder)

    def _reconnect(self, config):
        # Close even a partially opened pair before attempting the original devices.
        self.devices.close()
        recorder = Recorder()
        self._open(config, recorder)
        recorder.frame()  # A driver may report success without delivering samples.
        self.recorder = recorder

    def reload(self):
        try:
            config = settings.load(candidate=True)
            changed = {key for key, value in config.items() if self.config.get(key) != value}
            if not changed - {"autorun"}:
                self.config = config
                return True
            wake = self.wake
            if changed.intersection({"wake", "wake_boost", "local_asr"}):
                wake = Wake(config["wake"], boost=config["wake_boost"], keep_tail=config["local_asr"])
            elif changed - {"autorun", "volume"}:
                wake.reset()
            assistant = self.assistant
            if changed - {"autorun", "volume", "wake", "wake_boost", "mic", "speaker", "duplex", "aec",
                          "local_voice"}:
                assistant = Assistant(config, self.player, self.status)
                if "local_asr" in changed:
                    assistant.models.prepare_asr()
        except Exception:
            return False  # Driver and provider exceptions may contain private configuration.

        switching = bool(changed.intersection({"mic", "speaker"}))
        if switching:
            self.player.duck = True
        try:
            if switching:
                try:
                    self._reconnect(config)
                except Exception:
                    try:
                        self._reconnect(self.config)
                    except Exception:
                        raise AudioError("新旧音频设备均不可用，请检查连接和权限") from None
                    return False
            elif changed.intersection({"duplex", "aec"}):
                self._set_echo(config, self.recorder)
            if assistant is not self.assistant:
                # Transfer only after the device switch succeeded. Track IDs are per account.
                assistant.harness.inherit(
                    self.assistant.harness, same_network="network" not in changed,
                    same_library=not changed.intersection({"music_mode", "music_url", "music_username", "music_password"}))
                self.assistant.harness.reset_dialog()
            if "volume" in changed:
                self.player.set_volume(config["volume"])
            # Never process buffered speech from an old device or provider in a new context.
            self.recorder.flush()
            self.config, self.wake, self.assistant = config, wake, assistant
            self._choose_voice()
            return True
        finally:
            if switching:
                self.player.duck = False
            # Use the committed configuration, including when an attempted
            # switch preloaded ASR but a new device failed and we rolled back.
            if "local_asr" in changed and not self.config["local_asr"]:
                from .local import recognizer
                recognizer.cache_clear()

    def alert(self, message):
        self.player.duck = True
        try:
            self.player.say(cue())
            self.assistant.announce(message)
        finally:
            self.recorder.flush()
            self.wake.reset()
            self.player.duck = False

    def converse(self, announcement=None):
        self._choose_voice()  # An active DSP may have shut down since the previous turn.
        if self.config.get("duplex"):
            return DuplexTurn(self.assistant, self.recorder, self.wake).run(announcement)
        if announcement is not None:
            self.alert(announcement)
            return ""
        if self.assistant.local_asr:
            self.recorder.prime(self.wake)
        detail = self.assistant.turn(self.recorder)
        self.wake.reset()
        return detail


def run(config, status, requests=None):
    with ExitStack() as lifetime:
        downloads = lifetime.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix="heybox-music"))
        session = LiveAudio(config, status, lifetime.enter_context(ExitStack()))
        # Device handovers close their own stack. Cancel only the current
        # harness at worker exit, before waiting for the download thread.
        lifetime.callback(lambda: session.assistant.harness.cancel_pending())
        player = session.player
        prev = None
        detail = ""
        idle_frames = 0
        while True:
            player.release_idle()
            # Roughly every five seconds, only between turns. No timer thread,
            # no locking on the audio callback and no cold ASR after idle.
            idle_frames += 1
            if idle_frames >= 250:
                idle_frames = 0
                if session.config.get("local_tts"):
                    from .local import release_idle
                    release_idle(session._active_voice)
            if requests is not None and not requests.empty():
                acknowledge = requests.get_nowait()
                success = False
                try:
                    success = session.reload()
                finally:
                    acknowledge(success)
                detail = "" if success else "更改未生效，正在使用原设置"
                prev = None
                continue
            if player.error:
                detail, player.error = player.error, None
            harness = session.assistant.harness
            try:
                harness.advance(downloads)
                message = harness.timers.due()
                if message:
                    prev = None
                    detail = session.converse(message)
            except (MusicError, ModelError, AudioError) as error:
                detail, prev = str(error), None
            # A successful driver start doesn't guarantee input samples. Only
            # publish readiness after a frame arrives, and keep it for wake.
            try:
                frame = session.recorder.frame()
            except AudioError:
                if requests is not None and not requests.empty():
                    continue  # Allow an explicit switch away from a disconnected microphone.
                raise
            if requests is not None and not requests.empty():
                continue
            state = ("音乐已暂停" if player.paused else "正在读取歌曲" if harness.pending is not None
                     else "等待唤醒" if player.song is None else "正在播放音乐")
            state += " · 音乐" + player.music_level()
            if player.output_released:
                state += " · 已释放音箱"
            notice = detail
            if (not notice and session.config.get("duplex") and session.config.get("aec")
                    and (session.echo is None or not session.echo.active)):
                notice = "WebRTC 回声消除不可用，正在使用原始输入。请检查运行库或关闭软件回声消除。"
                if session.config.get("local_tts") and session.config.get("local_voice") == "luchuan":
                    notice = "WebRTC 回声消除不可用，全双工播报已改用原声。"
            if (state, notice) != prev:
                status(state, notice)
                prev = (state, notice)
            if session.wake.feed(frame):
                detail = session.converse()
                prev = None
