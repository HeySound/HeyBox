"""Speech loop and local-only music intent routing."""
import re
from contextlib import ExitStack
from time import sleep

from . import settings
from .audio import AudioError, Player, Recorder, Wake, cue, open_devices
from .models import ModelError
from .music import MusicError

COMMANDS = {
    "暂停": "pause", "暂停音乐": "pause", "暂停播放": "pause", "先停一下": "pause",
    "继续播放": "resume", "恢复播放": "resume", "继续放歌": "resume", "继续": "resume",
    "停止播放": "stop", "停止音乐": "stop", "停止": "stop", "关掉音乐": "stop", "别放了": "stop",
    "下一首": "next", "换一首": "next", "切歌": "next", "上一首": "prev",
}


def intent(text):
    phrase = re.sub(r"^(?:请)?(?:帮我|给我|麻烦)?", "", text.strip()).strip(" ，,.。？！?!")
    command = COMMANDS.get(phrase.replace(" ", ""))
    if command:
        return command, ""
    match = re.fullmatch(r"(?:播放|我想听|来一首|放一首|点播|放个|放首|点一首)\s*(.+)", phrase)
    if match:
        return "play", match[1].strip()
    return "chat", text


class Assistant:
    def __init__(self, config, player, status):
        self.models = settings.models(config)
        self.music = settings.music(config) if config["music_username"] else None
        self.player = player
        self.status = status
        self.tracks = []
        self.index = 0

    def execute(self, text):
        action, query = intent(text)
        if action == "chat":
            self.status("正在思考")
            answer = self.models.reply(query)
            self.status("正在合成回答")
            speech = self.models.speak(answer)
            self.status("正在回答")
            self.player.say(speech)
            return
        if action == "stop":
            self.player.stop()
            self.tracks.clear()
            return
        if action in ("pause", "resume"):
            if self.player.song is None:
                raise MusicError("当前没有可以控制的音乐")
            self.player.paused = action == "pause"
            return
        if self.music is None:
            raise MusicError("请先配置飞牛音乐的音桥账号")
        if action == "play":
            self.status("正在搜索飞牛音乐")
            tracks, index = self.music.search(query), 0
            if not tracks:
                raise MusicError("曲库里没有找到这首歌")
        else:
            if len(self.tracks) < 2:
                raise MusicError("本次搜索没有其他曲目")
            tracks = self.tracks
            index = (self.index + (1 if action == "next" else -1)) % len(tracks)
        self.status("正在读取歌曲")
        self.player.play(self.music.download(tracks[index]))
        self.tracks, self.index = tracks, index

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
            if (state, detail) != prev:
                status(state, detail)
                prev = (state, detail)
            if wake.feed(recorder.frame()):
                detail = assistant.turn(recorder)
                wake.reset()
                prev = None
