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
