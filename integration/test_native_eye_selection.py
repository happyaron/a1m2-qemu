from hashlib import sha256
from struct import pack_into
import unittest

from vm.native_eye_job import EyeJob
from vm.native_eye_result import (PEAK_COUNTS_OFFSET, PEAKS_OFFSET, PEAKS_STRIDE,
                                  consume_eye_result)
from vm.native_eye_selection import EyeSelector, SelectedPoint

from unicorn import UC_HOOK_CODE


def single_peak_record(job, visibility, peaks):
    raw = bytearray(job.result_size)
    raw[2] = 255
    raw[8:11] = bytes(visibility)
    for channel, (x, y, score) in enumerate(peaks):
        raw[PEAK_COUNTS_OFFSET + channel] = 1
        pack_into("<I", raw, PEAKS_OFFSET + channel * PEAKS_STRIDE,
                  (score << 26) | ((x * 64 + 32) << 13) | (y * 64 + 32))
    result, = consume_eye_result(job.fixture, job.driver, raw)
    return result.record


class NativeEyeSelectionTests(unittest.TestCase):
    def test_score_selected_r6_control(self):
        job = EyeJob(((1710, 1740, 540, 540, 0),), (3840, 2560))
        record = single_peak_record(job, (255, 255, 255),
                                    ((24, 6, 63), (24, 6, 52), (26, 6, 59)))
        self.assertEqual(sha256(record).hexdigest(),
                         "e82c5729a39ab145fb1863fd5d4c2cb0289c1ecef0edcc50b7954e38c3f53085")
        selected = EyeSelector(job).select(record)
        self.assertTrue(selected.valid)
        self.assertEqual(selected.target, 2)
        self.assertEqual(selected.left_eye, SelectedPoint(1853, 1579, 1.0, 255))

    def test_stock_two_eyes_alone_fail_later_check(self):
        job = EyeJob(((64, 64, 128, 128, 0),), (128, 128))
        selector = EyeSelector(job)
        rejected = []
        job.fixture.cpu.hook_add(UC_HOOK_CODE, lambda cpu, pc, size, data: rejected.append(pc),
                                 begin=0x89D642, end=0x89D642)
        for nose in (56, 57):
            rejected.clear()
            peaks = ((24, 4, 63), (24, 4, 59), (26, 5, nose))
            record = single_peak_record(job, (255, 128, 255), peaks)
            if nose == 56:
                self.assertEqual(sha256(record).hexdigest(),
                                 "3e2f4a0d05599eaf9f69449afc0e7e85a6f41cc02cfb86312a7a2832769479ae")
            selected = selector.select(record)
            self.assertFalse(selected.peak_gate.rejected)
            self.assertEqual(selected.target, 2)
            self.assertEqual(bool(rejected), nose == 56)
            self.assertEqual(selected.valid, nose == 57)

    def test_pigeon_two_peak_gate(self):
        job = EyeJob(((281, 324, 87, 87, 0),), (640, 480))
        selector = EyeSelector(job)
        # First reproduce the measured R6 record, then vary just the right score.
        for right, passing in ((52, 1), (56, 1), (57, 2)):
            peaks = ((25, 2, 48), (26, 2, right), (28, 3, 60))
            record = single_peak_record(job, (255, 255, 255), peaks)
            if right == 52:
                self.assertEqual(sha256(record).hexdigest(),
                                 "6e2f016f8b2702ac099eb11001439410a011fb2ed372d653aafb783b73e9acf3")
            selected = selector.select(record)
            self.assertAlmostEqual(selected.peak_gate.threshold, 0.8906)
            self.assertTrue(selected.peak_gate.enabled)
            self.assertEqual(selected.peak_gate.passing, passing)
            self.assertEqual(selected.peak_gate.rejected, right < 57)
            self.assertEqual(selected.valid, right == 57)
            self.assertEqual(selected.target, 2 if right == 57 else 0)

    def test_native_selection_and_invalidation_use_stock_tuning(self):
        job = EyeJob(((281, 324, 87, 87, 0),), (640, 480))
        selector = EyeSelector(job)
        raw = bytearray(job.result_size)
        raw[2] = 50
        raw[8:11] = bytes([254, 254, 254])
        for channel, (x, y) in enumerate(((600, 900), (1000, 900), (1400, 1400))):
            raw[PEAK_COUNTS_OFFSET + channel] = 1
            pack_into("<I", raw, PEAKS_OFFSET + channel * PEAKS_STRIDE,
                      (63 << 26) | (x << 13) | y)

        result, = consume_eye_result(job.fixture, job.driver, raw)
        selected = selector.select(result.record)
        self.assertTrue(selected.valid)
        self.assertEqual((selected.target, selected.part, selected.score), (2, 0, 1.0))
        self.assertEqual(selected.left_eye, SelectedPoint(263, 319, 1.0, 254))
        self.assertEqual(selected.right_eye, SelectedPoint(280, 319, 1.0, 254))
        self.assertEqual(selected.nose, SelectedPoint(297, 340, 1.0, 254))

        for channel in range(3):
            raw[PEAK_COUNTS_OFFSET + channel] = 2
            pack_into("<I", raw, PEAKS_OFFSET + channel * PEAKS_STRIDE + 4,
                      (30 << 26) | (1000 << 13) | 1000)
        result, = consume_eye_result(job.fixture, job.driver, raw)
        selected = selector.select(result.record)
        self.assertFalse(selected.valid)
        self.assertEqual((selected.nose.x, selected.nose.y), (280, 323))
        self.assertAlmostEqual(selected.nose.score, 30 / 63)

        result, = consume_eye_result(job.fixture, job.driver, bytes(job.result_size))
        selected = selector.select(result.record)
        self.assertFalse(selected.valid)
        self.assertEqual((selected.left_eye, selected.right_eye, selected.nose),
                         (None, None, None))


if __name__ == "__main__":
    unittest.main()
