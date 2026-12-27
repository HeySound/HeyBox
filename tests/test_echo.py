import unittest
from unittest.mock import Mock
import numpy as np
from heybox.echo import EchoCanceller


class EchoTests(unittest.TestCase):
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
