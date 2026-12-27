"""In-memory PCM alignment checks. No recordings, models, devices or endpoints."""
import unittest

import numpy as np

from heybox.probe import _alignment


RATE = 16000
WINDOW = RATE * 480 // 1000


def pcm(samples):
    return np.asarray(samples, dtype="<i2").tobytes()


class ProbeAlignmentTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(20261228)
        # Approximately 5.38 seconds, with the probe's lead, gap and trailing silence.
        self.reference = self.rng.integers(-12000, 12001, size=86137)
        self.reference[: RATE // 2] = 0
        self.reference[20000:34400] = 0
        self.reference[-12800:] = 0

    def align(self, capture):
        delay, score = _alignment(pcm(self.reference), pcm(capture))
        self.assertIs(type(delay), int)
        self.assertIs(type(score), int)
        self.assertTrue(0 <= delay <= WINDOW)
        self.assertTrue(0 <= score <= 1000)
        return delay, score

    def test_zero_180_and_480_ms_inclusive(self):
        for delay in (0, RATE * 180 // 1000, WINDOW):
            with self.subTest(delay=delay):
                capture = np.pad(self.reference, (delay, WINDOW - delay))
                found, score = self.align(capture)
                self.assertEqual(found, delay)
                self.assertGreaterEqual(score, 999)

    def test_same_length_capture_is_valid(self):
        delay, score = self.align(self.reference)
        self.assertEqual(delay, 0)
        self.assertGreaterEqual(score, 999)

    def test_inverted_quiet_signal_at_a_non_frame_delay(self):
        # A delay of 2,891 samples lies eleven samples after a 20 ms frame boundary.
        quiet = -np.rint(self.reference / 512)
        delay, score = self.align(np.pad(quiet, (2891, WINDOW - 2891)))
        self.assertEqual(delay, 2891)
        self.assertGreaterEqual(score, 995)

    def test_normalized_score_with_equal_energy_noise(self):
        delay = 1743
        # An independent, equal-power component gives a correlation near 1/sqrt(2).
        noise = self.rng.permutation(self.reference)
        capture = np.pad(self.reference + noise, (delay, WINDOW - delay))
        found, score = self.align(capture)
        self.assertEqual(found, delay)
        self.assertTrue(680 <= score <= 735, score)

    def test_independent_noise_has_low_correlation(self):
        capture = self.rng.integers(-10000, 10001, size=len(self.reference) + WINDOW)
        _, score = self.align(capture)
        self.assertLess(score, 50)

    def test_delays_outside_search_window_do_not_produce_a_match(self):
        for delay in (WINDOW + 1, RATE * 600 // 1000):
            with self.subTest(delay=delay):
                _, score = self.align(np.pad(self.reference, (delay, 0)))
                self.assertLess(score, 50)

    def test_missing_short_or_silent_input_has_no_alignment(self):
        reference = pcm(self.reference)
        silence = bytes(len(reference))
        for source, capture in ((b"", b""), (b"", reference), (reference, b""),
                                (reference, reference[:-2]), (silence, reference),
                                (reference, silence), (silence, silence)):
            with self.subTest(lengths=(len(source), len(capture))):
                self.assertEqual(_alignment(source, capture), (0, 0))
