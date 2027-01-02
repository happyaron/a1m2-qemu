"""Check the CP's first frame-driven Adam transaction using synthetic logs."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vm import observe


def wake_trace():
    return {
        "completion": [""] * 7 + ["P9.11 wake pulse", "P17.0 high wake=1"],
        "cp": {"first_hits": ["power_down_result", "frame_enqueue_return", "wake_submit"],
               "hits": {"adam_gpio_irq": 3},
               "samples": {"frame_enqueue_return": [1]},
               "wake": [row.copy() for row in observe.WAKE_SEQUENCE]},
    }


class AdamWakeTests(unittest.TestCase):
    @patch.object(observe, "require_power_down")
    def test_wake_requires_each_edge_and_success_before_release(self, power_down):
        trace = wake_trace()
        observe.require_wake(trace)
        power_down.assert_called_once_with(trace)
        for index in range(len(trace["cp"]["wake"])):
            bad = wake_trace()
            del bad["cp"]["wake"][index]
            with self.subTest(missing=index), self.assertRaises(ValueError):
                observe.require_wake(bad)
        trace["cp"]["wake"].insert(-1, ["driver_timeout", None])
        with self.assertRaises(ValueError):
            observe.require_wake(trace)

    @patch.object(observe, "require_power_down")
    def test_second_irq_is_only_power_down(self, _):
        trace = wake_trace()
        trace["cp"]["hits"]["adam_gpio_irq"] = 2
        with self.assertRaises(ValueError):
            observe.require_wake(trace)

    def test_wake_window_excludes_other_commands(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            log = Path(tmp) / "cp.log"
            log.write_text("1 0 adam_gpio_irq 2 0x0 0 0 0 0\n"
                           "2 0 wake_submit 1 0x0 0 0 0 0\n"
                           "3 0 wake_dispatch 1 0x0 e 0 0 0\n"
                           "4 0 adam_resource_release 2 0x0 26 0 0 0\n"
                           "5 0 driver_timeout 1 0x0 0 0 0 0\n"
                           "6 0 wake_submit 2 0x0 0 0 0 0\n")
            result = observe.events(log)
        self.assertEqual(result["wake"], [["wake_submit", None], ["wake_dispatch", 14],
                                          ["adam_resource_release", 38]])
