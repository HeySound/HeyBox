"""Bounded speaker actions and short-lived dialogue, independent of the audio device."""
from concurrent.futures import Future
import re
from time import monotonic
from threading import Event
from typing import NamedTuple

from . import settings, skills, weather
from .models import ModelError
from .music import CatalogReads, DownloadCancel, MusicError
from .timers import Timers
from .volume import parse_volume

COMMANDS = {
    "暂停": "pause", "暂停音乐": "pause", "暂停播放": "pause", "先停一下": "pause",
    "继续播放": "resume", "恢复播放": "resume", "继续放歌": "resume", "继续": "resume",
    "停止播放": "stop", "停止音乐": "stop", "停止": "stop", "关掉音乐": "stop", "别放了": "stop",
    "下一首": "next", "换一首": "next", "切歌": "next", "上一首": "prev",
    "下一首歌": "next", "上一首歌": "prev", "换一首歌": "next",
    "暂停一下": "pause", "停一下": "pause", "音乐暂停": "pause", "继续放": "resume",
    "音乐暂停一下": "pause", "暂停一下音乐": "pause", "暂停播放音乐": "pause",
    "继续播放音乐": "resume", "恢复播放音乐": "resume", "音乐继续": "resume",
    "音乐继续播放": "resume", "继续放音乐": "resume", "换首歌": "next", "换一首音乐": "next",
    "终止": "stop", "停歌": "stop", "别再放了": "stop", "不要放了": "stop", "不听了": "stop",
    "单曲循环": "repeat", "循环播放这首歌": "repeat", "列表循环": "loop",
    "取消单曲循环": "normal", "取消循环": "normal", "顺序播放": "normal",
    "放歌": "random", "放点音乐": "random", "来点音乐": "random", "播放音乐": "random",
    "随机播放": "random", "随机播放音乐": "random", "随便放点音乐": "random",
    "播放点音乐": "random", "播放一首歌": "random", "播放歌曲": "random", "放一首歌": "random",
    "随便放首歌": "random", "随机放歌": "random", "放首歌": "random", "放音乐": "random",
}

# Only complete, generic music requests are random. Do not strip particles
# from titles or use a fuzzy match on an arbitrary user question.
_RANDOM = re.compile(
    r"(?:随便|随机)?(?:播放|放|来|我?想听听?)"
    r"(?:一?点儿?|一?些|几首|一?首|一手|一?下)?(?:音乐(?:音乐)?|歌曲|歌)(?:听听)?[吧呀啊]?"
)
_NOT_A_TITLE = re.compile(
    # ASR can hear 是 as 事 during a spoken interruption. Only match a full
    # question here. Never replace characters in a title or a chat prompt.
    r"(?:播放|我想听听?|放)(?:一下)?(?:音乐|歌曲|歌)(?:的?意思是什么|[是事]?什么意思|有什么(?:用|好处)|"
    r"会.+[吗么]|为什么.+|怎么.+|可以吗|吗|了吗|怎么回事)"
    r"|我想听听?(?:故事|笑话|童话|寓言|鬼故事)[吧呀啊]?"
    r"|我想听听?(?:一?个|一?段|一些)(?:故事|笑话|童话|寓言|鬼故事).*"
)


def intent(text):
    phrase = re.sub(r"^(?:请|麻烦)?[，,\s]*(?:帮我|给我)?", "", text.strip()).strip(" ，,.。？！?!")
    short = "".join(phrase.split())
    command = COMMANDS.get(short.removesuffix("吧"))
    if command:
        return command, ""
    if _RANDOM.fullmatch(short):
        return "random", ""
    if _NOT_A_TITLE.fullmatch(short):
        return "chat", text
    # “放一下手机会缓解眼疲劳吗” is a question. Do not forward it to music search.
    if short.startswith("放一下") and (short.endswith(("吗", "么", "呢", "嘛")) or
                                        text.rstrip().endswith(("?", "？"))):
        return "chat", text
    if re.fullmatch(r"(?:(?:把|将)?(?:音乐|歌曲|歌|这首歌)(?:关(?:掉|闭|了)?|停(?:下|掉|止|了)?|终止)"
                    r"|(?:停止|结束|终止|关掉|关闭|关|停掉|停下)(?:播放)?(?:音乐|歌曲|歌|放歌|播放|这首歌))"
                    r"(?:了|吧)?", short):
        return "stop", ""
    if re.fullmatch(r"(?:播放|我想听|放一下|放)(?:我的?)?(?:收藏|喜欢)的?(?:音乐|歌|歌曲|歌单)?吧?", short):
        return "favorites", ""
    playlist = re.fullmatch(r"(?:播放|我想听|放一下|放)(?:我的)?歌单[，,：:\s]*(.+)", phrase)
    if playlist:
        return "playlist", playlist[1].strip()
    match = re.fullmatch(r"(?:播放|我想听|来一首|放一首|点播|放个|放首|点一首|放几首|来几首|放一下)\s*(.+)", phrase)
    if match:
        return "play", match[1].strip()
    return "chat", text


