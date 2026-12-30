"""One active inference chain, one replaceable turn and continuous local keyword detection."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import queue
import re
import threading
from time import monotonic, sleep

from .audio import AudioError, MAX_FRAMES, OUTPUT_RATE, Player, cue
from .models import ModelError
from .music import DownloadCancel, MusicError
from .speech_text import make_speakable
from .turns import Turn


class PromptStream:
    """Decode on the producer thread. The playback callback never waits for audio."""

    def __init__(self, cancel):
        self.cancel = cancel
        self.ready = threading.Event()
        self._blocks = queue.Queue(maxsize=8)  # 800 ms at most, plus one partially rendered block.
        self._tail = bytearray()
        self._eof = False

    def _put(self, data):
        while not self.cancel.is_set():
            try:
                self._blocks.put(data, timeout=0.05)
                return
            except queue.Full:
                continue

    def write(self, packet):
        source = Player.decode(packet)
        while not self.cancel.is_set():
            try:
                samples = source.send(OUTPUT_RATE // 10)
            except StopIteration:
                return
            if not samples:
                return
            self._put(bytes(samples))
            self.ready.set()

    def finish(self):
        self._put(None)

    def send(self, count):
        size = count * 4  # stereo PCM16
        while not self._eof and len(self._tail) < size:
            try:
                part = self._blocks.get_nowait()
            except queue.Empty:
                break
            if part is None:
                self._eof = True
            else:
                self._tail.extend(part)
        if self.cancel.is_set() or (self._eof and not self._tail):
            raise StopIteration
        data = bytes(self._tail[:size])
        del self._tail[:size]
        return data


def _sentences(answer, words):
    """Only synthesize completed sentences and avoid saying our own wake words."""
    triggers = [r"[\W_]*".join(map(re.escape, word)) for word in words if word]
    forbidden = re.compile("|".join(triggers)) if triggers else None
    boundary = re.compile(r"[。！？!?；;]+")

    def clean(text):
        # Mask rather than delete. A wake phrase can span two sentences, so a
        # match found later must not shift the index of speech already sent.
        spoken = make_speakable(text)
        if forbidden:
            spoken = forbidden.sub(lambda m: " " * len(m[0]), spoken)
        return spoken

    def phrase(text):
        return " ".join(text.split()).lstrip("，、,:：")

    if isinstance(answer, str):
        text = phrase(clean(answer))
        if any(c.isalnum() for c in text):
            yield text
        return

    accumulated = ""
    sent = 0
    for fragment in answer:
        accumulated += fragment
        if len(accumulated) > 16384:
            raise ModelError("回答过长，请换个简短的问题")
        if not boundary.search(fragment):
            continue
        # Re-read the bounded prefix so tags and code fences spanning several
        # sentences stay private. Never speak fragments of an unfinished block.
        spoken = clean(accumulated)
        # Batch complete sentences received together into one TTS request.
        end = max((match.end() for match in boundary.finditer(spoken, sent)), default=sent)
        if end > sent:
            text = phrase(spoken[sent:end])
            sent = end
            if any(c.isalnum() for c in text):
                yield text
        if sent >= 160:
            return
    tail = phrase(clean(accumulated)[sent:])
    if any(c.isalnum() for c in tail):
        yield tail


class _Job:
    """All handoff queues belong exclusively to this turn, never to a later one."""

    def __init__(self, box, words, announcement):
        self.box = box
        self.words = words
        self.announcement = announcement
        self.stats = Turn() if announcement is None else None
        self.cancel = threading.Event()
        self.music_io = DownloadCancel(self.cancel)
        self.frames = queue.Queue(maxsize=MAX_FRAMES + 1)  # One utterance and an end marker.
        self.output = PromptStream(self.cancel)
        self.state = "正在识别"
        self.future = None

    def _input(self):
        while not self.cancel.is_set():
            try:
                frame = self.frames.get(timeout=0.05)
            except queue.Empty:
                continue
            if frame is None:
                return
            yield frame

    def _status(self, state):
        self.state = state

    def produce(self):
        models = self.box.models
        answer = self.announcement
        if answer is None:
            text = models.transcribe_stream(self._input(), cancel=self.cancel)
            if self.cancel.is_set():
                return
            if not text or not text.strip():
                raise ModelError("没有识别到指令，请再试一次")
            self.stats.recognized()
            # Only the owner thread publishes status. A late result from a
            # cancelled turn must not replace the current listening state.
            harness = self.box.harness
            previous, harness.status = harness.status, self._status
            try:
                answer = harness.handle(text, cancel=self.cancel, stream=True, music_io=self.music_io)
            finally:
                harness.status = previous
                self.stats.route = harness.route
        if answer is None or self.cancel.is_set():
            return
        for sentence in _sentences(answer, self.words):
            if self.cancel.is_set():
                return
            self.state = "正在合成回答"
            for packet in models.speak_stream(sentence, cancel=self.cancel):
                if self.cancel.is_set():
                    return
                self.output.write(packet)
            if self.cancel.is_set():
                return
        if not self.output.ready.is_set():
            raise ModelError("回答中没有可朗读的内容")
        self.output.finish()


class DuplexTurn:
    """The microphone thread alone starts or interrupts playback and accepts wake events."""

    def __init__(self, assistant, recorder, wake):
        self.box, self.recorder, self.wake = assistant, recorder, wake
        self.player = assistant.player
        self.active = None

    def _start(self, job, worker):
        # Don't pile up tasks behind a slow model. A newer interruption simply
        # discards the waiting turn, including its short-lived input queue.
        if job.future is None and (self.active is None or self.active.done()):
            self.active = job.future = worker.submit(job.produce)

    def _capture(self, job, worker):
        if job.announcement is not None:
            self.box.status("正在提醒")
            self.player.say(cue())
            sleep(0.09)
            self.recorder.flush()
            return True
        if self.box.local_asr:
            self.recorder.prime(self.wake)
        self.box.listen(self.recorder)
        heard = False
        for frame in self.recorder.speech_frames():
            heard = True
            self._start(job, worker)
            job.frames.put_nowait(frame)
        job.stats.captured(self.recorder)
        job.frames.put_nowait(None)
        return heard

    def _monitor(self, job, worker):
        echo = getattr(self.recorder, "echo", None)
        interrupted = False
        try:
            completed = self._wait_for_output(job, worker, echo)
            interrupted = not completed and self.box.local_asr
            return completed
        finally:
            if echo is not None:
                echo.monitor_wake(False, interrupted=interrupted)

    def _wait_for_output(self, job, worker, echo):
        self.wake.reset()
        deadline = monotonic() + 120
        previous = None
        started = False
        while True:
            self._start(job, worker)
            if job.future is not None and job.future.done():
                job.future.result()
                if not job.output.ready.is_set() or (started and self.player.done.is_set()):
                    return True
            if not started and job.output.ready.is_set():
                self.player.start_prompt(job.output)
                if echo is not None:
                    echo.monitor_wake(True)
                started = True
            state = "正在回答" if started else job.state
            if state != previous:
                self.box.status(state)
                previous = state
            if monotonic() > deadline:
                raise AudioError("语音服务超时，请重试")
            if self.wake.feed(self.recorder.frame()):
                return False

    def run(self, announcement=None):
        self.player.duck = True
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="heybox-turn") as worker:
                while True:
                    job = _Job(self.box, self.wake.words, announcement)
                    completed = False
                    result = "处理失败"
                    try:
                        if not self._capture(job, worker):
                            result = "未收到语音"
                            return "没听清，请重新唤醒"
                        completed = self._monitor(job, worker)
                        result = "已处理" if completed else "已打断"
                        if completed:
                            return ""
                    except AudioError:
                        result = "音频异常"
                        raise
                    except MusicError:
                        result = "音乐处理失败"
                        raise
                    except ModelError:
                        if job.stats is not None and job.stats.route == "待识别":
                            result = "识别未完成"
                        raise
                    finally:
                        if not completed:
                            job.cancel.set()
                            # Wake a stalled library lookup or transfer immediately so
                            # the replacement command can use the single worker.
                            job.music_io.cancel()
                            self.player.interrupt()
                        if job.stats is not None:
                            job.stats.send(self.box.status, result)
                    # Only a fresh keyword starts a replacement command.
                    announcement = None
        except AudioError as error:
            return str(error)
        except (ModelError, MusicError) as error:
            with suppress(AudioError):
                self.player.say(cue(330))
            return str(error)
        except Exception:
            return "语音处理异常，请重新唤醒"
        finally:
            sleep(0.15)
            self.recorder.flush()
            self.wake.reset()
            self.player.duck = False
