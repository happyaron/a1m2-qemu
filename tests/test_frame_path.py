"""CP observations from synthetic probe records, independent of QEMU."""
from pathlib import Path
import tempfile
import unittest

from vm import observe


class CameraProbeTests(unittest.TestCase):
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

    def test_receiver_and_source_addresses_remain_distinct(self):
        self.assertEqual(observe.decode("opd_output", [9, 0, 0x100, 0], []),
                         {"channel": 0, "address": "0x100"})
        self.assertEqual(observe.decode("opd_decode", [0, 0, 0x200, 0], [8]),
                         {"address": "0x200", "status": "0x8"})
        self.assertIsNone(observe.decode("opd_decode", [0] * 4, []))
