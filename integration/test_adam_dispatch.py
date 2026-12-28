import unittest

from vm.native_adam import COMMAND, ENTRY, REQUEST
from vm.native_adam_dispatch import dispatch


class AdamDispatchTests(unittest.TestCase):
    def test_native_dispatch_selects_graph_load_handler(self):
        report = dispatch([5, REQUEST, 0x280, 0])
        self.assertEqual((report["event"], report["mode"], report["queue_flag"]), (9, 0, 1))
        self.assertEqual((report["parameter"], report["length"]), (REQUEST, 0x280))
        self.assertEqual(report["handler"], ENTRY)
        self.assertEqual(report["cache_calls"], [[COMMAND, 16, 2, 2]])

    def test_power_down_dispatch_reveals_rtos_dependency(self):
        report = dispatch([1, 0, 0, 0])
        self.assertEqual((report["event"], report["mode"]), (5, 0))
        self.assertEqual((report["parameter"], report["length"]), (0, 0))
        self.assertEqual(report["handler"], 0x0FE215D0)
        self.assertEqual(report["subsystem_initializer"], 0x0FE21488)
        self.assertFalse(report["initializer_returned"])
        service = report["unimplemented_service"]
        self.assertEqual(service["instruction"], 0x0FE52794)
        self.assertEqual(service["svc_immediate"], 6)
        self.assertEqual(service["selector"], 0x802C0100)


if __name__ == "__main__":
    unittest.main()
