import unittest
from unittest.mock import Mock
import numpy as np
from heybox.audio import Recorder
from heybox.echo import EchoCanceller


class EchoTests(unittest.TestCase):
    def test_reference_cannot_create_speech_in_sustained_digital_silence(self):
        ec = EchoCanceller()
        ec._processor = processor = Mock()
        noise = np.full(320, 120, "<i2")
        processor.process.return_value = noise
        ec.render(np.full(1920, 1000, "<i2").tobytes())
        quiet = np.full(320, 1, "<i2").tobytes()
        for _ in range(2):
            self.assertEqual(ec.process(quiet), noise.tobytes())
        for _ in range(12):
            self.assertIs(ec.process(quiet), quiet)
        self.assertEqual(ec.process(np.full(320, -8, "<i2").tobytes()), noise.tobytes())
        self.assertEqual(processor.process.call_count, 15)
        ec.close()

    def test_quiet_output_preserves_every_sample_then_recovers_after_playback(self):
        ec = EchoCanceller()
        ec._processor = processor = Mock()
        processor.process.side_effect = lambda near, far: far
        mic = np.arange(320, dtype="<i2").tobytes()
        self.assertIs(ec.process(mic), mic)
        ec.render(bytes(3840))
        self.assertIs(ec.process(mic), mic)
        processor.process.assert_not_called()
        reference = np.full(1920, 1200, "<i2").tobytes()
        for _ in range(2):
            ec.render(reference)
            self.assertEqual(ec.process(mic), reference[:640])
            ec.flush()
            for _ in range(50):
                self.assertEqual(ec.process(mic), bytes(640))
            self.assertIs(ec.process(mic), mic)
            self.assertTrue(ec.active)
        self.assertEqual(processor.process.call_count, 102)
        ec.close()

    def test_flushing_microphone_discards_its_old_playback_reference(self):
        recorder = Recorder()
        recorder.echo = ec = EchoCanceller()
        ec._processor = processor = Mock()
        processor.process.side_effect = lambda near, far: far
        ec.render(np.full(1920 * 6, 3000, '<i2').tobytes())
        recorder.pending.extend(bytes(12))
        recorder.q.put(bytes(640))
        recorder.flush()
        self.assertFalse(recorder.pending)
        self.assertTrue(recorder.q.empty())
        self.assertIs(ec._processor, processor)
        ec.render(np.full(1920, 700, '<i2').tobytes())
        recorder.q.put(bytes(640))
        self.assertEqual(recorder.frame(), np.full(320, 700, '<i2').tobytes())
        ec.close()

    def test_reference_tracks_blocks_and_never_repeats(self):
        ec = EchoCanceller()
        ec._processor = Mock()
        proc = ec._processor.process
        proc.side_effect = lambda near, far: far
        pcm = np.tile(np.array([31000, 9000], '<i2'), 960).tobytes()
        ec.render(pcm[:360])
        ec.render(pcm[360:])
        self.assertEqual(ec.process(bytes(640)), np.full(320, 20000, '<i2').tobytes())
        self.assertEqual(ec.process(bytes(640)), bytes(640))
        ec.render(pcm * 80)
        self.assertLessEqual(len(ec._buf), ec._limit)
        proc.side_effect = RuntimeError()
        self.assertEqual(ec.process(bytes([1])*640), bytes([1])*640)
        self.assertFalse(ec.active)
        ec.close()
        ec.render(pcm)
        self.assertFalse(ec._buf)

    def test_dry_prompt_keeps_wake_onset_only_for_a_bounded_window(self):
        ec = EchoCanceller()
        ec._processor = Mock()
        ec._processor.process.return_value = np.zeros(320, dtype="<i2")
        ref = np.full(1920, 500, "<i2").tobytes()
        near = np.full(320, 2000, "<i2").tobytes()

        def step(frame):
            ec.render(ref)
            return ec.process(frame)

        for _ in range(20):
            step(bytes(640))
        self.assertEqual(step(near), bytes(640))  # music or a command
        ec.monitor_wake(True)
        for _ in range(20):
            step(bytes(640))
        for _ in range(95):
            self.assertEqual(step(near), near)
        self.assertEqual(step(near), bytes(640))
        self.assertEqual(ec._processor.process.call_count, 137)

    def test_echo_noisy_input_and_end_of_prompt_keep_web_rtc_active(self):
        ec = EchoCanceller()
        ec._processor = Mock()
        ec._processor.process.return_value = np.zeros(320, dtype="<i2")
        ref = np.full(1920, 500, "<i2").tobytes()

        def step(level):
            ec.render(ref)
            return ec.process(np.full(320, level, "<i2").tobytes())

        ec.monitor_wake(True)
        for _ in range(12):
            step(0)  # delayed echo
        for _ in range(20):
            self.assertEqual(step(120), bytes(640))
        self.assertEqual(step(2000), bytes(640))
        for _ in range(20):
            step(0)
        self.assertNotEqual(step(2000), bytes(640))
        ec.monitor_wake(False)
        self.assertEqual(step(2000), bytes(640))
        ec.monitor_wake(True)
        for _ in range(20):
            step(0)
        ec.flush()
        self.assertEqual(step(2000), bytes(640))
        self.assertTrue(ec.active)

    def test_only_a_confirmed_dry_wake_can_bridge_a_joined_command(self):
        ref = np.full(1920, 900, "<i2").tobytes()
        near = np.full(320, 800, "<i2").tobytes()
        empty = bytes(640)

        def interrupt(*, held=1, matched=True):
            ec = EchoCanceller()
            ec._processor = Mock()
            ec._processor.process.return_value = np.zeros(320, "<i2")
            ec.monitor_wake(True)
            for _ in range(20):
                ec.render(ref)
                ec.process(empty)
            for _ in range(held):
                ec.render(ref)
                self.assertEqual(ec.process(near), near)
            ec.monitor_wake(False, interrupted=matched)
            return ec

        for spent, remaining in [(1, 32), (85, 10), (95, 0)]:
            with self.subTest(spent=spent):
                ec = interrupt(held=spent)
                for _ in range(remaining):
                    self.assertEqual(ec.process(near), near)
                self.assertEqual(ec.process(near), empty)
                self.assertEqual(ec._processor.process.call_count, 20 + spent + remaining + 1)
        self.assertEqual(interrupt(matched=False).process(near), empty)
        self.assertEqual(interrupt(held=0).process(near), empty)
        for end in ("new cue", "quiet", "flush", "new prompt"):
            with self.subTest(end=end):
                ec = interrupt()
                if end == "new cue":
                    ec.render(ref)
                elif end == "quiet":
                    for _ in range(3):
                        ec.process(empty)
                elif end == "flush":
                    ec.flush()
                else:
                    ec.monitor_wake(True)
                self.assertEqual(ec.process(near), empty)
                self.assertEqual(ec.process(near), empty)

    def test_delayed_echo_is_attenuated(self):
        try:
            import pywebrtc_audio
        except ImportError:
            self.skipTest("WebRTC wheel unavailable on this host")
        ec = EchoCanceller()
        self.assertTrue(ec.active)
        x = np.random.default_rng(67).integers(-8000, 8000, size=(180, 320), dtype=np.int16)
        y = []
        for i, block in enumerate(x):
            ec.render(block.repeat(6).tobytes())
            mic = (x[i-3] // 3).tobytes() if i >= 3 else bytes(640)
            y.append(np.frombuffer(ec.process(mic), dtype='<i2'))
        self.assertTrue(ec.active)
        # Synthetic echo only. Real room attenuation depends on speaker and timing.
        self.assertLess(np.std(y[-30:]), np.std(x[-33:-3]) / 6)
        ec.close()
