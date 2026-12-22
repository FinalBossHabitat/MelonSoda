import array
import random
import unittest

from audio.pcm import FRAME_BYTES, SILENCE, mix_frames, mix_python


class MixerTests(unittest.TestCase):
    def test_silence_and_frame_size(self):
        for mix in (mix_python, mix_frames):
            self.assertEqual(mix(), SILENCE)
            self.assertEqual(mix(b"\x01"), b"\x01" + SILENCE[1:])
            self.assertEqual(mix(SILENCE + b"extra"), SILENCE)

    def test_sum_before_limiting(self):
        frame = array.array("h", [32767, -32768, 16384, -1]).tobytes()
        expected = array.array("h", [29999, -30000, 15000, 0]).tobytes()
        for mix in (mix_python, mix_frames):
            self.assertEqual(mix(frame, frame)[:8], expected)
            self.assertEqual(mix(frame, b"\x01\x80")[:2], b"\x00\x00")

    @unittest.skipIf(mix_frames is mix_python, "run make native for C++ comparison")
    def test_native_matches_python(self):
        rng = random.Random(42)
        for layers in (1, 2, 3, 8):
            for size in (17, FRAME_BYTES, FRAME_BYTES + 11):
                frames = [rng.randbytes(size) for _ in range(layers)]
                self.assertEqual(mix_frames(*frames), mix_python(*frames))
