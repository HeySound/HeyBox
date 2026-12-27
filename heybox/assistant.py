"""One wake, one command. Suspend music while listening and reading replies."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from time import sleep

from . import settings
from .audio import AudioError, Player, Recorder, Wake, cue, open_devices
from .harness import SpeakerHarness
from .models import ModelError
from .music import MusicError
from .speech_text import make_speakable


class Assistant:
    def __init__(self, config, player, status):
        self.models = settings.models(config)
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

    def turn(self, recorder):
        self.player.duck = True
        try:
            self.status("请在提示音后说话")
            self.player.say(cue())
            sleep(0.09)
            recorder.flush()
            audio = recorder.utterance()
            if not audio:
                return "没听清，请重新唤醒"
            self.status("正在识别")
            self.execute(self.models.transcribe(audio))
        except AudioError as error:
            return str(error)
        except (ModelError, MusicError) as error:
            try:
                self.player.say(cue(330))
            except AudioError:
                pass
            return str(error)
        finally:
            sleep(0.15)
            recorder.flush()
            self.player.duck = False
        return ""


class LiveAudio:
    """Own one playback stream across configuration changes between turns."""
    def __init__(self, config, status, devices):
        self.config = config
        self.status = status
        self.devices = devices
        self.player = Player(config["volume"])
        self.assistant = Assistant(config, self.player, status)
        self.wake = Wake(config["wake"])
        self.recorder = Recorder()
        open_devices(devices, config, self.recorder, self.player)

    def _reconnect(self, config):
        # Close even a partially opened pair before attempting the original devices.
        self.devices.close()
        recorder = Recorder()
        open_devices(self.devices, config, recorder, self.player)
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
            if "wake" in changed:
                wake = Wake(config["wake"])
            elif changed - {"autorun", "volume"}:
                wake.reset()
            assistant = self.assistant
            if changed - {"autorun", "volume", "wake", "mic", "speaker"}:
                assistant = Assistant(config, self.player, self.status)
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
            if assistant is not self.assistant:
                # Transfer only after the device switch succeeded. Track IDs are per account.
                assistant.harness.inherit(
                    self.assistant.harness, same_network="network" not in changed,
                    same_library=not changed.intersection({"music_url", "music_username", "music_password"}))
                self.assistant.harness.reset_dialog()
            if "volume" in changed:
                self.player.set_volume(config["volume"])
            # Never process buffered speech from an old device or provider in a new context.
            self.recorder.flush()
            self.config, self.wake, self.assistant = config, wake, assistant
            return True
        finally:
            if switching:
                self.player.duck = False

    def alert(self, message):
        self.player.duck = True
        try:
            self.player.say(cue())
            self.assistant.announce(message)
        finally:
            self.recorder.flush()
            self.wake.reset()
            self.player.duck = False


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
        while True:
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
                    session.alert(message)
            except (MusicError, ModelError, AudioError) as error:
                detail, prev = str(error), None
            state = ("音乐已暂停" if player.paused else "正在读取歌曲" if harness.pending is not None
                     else "等待唤醒" if player.song is None else "正在播放音乐")
            state += " · 音乐" + player.music_level()
            if (state, detail) != prev:
                status(state, detail)
                prev = (state, detail)
            try:
                frame = session.recorder.frame()
            except AudioError:
                if requests is not None and not requests.empty():
                    continue  # Allow an explicit switch away from a disconnected microphone.
                raise
            if requests is not None and not requests.empty():
                continue
            if session.wake.feed(frame):
                detail = session.assistant.turn(session.recorder)
                session.wake.reset()
                prev = None
