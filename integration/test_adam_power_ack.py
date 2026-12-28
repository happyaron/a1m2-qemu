import unittest

from vm.adam_power_ack import POWER_DOWN, complete
from vm.native_adam import COMMAND


class AdamPowerAckTests(unittest.TestCase):
    def test_completion_cleans_command_before_edge_then_changes_clocks(self):
        result = complete(POWER_DOWN, 0)
        self.assertEqual(result["event"], 5)
        self.assertEqual(result["command_words"], [1, 0, 0, 1])
        self.assertEqual(result["gpio"], {"port": 3, "pin": 7, "toggle": True, "level": 0})
        self.assertEqual(result["cache_calls"], [[COMMAND, 16, 1, 2]])
        self.assertEqual(result["actions"], [
            {"cache": [COMMAND, 16, 1, 2]},
            {"trace_stage": [0x0FE0A71C, 4, 0x200]},
            {"gpio_read": [3, 7, 1]},
            {"gpio_write": [3, 7, 0]},
            {"gpio_read": [3, 7, 0]},
            {"clock_write": [0x01013040, 4, 1]},
            {"clock_write": [0x01013060, 4, 1]},
            {"trace_stage": [0x0FE0A71C, 4, 0x201]},
        ])

    def test_completion_uses_handler_status_and_current_pin_level(self):
        for handler_return, transport in ((1, 2), (2, 3), (3, 5), (4, 5), (0xFFFFFFFF, 5)):
            with self.subTest(handler_return=handler_return):
                result = complete(POWER_DOWN, handler_return, gpio_level=0)
                self.assertEqual(result["handler_return"], handler_return)
                self.assertEqual(result["command_words"], [1, 0, 0, transport])
                self.assertEqual(result["gpio"]["level"], 1)
                self.assertIn({"gpio_write": [3, 7, 1]}, result["actions"])

    def test_probe_rejects_other_commands(self):
        with self.assertRaisesRegex(ValueError, "captured Adam PowerDown"):
            complete((5, 0, 0, 0), 0)
        with self.assertRaisesRegex(ValueError, "fit in an ARM register"):
            complete(POWER_DOWN, -1)


if __name__ == "__main__":
    unittest.main()
