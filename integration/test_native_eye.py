import unittest

from vm.native_eye import GraphParameters, replay_eye
from vm.native_xhd import CP_IMAGE


class NativeEyeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = CP_IMAGE.read_bytes()

    def test_both_manager_drivers_request_graph_7(self):
        for ip, expected_offset in ((0, 0x348), (1, 0x484)):
            with self.subTest(ip=ip):
                result = replay_eye(ip, image=self.image)
                self.assertEqual(result.selector, 1)
                self.assertEqual(result.driver_offset, expected_offset)
                self.assertEqual(result.tuning_config_address, 0x1738F40)
                self.assertEqual(result.allocation_size, 0x32E0)
                self.assertEqual(result.parameter_view_size, 0x2640)
                self.assertEqual(result.result_view_offset, 0x2640)
                self.assertEqual(result.result_view_size, 0x220)
                self.assertEqual(result.schedule, ((0, 2, 0), (1, 2, 0x540), (2, 2, 0x25E0)))
                self.assertEqual(result.graphs, (GraphParameters(0x540, 7, 1, 49152, 4),))

    def test_eight_region_schedule_fills_parameter_and_result_views(self):
        result = replay_eye(0, regions=8, image=self.image)
        input_offsets = tuple(0xA8 * index for index in range(8))
        graph_offsets = tuple(0x540 + 0x414 * index for index in range(8))
        expected = (
            *((0, 2, offset) for offset in input_offsets),
            *((1, 2, offset) for offset in graph_offsets),
            (2, 2, 0x25E0),
        )
        self.assertEqual(result.schedule, expected)
        self.assertEqual(result.graphs,
                         tuple(GraphParameters(offset, 7, 1, 49152, 4) for offset in graph_offsets))
        self.assertEqual(result.result_view_offset + result.result_view_size, result.allocation_size)


if __name__ == "__main__":
    unittest.main()
