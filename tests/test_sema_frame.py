"""Synthetic frames verify the declared PRC model and captured-frame lookup."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from vm.frame_source import FRAME_BYTES, pattern_frames
from vm.sema_frame import LEVEL0_BYTES, level0, recorded_frame

PATTERN_HASHES = (
    "59259a447c96f12d63c7fa0f0bd03222f2a1686d28fb70a763706c1d167f7849",
    "6eedb25fbc954095b4df1f9f1ed0f3668cf19e67ec8927d50eec4eecc82ebdb3",
)


class SemaFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pattern = list(pattern_frames())

    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.feed = Path(directory.name) / "frames.rgb"

    def test_black_white_and_shared_pair_chroma(self):
        for rgb, uyvy in ((bytes(6), bytes((128, 16, 128, 16))),
                          (bytes([255]) * 6, bytes((128, 235, 128, 235))),
                          (bytes((255, 0, 0, 0, 0, 255)), bytes((165, 82, 175, 41)))):
            with self.subTest(rgb=rgb):
                self.assertEqual(level0(rgb * (640 * 480 // 2)), uyvy * (640 * 360 // 2))

    def test_vertical_nearest_center_row_selection(self):
        rgb = b"".join(bytes([y % 256]) * (640 * 3) for y in range(480))
        result = level0(rgb)
        self.assertEqual(len(result), LEVEL0_BYTES)
        for y, source_row in ((0, 0), (1, 2), (2, 3), (359, 479)):
            luma = 16 + ((220 * (source_row % 256) + 128) >> 8)
            self.assertEqual(result[y * 1280:(y + 1) * 1280],
                             bytes((128, luma, 128, luma)) * 320)

    def test_deterministic_patterns_match_prc_hashes(self):
        # The first hash also matches the private first-frame Adam DMA capture.
        self.assertEqual(tuple(sha256(level0(rgb)).hexdigest() for rgb in self.pattern),
                         PATTERN_HASHES)

    def test_lookup_matches_converted_bytes_instead_of_first_feed_index(self):
        self.feed.write_bytes(b"".join(self.pattern))
        trace = {"adam_writes": [{"bytes": LEVEL0_BYTES, "sha256": PATTERN_HASHES[1]}]}
        frame = recorded_frame(self.feed, trace)
        self.assertEqual(len(frame), LEVEL0_BYTES)
        self.assertEqual(sha256(frame).hexdigest(), PATTERN_HASHES[1])

    def test_partial_empty_and_unmatched_feeds_are_rejected(self):
        trace = {"adam_writes": [{"bytes": LEVEL0_BYTES, "sha256": "0" * 64}]}
        for data in (b"", self.pattern[0][:-1], self.pattern[0] + b"x", self.pattern[0]):
            self.feed.write_bytes(data)
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                recorded_frame(self.feed, trace)

    def test_missing_or_wrong_sized_adam_write_is_rejected(self):
        self.feed.write_bytes(self.pattern[0])
        for trace in ({}, {"adam_writes": []},
                      {"adam_writes": [{"bytes": LEVEL0_BYTES - 1, "sha256": PATTERN_HASHES[0]}]}):
            with self.subTest(trace=trace), self.assertRaises(ValueError):
                recorded_frame(self.feed, trace)

    def test_rgb_input_must_be_exactly_one_record(self):
        for size in (0, FRAME_BYTES - 1, FRAME_BYTES + 1):
            with self.subTest(size=size), self.assertRaises(ValueError):
                level0(bytes(size))


if __name__ == "__main__":
    unittest.main()
