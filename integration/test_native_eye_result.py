from struct import pack_into, unpack_from
import unittest

from vm.native_eye_result import (PEAK_COUNTS_OFFSET, PEAKS_OFFSET, PEAKS_STRIDE,
                                  Peak, replay_eye_result)
from vm.native_xhd import CP_IMAGE


def write_peaks(result, region, channel, peaks):
    channel_index = 3 * region + channel
    result[PEAK_COUNTS_OFFSET + channel_index] = len(peaks)
    offset = PEAKS_OFFSET + PEAKS_STRIDE * channel_index
    for index, (x, y, score) in enumerate(peaks):
        pack_into("<I", result, offset + 4 * index, x << 13 | y | score << 26)


class NativeEyeResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = CP_IMAGE.read_bytes()

    def test_get_result_copies_region_and_projects_rotated_peaks(self):
        raw = bytearray(0x3A0)
        raw[0:3] = bytes([10, 20, 30])
        raw[8:11] = bytes([90, 80, 70])
        raw[16:19] = bytes([30, 30, 10])
        raw[24:27] = bytes([12, 23, 34])
        write_peaks(raw, 0, 0, [(1024, 1024, 63), (512, 1536, 21)])
        write_peaks(raw, 0, 2, [(1984, 192, 0)])
        write_peaks(raw, 1, 1, [(1984, 192, 63)])

        regions = ((160, 240, 128, 128, 90), (630, 10, 128, 128, 0))
        first, second = replay_eye_result(1, regions, (640, 480), raw, self.image)

        self.assertEqual(first.region, regions[0])
        self.assertEqual(first.subject_class, 2)
        self.assertEqual(first.visibility, (90, 80, 70))
        self.assertEqual(first.left_eye[0], Peak(160, 240, 1))
        self.assertEqual((first.left_eye[1].x, first.left_eye[1].y), (192, 272))
        self.assertAlmostEqual(first.left_eye[1].score, 1 / 3)
        self.assertEqual(first.right_eye, ())
        self.assertEqual(first.nose, (Peak(108, 180, 0),))

        self.assertEqual(second.region, regions[1])
        self.assertEqual(second.subject_class, 0)  # Equal class codes keep the first index.
        self.assertEqual(second.visibility, (12, 23, 34))
        self.assertEqual(second.left_eye, ())
        self.assertEqual(second.right_eye, (Peak(640, 0, 1),))
        self.assertEqual(second.nose, ())
        self.assertEqual(len(second.record), 0x344)
        self.assertEqual(unpack_from("<Ifhh", second.record, 0x13C), (1, 1.0, 640, 0))

    def test_last_region_reads_maximum_jnp_counts(self):
        raw = bytearray(0xCA0)
        # JNP reports each channel's count in a five-bit field.
        peaks_per_channel = 31
        for channel in range(3):
            write_peaks(raw, 7, channel, [(1024, 1024, 63)] * peaks_per_channel)

        results = replay_eye_result(0, [(200, 300, 96, 96, 0)] * 8,
                                    (640, 480), raw, self.image)

        self.assertEqual(len(results), 8)
        self.assertTrue(all(not (r.left_eye or r.right_eye or r.nose) for r in results[:7]))
        peaks = (Peak(200, 300, 1),) * peaks_per_channel
        self.assertEqual((results[-1].left_eye, results[-1].right_eye, results[-1].nose),
                         (peaks, peaks, peaks))


if __name__ == "__main__":
    unittest.main()
