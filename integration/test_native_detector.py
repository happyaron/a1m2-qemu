"""Exercise captured slot 18 bindings and the JNP wait without accepting an IRQ."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from vm import detector_list, native_detector, sema_host
from vm.prepare import SLOTS


@unittest.skipUnless(os.environ.get("A1M2_DETECTOR_TRACE") and os.environ.get("A1M2_DETECTOR_FEED"),
                     "Set A1M2_DETECTOR_TRACE and A1M2_DETECTOR_FEED to a verified second frame")
class DetectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        trace = Path(os.environ["A1M2_DETECTOR_TRACE"])
        cls.trace = json.loads((trace / "verified.json").read_text())
        cls.packet = (trace / "detector-list.bin").read_bytes()
        cls.feed = Path(os.environ["A1M2_DETECTOR_FEED"])

    def test_native_handoff_preserves_output_planes_and_waits(self):
        outputs = [bytes([i]) * n for i, n in enumerate(detector_list.DETECTOR_OUTPUT_SIZES)]
        with patch.object(sema_host, "run_stock", return_value=(outputs, 3)) as run:
            report = native_detector.replay(self.trace, self.packet, feed=self.feed, exe="test")
        run.assert_called_once()
        _, slot, graph, (image,), lengths, sizes = run.call_args.args
        self.assertEqual(slot, 18)
        self.assertEqual(sha256(graph).hexdigest(), SLOTS[18]["sha256"])
        self.assertEqual(lengths, (len(image),))
        self.assertEqual(len(image), 416 * 288 * 3)
        self.assertEqual(sizes, detector_list.DETECTOR_OUTPUT_SIZES)
        self.assertEqual(report["sram_overlap_warnings"], 3)
        self.assertEqual(report["executed_graphs"], [18])
        self.assertEqual(report["jnp"]["size"], [52, 36])
        self.assertEqual(report["jnp"]["planes"], 20)
        self.assertEqual(report["jnp"]["source_sha256"], sha256(outputs[2] + outputs[11] + outputs[1]).hexdigest())
        self.assertEqual(report["stopped_at"], "jnp_start")
        self.assertIsNone(report["ack"])

    def test_changed_classifier_in_the_load_request_blocks_replay(self):
        trace = deepcopy(self.trace)
        slot = next(r for r in trace["requests"][0]["graphs"] if r["id"] == 14)
        slot["sha256"] = "00" * 32
        with patch.object(sema_host, "run_stock") as run, self.assertRaises(ValueError):
            native_detector.replay(trace, self.packet, feed=self.feed, exe="test")
        run.assert_not_called()