class _Pending(NamedTuple):
    index: int
    future: Future
    token: DownloadCancel


class SpeakerHarness:
    """Only the user's actual utterance can select an action. Replies are plain speech."""

    def __init__(self, config, models, player, status):
        self.mode = config["dialog"]
        self._local_titles = config["local_tts"]
        self._wake_words = tuple(config["wake"])
        self._selection = None
        self.route = "本地指令"
        self.agent = settings.agent(config)
        self.models = models
        configured = config["music_mode"] == "builtin" or config["music_username"]
        self.music = settings.music(config) if configured else None
        self.player = player
        self.status = status
        self.tracks = []
        self.index = 0
        self._volume_until = 0
        self.weather = weather.Weather(config["weather_city"], config["network"])
        self.timers = Timers()
        self.order = "single"
        self.pending = None

    def inherit(self, previous, *, same_library, same_network):
        self.timers = previous.timers
        if same_library:
            self.tracks, self.index, self.order = previous.tracks, previous.index, previous.order
            self._selection = previous._selection
            if same_network:
                self.pending, previous.pending = previous.pending, None
            elif previous.pending is not None:
                previous.cancel_pending()
                self.player.finished.set()
        else:
            previous.cancel_pending()
            if self.player.song is None:
                self.player.stop()
                self.timers.sleep = None

    def _playing(self):
        return (self.player.song is not None or self.pending is not None
                or (bool(self.tracks) and self.player.finished.is_set()))

    def cancel_pending(self):
        if self.pending is not None:
            pending, self.pending = self.pending, None
            pending.token.cancel()
            pending.future.cancel()

    def advance(self, executor):
        """Called between microphone frames. Only the audio worker may commit a track."""
        if self.timers.sleep is not None and monotonic() >= self.timers.sleep:
            self._control("stop", "")
            return
        if not self.tracks or self.player.paused:
            return
        if self.pending is not None:
            if self.pending.future.done():
                pending, self.pending = self.pending, None
                self._selection = self.player.play(pending.future.result())
                self.index = pending.index
            return
        if not self.player.finished.is_set():
            return
        self.player.finished.clear()
        index = self.index if self.order == "repeat" else self.index + 1
        if self.order == "loop":
            index %= len(self.tracks)
        if self.order == "single" or index >= len(self.tracks):
            self.timers.sleep = None
            return
        token = DownloadCancel()
        future = executor.submit(self.music.download, self.tracks[index], cancel=token)
        self.pending = _Pending(index, future, token)

    def reset_dialog(self):
        self.models.reset()
        if self.agent:
            self.agent.reset()

    def _now_playing(self):
        if self.pending is not None:
            return "正在读取下一首歌。"
        if self.player.song is None:
            return "当前没有播放音乐。"
        if not self._local_titles or self.models.local_tts is not True:
            return "请切换到内置语音合成后再问歌名。"
        # Never feed library fields to a remote voice, agent or language model.
        # Check the decoder identity after a device switch, end or failed skip.
        if (self._selection is not None and self._selection is self.player.selection
                and 0 <= self.index < len(self.tracks)):
            title = self.tracks[self.index].title.strip()
            # The bundled Mandarin voice skips Latin words. Do not announce
            # partial names or invite its lexicon to log arbitrary metadata.
            if re.fullmatch(r"[\u4e00-\u9fa50-9 ·（）()\-]{1,48}", title):
                plain = "".join(c for c in title if c.isalnum())
                if plain and not any(word in plain for word in self._wake_words):
                    spoken = re.sub(r"[ ·（）()\-]+", "，", title).strip("，")
                    return "这首歌叫，" + spoken + "。"
        return "暂时无法确认歌名。"

    def handle(self, text, *, cancel=None, stream=False, music_io=None):
        self.route = "本地指令"
        if cancel is not None and cancel.is_set():
            return
        now = monotonic()
        adjustment = parse_volume(text, followup=now < self._volume_until)
        self._volume_until = 0
        if adjustment:
            self.route = "音乐控制"
            self._volume_until = now + 30
            return self.player.adjust_music(adjustment)
        phrase = "".join(text.split()).strip("，,。.！!？?")
        if skills.wants_title(phrase):
            return self._now_playing()
        if re.fullmatch(r"(?:(?:现在|当前)的?)?(?:音乐的?)?(?:音量是?多少|声音多大|声音大小)|当前音量", phrase):
            self._volume_until = now + 30
            level = self.player.music_level()
            if level.endswith("%"):
                return "音乐音量是百分之" + level[:-1] + "。"
            return "音乐已静音。"
        if phrase in ("结束对话", "重新开始对话", "新对话", "开启新对话"):
            self.reset_dialog()
            return
        timer = self.timers.command(phrase, self._playing())
        if timer:
            return timer
        forecast = weather.parse(phrase)
        if forecast and (self.weather.default_city or self.mode == "off"):
            self.route = "天气"
            if self.weather.default_city:
                self.status("正在查询天气")
            return self.weather.report(*forecast)
        answer = skills.answer(phrase, player=self.player, mode=self.mode,
                               music_ready=self.music is not None and self.music.configured(),
                               pending=self.pending is not None)
        if answer is not None:
            return answer
        action, query = intent(text)
        if action != "chat":
            self.route = ("随机点歌" if action == "random" else "曲库点歌"
                          if action in {"play", "favorites", "playlist"} else "音乐控制")
            self._control(action, query, cancel=cancel, music_io=music_io)
            return
        if self.mode == "off":
            self.route = "未匹配"
            return skills.GUIDANCE
        if self.agent:
            self.route = "助手"
            question = re.sub(r"^问助手[\s，,。：:？！?!]*", "", query.strip())
            if not query.strip().startswith("问助手") or not any(c.isalnum() for c in question):
                raise ModelError("向 OpenClaw 提问时请先说“问助手”")
            self.status("正在询问助手")
            answer = self.agent.reply(question)
            if cancel is not None and cancel.is_set():
                self.agent.reset()
                return
            return answer
        self.route = "AI 问答"
        self.status("正在思考")
        if stream:
            return self.models.reply_stream(query, cancel=cancel if cancel is not None else Event())
        return self.models.reply(query)

    def _control(self, action, query, *, cancel=None, music_io=None):
        if cancel is not None and cancel.is_set():
            return
        if action == "stop":
            self.cancel_pending()
            self.player.stop()
            self._selection = None
            self.tracks = []
            self.index, self.order, self.timers.sleep = 0, "single", None
            return
        if action in ("repeat", "loop", "normal"):
            if not self.tracks or not self._playing():
                raise MusicError("请先播放音乐")
            self.order = action
            if self.pending is not None:
                self.cancel_pending()
                self.player.finished.set()
            return
        if action in ("pause", "resume"):
            if not self._playing():
                raise MusicError("当前没有可以控制的音乐")
            if action == "pause":
                self.player.paused = True
            else:
                self.player.resume()
            return
        if self.music is None:
            raise MusicError("请先配置飞牛音乐的音桥账号")
        if self.pending is not None:
            self.cancel_pending()
            self.player.finished.set()  # Keep the old queue eligible if the new selection fails.
        order = self.order
        if action in ("play", "random", "favorites", "playlist"):
            self.status("正在搜索飞牛音乐")
            catalog = CatalogReads(self.music, cancel=music_io)
            index = 0
            order = "normal"
            if action == "random":
                tracks = catalog.read("random_songs")
            elif action == "favorites":
                tracks = catalog.read("favorites")
            elif action == "playlist":
                tracks = catalog.read("playlist", query)
            else:
                tracks = catalog.read("search", query)
                if not query.endswith(("的歌", "的歌曲", "的音乐")):
                    order = "single"
            if not tracks:
                raise MusicError("曲库里没有找到这首歌" if action == "play" else "没有找到可播放的曲目")
        else:
            if len(self.tracks) < 2:
                raise MusicError("本次搜索没有其他曲目")
            tracks = self.tracks
            index = (self.index + (1 if action == "next" else -1)) % len(tracks)
        if cancel is not None and cancel.is_set():
            return
        self.status("正在读取歌曲")
        if cancel is None:
            song = self.music.download(tracks[index])
        else:
            song = self.music.download(tracks[index], cancel=music_io or DownloadCancel(cancel))
            if cancel.is_set():
                return
        self._selection = self.player.play(song)
        self.tracks, self.index, self.order = tracks, index, order
