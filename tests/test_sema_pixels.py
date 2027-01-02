"""Synthetic tests for the declared pixel model, not a hardware reference."""
import unittest

from vm.sema_pixels import PIXELS, compact_mask, first_mask, planar_rgb, resize_uyvy


class SemaPixelsTests(unittest.TestCase):
    def test_neutral_black_and_white_follow_observed_unity_luma_matrix(self):
        for luma in (16, 235):
            with self.subTest(luma=luma):
                frame = bytes((128, luma, 128, luma)) * (640 * 360 // 2)
                scaled = resize_uyvy(frame)
                self.assertEqual(scaled, bytes((128, luma, 128, luma)) * (PIXELS // 2))
                self.assertEqual(planar_rgb(scaled), bytes([luma]) * (PIXELS * 3))

    def test_box_filter_averages_luma_and_shared_chroma_independently(self):
        frame = bytearray(bytes((128, 0, 128, 0)) * (640 * 360 // 2))
        for source in (0, 358 * 1280 + 1272):
            frame[source:source + 8] = bytes((10, 1, 20, 3, 30, 5, 40, 7))
            frame[source + 1280:source + 1288] = bytes((50, 9, 60, 11, 70, 13, 80, 15))
        scaled = resize_uyvy(frame)
        self.assertEqual(len(scaled), PIXELS * 2)
        self.assertEqual(scaled[:4], bytes((40, 6, 50, 10)))
        self.assertEqual(scaled[-4:], bytes((40, 6, 50, 10)))
        self.assertEqual(scaled[4:8], bytes((128, 0, 128, 0)))

    def test_signed_matrix_saturation_and_planar_channel_order(self):
        scaled = bytes((0, 64, 255, 192)) * (PIXELS // 2)
        rgb = planar_rgb(scaled)
        self.assertEqual(rgb[:PIXELS], bytes([255]) * PIXELS)
        self.assertEqual(rgb[PIXELS:2 * PIXELS], bytes((29, 157)) * (PIXELS // 2))
        self.assertEqual(rgb[2 * PIXELS:], bytes(PIXELS))

    def test_neutral_pair_preserves_distinct_luma_bytes(self):
        rgb = planar_rgb(bytes((128, 0, 128, 255)) * (PIXELS // 2))
        self.assertEqual(rgb, bytes((0, 255)) * (PIXELS * 3 // 2))

    def test_first_mask_is_three_zero_filled_320_by_60_planes(self):
        mask = first_mask()
        self.assertEqual(mask, bytes(320 * 180))
        self.assertEqual([mask[i:i + 320 * 60] for i in range(0, PIXELS, 320 * 60)],
                         [bytes(320 * 60)] * 3)
        self.assertEqual(compact_mask(mask), bytes(64 * 36))

    def test_compact_mask_uses_row_major_center_labels(self):
        mask = bytearray(PIXELS)
        expected = bytearray()
        for y in range(36):
            for x in range(64):
                label = (x + 17 * y) % 256
                mask[(5 * y + 2) * 320 + 5 * x + 2] = label
                expected.append(label)
        self.assertEqual(compact_mask(mask), bytes(expected))
        self.assertEqual(compact_mask(bytes([255]) * PIXELS), bytes([255]) * (64 * 36))

    def test_exact_input_lengths(self):
        for function, size in ((resize_uyvy, 640 * 360 * 2),
                               (planar_rgb, PIXELS * 2), (compact_mask, PIXELS)):
            for count in (0, size - 1, size + 1):
                with self.subTest(function=function.__name__, count=count):
                    with self.assertRaises(ValueError):
                        function(bytes(count))


if __name__ == "__main__":
    unittest.main()
