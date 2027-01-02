"""Synthetic sensor-feed evidence; no firmware or VM needed."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from vm import observe

FRAME_BYTES = 640 * 480 * 3


def clock_trace():
    return {"cp": {
        "first_hits": ["iif_config", "iif_enable", "sgc_arm", "iif_irq", "iif_ack",
                       "cam_start_flags", "cam_start_notify", "iif_owner"],
        "samples": {"iif_enable": [{"base": "0xf3480000", "mask": "0x1"}],
                    "cam_start_flags": ["0x10000001"], "cam_start_notify": ["0x7de465"]},
        "clock": [{"signal_group": 0x3d, "group": 0x3d, "mask": 0x40,
                   "signal": 0x40, "delta": 1000, "status": 0}],
    }}


class FeedReportTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.feed = self.work / "synthetic.rgb"
        self.frames = [bytes(FRAME_BYTES), bytes([1]) * FRAME_BYTES]
        self.feed.write_bytes(b"".join(self.frames))
        self.hashes = [sha256(frame).hexdigest() for frame in self.frames]
        self.log = "".join(
            f"cp-frame-feed: sequence={i + 1} index={i} time_ns={100 + i} sha256={digest}\n"
            for i, digest in enumerate(self.hashes))
        self.trace = clock_trace()
        self.trace["frame_feed"] = observe.feed_ticks(self.log)

    def test_matching_distinct_first_pair(self):
        self.assertIsNone(observe.require_feed(self.trace, self.feed))
        self.feed.write_bytes(b"".join(self.frames + self.frames))
        self.assertIsNone(observe.require_feed(self.trace, self.feed))

    def test_requires_native_frame_clock(self):
        self.trace["cp"]["first_hits"] = []
        with self.assertRaisesRegex(ValueError, "IIF"):
            observe.require_feed(self.trace, self.feed)

    def test_invalid_input_length_and_identical_pair(self):
        for data in (b"", self.frames[0], b"".join(self.frames) + b"x",
                     self.frames[0] * 2):
            self.feed.write_bytes(data)
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                observe.require_feed(self.trace, self.feed)

    def test_missing_reordered_wrong_time_index_or_digest(self):
        for field, value in (("sequence", 3), ("index", 0), ("time_ns", 100),
                             ("time_ns", 99), ("sha256", "a" * 64)):
            trace = copy.deepcopy(self.trace)
            trace["frame_feed"][1][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                observe.require_feed(trace, self.feed)
        for ticks in ([], self.trace["frame_feed"][:1], self.trace["frame_feed"][::-1]):
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                observe.require_feed(self.trace | {"frame_feed": ticks}, self.feed)

    def test_partial_or_impostor_log_lines_cannot_pass(self):
        for log in (self.log[:-2], "prefix " + self.log.replace("\n", "\nprefix "),
                    self.log.replace("sha256=", "sha256=0"),
                    self.log.replace(self.hashes[1], self.hashes[1].upper()),
                    self.log.replace("\n", " trailing\n")):
            trace = self.trace | {"frame_feed": observe.feed_ticks(log)}
            with self.subTest(log=log[:50]), self.assertRaises(ValueError):
                observe.require_feed(trace, self.feed)

    def test_parse_later_sparse_samples(self):
        log = self.log + f"cp-frame-feed: sequence=16 index=1 time_ns=900 sha256={self.hashes[1]}\n"
        ticks = observe.feed_ticks(log)
        self.assertEqual(ticks[-1], {"sequence": 16, "index": 1, "time_ns": 900,
                                     "sha256": self.hashes[1]})

    def test_report_reads_same_cp_qemu_log(self):
        trace_dir, run = self.work / "trace", self.work / "run"
        trace_dir.mkdir()
        (run / "cp").mkdir(parents=True)
        (trace_dir / "ap.log").write_text("")
        (trace_dir / "cp.log").write_text("")
        inputs = self.work / "inputs"
        (inputs / "cp").mkdir(parents=True)
        (inputs / "inputs.json").write_text(json.dumps(
            {"nab": "synthetic", "slot7": {"kind": "stock"}}))
        (run / "cp/cmd.txt").write_text(f"cp-image={inputs / 'cp/image'},cp-frame-events=1")
        (run / "cp/cp-uart.log").write_text("Running Task: CAM_VD_SEQUENCE (tid:0xad)\r\n"
                                            "[Exception Syndrome]\r\ncause: 4(data abort)\r\n")
        (run / "cp/qemu.out").write_text(
            "cp-loader0: write=1 address=0xfe0b3300 bytes=3840\n"
            "cp-loader1: write=1 address=0xfe98a000 bytes=3840\n"
            "cp-prc: completed=1 sequence=93 base=0x2040000\n"
            "a6700-cp-link: ERROR: example\n"
            "cp-frame-events: phase 1 clocks, delay 2 ns, period 3 ns\n" + self.log)
        report = observe.report(trace_dir, run)
        self.assertEqual(report["cp_exception"], {"task": "CAM_VD_SEQUENCE", "cause": "4(data abort)"})
        self.assertEqual(report["cp_link_errors"], ["example"])
        self.assertEqual(report["loader0_writes"], [{"write": 1, "address": "0xfe0b3300", "bytes": 3840}])
        self.assertEqual(report["prc_completions"], [{"completed": 1, "sequence": 93, "base": "0x2040000"}])
        self.assertEqual(report["loader1_writes"], [{"write": 1, "address": "0xfe98a000", "bytes": 3840}])
        self.assertEqual(report["frame_feed"], self.trace["frame_feed"])
        self.assertEqual(report["frame_events"]["timing"][0]["period_ns"], 3)
        self.assertNotIn(str(self.feed), json.dumps(report))
        self.assertEqual(set(report["frame_feed"][0]), {"sequence", "index", "time_ns", "sha256"})


if __name__ == "__main__":
    unittest.main()
