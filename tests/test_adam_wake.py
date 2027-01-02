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


class AdamFrameTests(unittest.TestCase):
    def setUp(self):
        bank = 0x13000000
        size = 640 * 360 * 2
        row = observe.decode("adam_command_queue", [], [
            3, 8, 0x68ae3b, 1, 0, 0, 0, 0x33000000, bank, size])
        row["host_us"] = 3
        samples = {"adam_command_queue": [row], "frame_job_result": [3],
                   "frame_job_callback": [0], "frame_input": [
                       {"frame_id": i, "planes": ["0x833000000"]} for i in (42, 43)]}
        self.trace = {
            "cp": {"samples": samples},
            "prc_completions": [{"sequence": i, "base": "0x33000000"} for i in (1, 2)],
            "prc_planes": [{"sequence": i, "base": "0x33000000", "host_us": i, "bytes": size,
                            "sha256": str(i) * 64} for i in (1, 2)],
            "adam_writes": [{"address": hex(bank), "bytes": size, "host_us": 4, "sha256": "2" * 64}],
        }

    def test_latest_buffer_is_the_only_eligible_source(self):
        self.assertEqual(observe.first_adam_frame(self.trace)["frame_id"], 43)
        self.trace["adam_writes"][0]["sha256"] = "1" * 64
        self.assertIsNone(observe.first_adam_frame(self.trace))

    def test_job_cannot_precede_plane(self):
        self.trace["prc_planes"][1]["host_us"] = 4
        self.assertIsNone(observe.first_adam_frame(self.trace))

    def test_same_hash_cannot_replace_length_or_destination(self):
        for key, value in (("bytes", 4), ("address", "0x13258000")):
            write = dict(self.trace["adam_writes"][0], **{key: value})
            with self.subTest(key=key):
                self.assertIsNone(observe.first_adam_frame(dict(self.trace, adam_writes=[write])))

    def test_copy_requires_matching_job_and_successful_callback(self):
        samples = self.trace["cp"]["samples"]
        for name, value in (("frame_job_result", 4), ("frame_job_callback", 8)):
            with self.subTest(name=name):
                bad = dict(samples, **{name: [value]})
                self.assertIsNone(observe.first_adam_frame(dict(self.trace, cp={"samples": bad})))
