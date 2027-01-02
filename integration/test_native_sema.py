"""Private paired capture required. No graph execution, images or SDK needed."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest

from vm import native_sema, observe


@unittest.skipUnless(os.environ.get("A1M2_ADAM_REPORT") and os.environ.get("A1M2_ADAM_LIST"),
                     "Set A1M2_ADAM_REPORT and A1M2_ADAM_LIST for a paired command replay")
class NativeSegmentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads(Path(os.environ["A1M2_ADAM_REPORT"]).read_text())
        cls.descriptors = Path(os.environ["A1M2_ADAM_LIST"]).read_bytes()

    def test_native_image_registers_and_vip_bindings(self):
        result = native_sema.replay(self.report, self.descriptors)
        self.assertEqual(result["stopped_at"], "vip_run_network")
        self.assertFalse(result["inference"])
        self.assertFalse(result["pixel_processing"])
        resize, convert, mask = result["stages"]
        self.assertEqual([resize["input_pitch"], resize["output_pitch"]], [1280, 640])
        self.assertEqual(resize["dest"], convert["sources"][0])
        self.assertEqual(convert["size"], [320, 180])
        self.assertEqual(convert["dests"], mask["sources"])
        self.assertEqual(mask["size"], [320, 60])
        self.assertEqual(mask["dests"][0], result["output"]["address"])
        self.assertEqual(result["inputs"][1], result["output"])

    def test_mixed_or_incomplete_capture_cannot_reach_vip(self):
        altered = bytearray(self.descriptors)
        altered[0x150] ^= 1
        with self.assertRaisesRegex(ValueError, "differs from DMA"):
            native_sema.replay(self.report, altered)
        for stage in ("adam_spi_stage_irq", "adam_spi_fifo_irq", "adam_spi_status"):
            trace = deepcopy(self.report)
            trace["cp"]["first_hits"].remove(stage)
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "SSI"):
                observe.require_adam_command(trace)

    def test_mailbox_and_driver_must_agree(self):
        trace = deepcopy(self.report)
        trace["commands"][2][2] += 1
        with self.assertRaisesRegex(ValueError, "mailbox"):
            observe.require_adam_command(trace)
        trace = deepcopy(self.report)
        trace["cp"]["samples"]["adam_spi_result"][0] = 8
        with self.assertRaisesRegex(ValueError, "receipt"):
            observe.require_adam_command(trace)
