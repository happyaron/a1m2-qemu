import unittest

from vm.native_xhd import CP_IMAGE, replay_xhd


class NativeXhdTests(unittest.TestCase):
    def test_auto_routes_and_descriptors(self):
        image = CP_IMAGE.read_bytes()
        # Documented AUTO selector, driver offset, target and graph for each IP.
        expected = {
            2: (1, 0x5C0, 1, 8),
            3: (4, 0x6D0, 4, 11),
            4: (5, 0x8F0, 5, 9),
            5: (6, 0x7E0, 6, 10),
        }
        for ip, route in expected.items():
            with self.subTest(ip=ip):
                result = replay_xhd(ip, image)
                self.assertEqual((result.selector, result.driver_offset,
                                  result.target, result.graph), route)
                self.assertEqual(result.parameter_view_size, 0x520)
                self.assertEqual(result.long_schedule, ((0, 2, 0), (1, 2, 0xA8),
                                                        (0x10, 3, 0x4BC)))
                self.assertEqual(result.short_schedule, ((0x10, 3, 0x4BC),))

    def test_unpinned_image_rejected(self):
        with self.assertRaisesRegex(ValueError, "pinned α1 II 4.00 CP image"):
            replay_xhd(2, b"wrong image")


if __name__ == "__main__":
    unittest.main()
