"""Synthetic observations only. No camera files, SDK or QEMU required."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
from pathlib import Path
from struct import pack, pack_into
import tempfile
import unittest
from unittest.mock import patch

from vm import observe, prepare, run


class LabTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def test_slot_digest_includes_unknown_padding(self):
        model = b"VPMNsynthetic"
        path = self.work / "dictionary"
        slot = dict(start=2, size=len(model) + 2, sha256=sha256(model + b"00").hexdigest())
        with patch.dict(prepare.SLOTS, {7: slot}), patch.object(prepare, "R6_SIZE", len(model)), \
                patch.object(prepare, "R6_SHA256", sha256(model).hexdigest()):
            path.write_bytes(b".." + model + b"00")
            self.assertEqual(prepare.graph(path, 7)["kind"], "stock")
            path.write_bytes(b".." + model + bytes(2))
            self.assertEqual(prepare.graph(path, 7)["size"], len(model))
            path.write_bytes(b".." + model + bytes([0, 1]))
            self.assertEqual(prepare.graph(path, 7)["kind"], "custom (full slot)")
            path.write_bytes(b".." + model)
            with self.assertRaises(SystemExit):
                prepare.graph(path, 7)

    def test_require_both_hashes_and_read_only_mount(self):
        manifest = {"nab": "a" * 64, "slot7": {"sha256": "b" * 64, "kind": "stock"}}
        output = "/dev/nflasha15 /usr ext2 ro,sync\n= " + "a" * 64 + "\n= " + "b" * 64 + "\n"
        with redirect_stdout(io.StringIO()):
            run.verify(output, manifest)
        for bad in (output.replace("ro,", "rw,"), output.replace("bb", "cc"), output + "VM_FAIL"):
            with self.assertRaises(SystemExit):
                run.verify(bad, manifest)

    def test_snapshot_and_no_nic(self):
        (self.work / "kemco.txt").write_text("console=ttynull0")
        args = run.command(self.work, self.work, False)
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertIn("snapshot=on", args[args.index("-drive") + 1])
        self.assertEqual((self.work / "kemco.txt").read_text(), "console=ttynull0")

    def test_group_changes_by_writer(self):
        log = self.work / "cp.log"
        log.write_text("# probe frame_input\n0 cp ec_valid_write 1 - 0 100 200 1\n"
                       "0 cp ec_valid_write 2 - 1 100 202 1\n# total ec_valid_write 33\n")
        result = observe.events(log)
        self.assertEqual(result["hits"], {"frame_input": 0, "ec_valid_write": 33})
        self.assertEqual(result["ec_writers"]["ec_valid_write"]["0x100"],
                         {"values": [0, 1], "last_lr": "0x202", "widths": [1]})

    def test_load_record_order(self):
        header = "adam-stub: load request bytes=640 reply=0x40 operation=0 sha256=test records=1\n"
        record = "adam-stub: NB record 0 07 100 20 0 0 sha256=sample"
        decoded, = observe.load_requests(header + record)
        self.assertEqual(decoded["graphs"][0]["address"], 256)
        with self.assertRaisesRegex(ValueError, "reordered"):
            observe.load_requests(header + record.replace("record 0", "record 1"))

    def test_clock_wrap_and_unrelated_signal(self):
        rows = [("cam_vertical", 1, 0xffffff00, 0), ("vd_cam_wait", 1, 0x3d, 0x40),
                ("dummy_cam_out", 1, 744, 0), ("dummy_signal", 1, 0x3d, 0x40),
                ("vd_cam_result", 1, 0, 0)]
        sample, = observe.clock_samples(rows)
        self.assertEqual(sample["delta"], 1000)
        self.assertEqual(sample["group"], sample["signal_group"])
        rows[3] = ("dummy_signal", 2, 0x3d, 0x40)
        self.assertNotIn("signal", observe.clock_samples(rows)[0])
        rows[-1] = ("vd_cam_result", 2, 0, 0)
        self.assertEqual(observe.clock_samples(rows), [])

    def test_preview_checks_only_waited_channels(self):
        block = bytearray(100)
        block[8] = 1
        pack_into("<III", block, 12, 0x1000, 2, 1)
        pack_into("<13H", block, 0x18, *range(13))
        decoded = observe.preview_barrier(block, pack("<HH", 0, 0x8005), 0x1000)
        self.assertEqual(decoded["pending"], [2])
        with self.assertRaisesRegex(ValueError, "outside"):
            observe.preview_barrier(block, bytes(3), 0x1000)
        with self.assertRaisesRegex(ValueError, "wait mask"):
            observe.preview_barrier(block, bytes(4), 0x1000)

    def test_opd_controller_metadata_layout(self):
        ram = {0x14f69f4: pack("<I", 0x17410d8), 0x14f70f0: pack("<I", 1),
               0x17410d8: pack("<II", 0x1f3c988, 0x1f3d1f0),
               0x1f3d1d4: pack("<16sIII", b"", 8, 0, 0),
               0x1f3da3c: pack("<16sIII", bytes([0x70, 42, 1]), 0, 0, 0)}

        def read(addr, words):
            self.assertEqual(len(ram[addr]), words * 4)
            return ram[addr]

        sample = observe.opd_sample(read)
        self.assertEqual(sample["buffers"][0]["status"], "0x8")
        active = sample["buffers"][sample["index"]]
        self.assertEqual((active["sequence"], active["valid"], active["status"]), (42, 1, "0x0"))
        ram[0x14f69f4] = bytes(4)
        self.assertIsNone(observe.opd_sample(read))
