"""One wake, one command. Suspend music while listening and reading replies."""
from contextlib import ExitStack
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


def run(config, status):
    recorder, player = Recorder(), Player(config["volume"])
    assistant = Assistant(config, player, status)
    wake = Wake(config["wake"])
    with ExitStack() as stack:
        open_devices(stack, config, recorder, player)
        prev = None
        detail = ""
        while True:
            if player.error:
                detail, player.error = player.error, None
            state = "等待唤醒" if player.song is None else (
                "音乐已暂停" if player.paused else "正在播放音乐")
            state += " · 音乐" + player.music_level()
            if (state, detail) != prev:
                status(state, detail)
                prev = (state, detail)
            if wake.feed(recorder.frame()):
                detail = assistant.turn(recorder)
                wake.reset()
                prev = None
