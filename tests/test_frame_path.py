"""CP observations from synthetic probe records, independent of QEMU."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vm import observe


class CameraProbeTests(unittest.TestCase):
    def test_running_feed_requires_progress_after_sampling_starts(self):
        with patch.object(observe.time, "sleep"):
            ticks = iter([100, 101, 102])
            self.assertEqual(observe.feed_window(100, ticks.__next__, True),
                             {"first": 100, "last": 102, "advanced": 2})
        with patch.object(observe.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaisesRegex(ValueError, "Fewer than two"):
                observe.feed_window(100, lambda: 100, True)
        self.assertEqual(observe.feed_window(100, lambda: 100, False)["advanced"], 0)

    def test_capture_descriptor_and_gate_snapshot(self):
        memory = {0x16126e0: bytes(48) + bytes.fromhex("41302010") + bytes(8) + bytes([2, 0, 0, 0]),
                  0x1612b70: bytes([0, 0, 1, 0, 0, 1, 0, 0]),
                  0x1612c00: bytes([3]) + bytes(12) + bytes([1, 0, 0]),
                  0x1a073a4: bytes(4)}

        def read(address, count):
            self.assertEqual(len(memory[address]), count * 4)
            return memory[address]

        self.assertEqual(observe.capture_sample(read), {
            "callback": "0x10203041", "busy": 2, "candidate": 1, "marks": [0, 1],
            "countdown": 3, "enabled": 1, "inhibit": 0})
        self.assertEqual(observe.decode("capture_descriptor", [0] * 4, []), {"address": "0x0"})
        self.assertEqual(observe.decode("capture_descriptor", [0x200, 0, 0, 0], [0]*12 + [0x91]),
                         {"address": "0x200", "callback": "0x91"})
        self.assertEqual(observe.decode("capture_handler", [2, 0, 0, 0x91], []),
                         {"mode": 2, "callback": "0x91"})

    def test_distinguish_init_stores_from_native_publishing(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "# probe opd_publish\n"
                "1 0 opd_a_status_write 1 0x40 0x8 0x40 0x70 4\n"
                "2 0 idt_sync_write 1 0x44 1 0x44 0x76 1\n"
                "3 0 idt_sync_state 1 0x48 0 1 0 0\n"
                "4 0 ec_sequence_write 1 0x50 0 0x50 0x72 4\n"
            )
            result = observe.events(log)
        self.assertEqual(result["hits"]["opd_publish"], 0)
        self.assertEqual(result["samples"]["idt_sync_state"], [1])
        self.assertEqual(result["sensor_writers"]["opd_a_status_write"]["0x40"]["values"], [8])
        self.assertEqual(result["sensor_writers"]["idt_sync_write"]["0x44"]["widths"], [1])
        self.assertEqual(list(result["ec_writers"]), ["ec_sequence_write"])

    def test_dfs_immediate_and_polled_mode_comparisons(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "1 0 dfs_upm_event 1 0xca37d6 2 0 0xca357b 0\n"
                "2 0 dfs_scu_request 1 0xca2cdc 2 0 0 0\n"
                "3 0 dfs_scu_compare 1 0xca3ef4 0 0 0 0 2\n"
                "4 0 dfs_scu_poll 1 0xca3ffa 2 0 0 0 2\n")
            samples = observe.events(log)["samples"]
        self.assertEqual(samples["dfs_upm_event"], [{"event": 2, "handler": "0xca357b"}])
        self.assertEqual(samples["dfs_scu_request"], [2])
        self.assertEqual(samples["dfs_scu_compare"], [{"current": 0, "target": 2}])
        self.assertEqual(samples["dfs_scu_poll"], [{"current": 2, "target": 2}])

    def test_dfs_command_state_and_branch_are_separate(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "# probe dfs_continue\n"
                "1 0 dfs_command 1 0x4fc8d6 0 2 0 0\n"
                "2 0 dfs_state_write 1 0x4fcf0a 1 0x4fcf0a 0 4\n"
                "3 0 dfs_state 1 0xbb3fc0 0 1 0 0\n"
                "4 0 dfs_check 1 0x5143a8 0 1 0 0\n"
                "5 0 dfs_early_return 1 0x514fb2 0 0 0 0\n")
            result = observe.events(log)
        self.assertEqual(result["samples"], {"dfs_command": [2], "dfs_state": [1],
                                             "dfs_check": [0]})
        self.assertEqual(result["sensor_writers"]["dfs_state_write"]["0x4fcf0a"]["values"], [1])
        self.assertEqual(result["hits"]["dfs_early_return"], 1)
        self.assertEqual(result["hits"]["dfs_continue"], 0)

    def test_receiver_and_source_addresses_remain_distinct(self):
        self.assertEqual(observe.decode("opd_output", [9, 0, 0x100, 0], []),
                         {"channel": 0, "address": "0x100"})
        self.assertEqual(observe.decode("opd_decode", [0, 0, 0x200, 0], [8]),
                         {"address": "0x200", "status": "0x8"})
        self.assertIsNone(observe.decode("opd_decode", [0] * 4, []))
