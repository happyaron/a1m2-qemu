"""Private paired capture required. No graph execution, images or SDK needed."""
from copy import deepcopy
import json
import os
from pathlib import Path
from hashlib import sha256
from struct import unpack_from
import tempfile
from unittest.mock import patch
import unittest

from vm import native_sema, observe, sema_frame, sema_pixels
from vm.frame_source import pattern_frames
from vm.prepare import ROOT, SLOTS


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

    def test_native_workers_compact_labels_and_publish_their_own_ack(self):
        # Exercise CPU scheduling with deterministic labels. The separate
        # opt-in simulator test covers the actual network output.
        frame = sema_frame.level0(next(pattern_frames()))
        mask = bytes(range(256)) * 225
        scratch = ROOT / ".tmp"
        scratch.mkdir(exist_ok=True)
        with (tempfile.TemporaryDirectory(dir=scratch) as tmp,
              patch.object(native_sema.sema_host, "simulate", return_value=mask) as run):
            reply = Path(tmp) / "test.reply"
            result = native_sema.replay(self.report, self.descriptors, frame=frame, exe="test", reply=reply)
            raw = reply.read_bytes()
        self.assertEqual(run.call_count, 1)
        _, graph, image, prior = run.call_args.args
        self.assertEqual(sha256(graph).hexdigest(), SLOTS[5]["sha256"])
        self.assertEqual(image, sema_pixels.planar_rgb(sema_pixels.resize_uyvy(frame)))
        self.assertEqual(prior, bytes(57600))
        self.assertEqual([op["irq"] for op in result["stages"]], [141, 140, 140, 140, 141, 140])
        self.assertEqual(result["gpio_levels"], [0])
        self.assertEqual(result["ack"], [0, 0x104dfe00, 0x550, 1])
        self.assertEqual(raw[:8], b"SEMA0001")
        self.assertEqual(raw[8:40], sha256(self.descriptors).digest())
        self.assertEqual(raw[40:72], sha256(graph).digest())
        self.assertEqual(list(unpack_from("<8I", raw, 72)), self.report["commands"][2] + result["ack"])
        self.assertEqual(raw[104:136], sha256(frame).digest())
        self.assertEqual(raw[136:168], sha256(raw[168:]).digest())
        self.assertEqual(raw[168:], sema_pixels.compact_mask(mask))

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
