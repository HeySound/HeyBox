"""Bounded speaker actions and short-lived dialogue, independent of the audio device."""
import re
from time import monotonic

from . import settings, skills
from .models import ModelError
from .music import MusicError
from .volume import parse_volume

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


class SpeakerHarness:
    """Only the user's actual utterance can select an action. Replies are plain speech."""

    def __init__(self, config, models, player, status):
        self.mode = config["dialog"]
        self.agent = settings.agent(config)
        self.models = models
        self.music = settings.music(config) if config["music_username"] else None
        self.player = player
        self.status = status
        self.tracks = []
        self.index = 0
        self._volume_until = 0

    def reset_dialog(self):
        self.models.reset()
        if self.agent:
            self.agent.reset()

    def handle(self, text):
        now = monotonic()
        adjustment = parse_volume(text, followup=now < self._volume_until)
        self._volume_until = 0
        if adjustment:
            self._volume_until = now + 30
            return self.player.adjust_music(adjustment)
        phrase = "".join(text.split()).strip("，,。.！!？?")
        if re.fullmatch(r"(?:(?:现在|当前)的?)?(?:音乐的?)?音量是?多少|当前音量", phrase):
            self._volume_until = now + 30
            level = self.player.music_level()
            if level.endswith("%"):
                return "音乐音量是百分之" + level[:-1] + "。"
            return "音乐已静音。"
        if phrase in ("结束对话", "重新开始对话", "新对话", "开启新对话"):
            self.reset_dialog()
            return
        answer = skills.answer(phrase, player=self.player, mode=self.mode, music_ready=self.music is not None)
        if answer is not None:
            return answer
        action, query = intent(text)
        if action != "chat":
            self._control(action, query)
            return
        if self.mode == "off":
            return skills.GUIDANCE
        if self.agent:
            question = re.sub(r"^问助手[\s，,。：:？！?!]*", "", query.strip())
            if not query.strip().startswith("问助手") or not any(c.isalnum() for c in question):
                raise ModelError("向 OpenClaw 提问时请先说“问助手”")
            self.status("正在询问助手")
            return self.agent.reply(question)
        self.status("正在思考")
        return self.models.reply(query)

    def _control(self, action, query):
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
