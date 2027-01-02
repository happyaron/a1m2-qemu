from hashlib import sha256
import json
import os
from pathlib import Path
from struct import unpack_from
import tempfile
import unittest

from vm import bird_host, bird_replay, native_mixed, sema_frame


@unittest.skipUnless(os.getenv("A1M2_BIRD_MIXED_CAPTURE") and os.getenv("A1M2_BIRD_MIXED_FEED"),
                     "private mixed Bird capture and feed required")
class NativeMixedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture = Path(os.environ["A1M2_BIRD_MIXED_CAPTURE"])
        cls.data = (capture / "adam-23-10752600.bin").read_bytes()
        cls.parameters = (capture / "adam-24-10752900.bin").read_bytes()
        cls.frame = sema_frame.level0(Path(os.environ["A1M2_BIRD_MIXED_FEED"]).read_bytes())
        nab = bird_host.DEV / "nflasha15_unpacked" / bird_host.NAB.lstrip("/")
        cls.graphs = {slot: bird_host.stock_graph(nab, slot) for slot in (7, 8)}

    def test_stock_postprocessors_share_one_hif_completion(self):
        inputs = {}

        def execute(slot, image):
            inputs[slot] = image
            if slot == 7:
                return bytes(3), bytes([200]) * 3072, bytes(3), bytes(3)
            return tuple(bytes(size) for size in bird_host.OUTPUT_SIZES[slot])

        for level in (0, 1):
            with self.subTest(level=level):
                result, report = native_mixed.replay(self.data, self.parameters, graphs=self.graphs,
                                                     frame=self.frame, execute=execute, completion_level=level)
                self.assertEqual(report["graph_ids"], [7, 8])
                self.assertEqual(report["jnp"]["counts"], [1, 1, 1])
                self.assertEqual(report["postprocess_dma"],
                                 [{"source": "0xffb2030", "destination": "0xfe99aa0", "bytes": 0xc80a}])
                self.assertEqual(report["ack"], [0, 0x10752600, 0x180, 1])
                self.assertEqual(report["gpio_levels"], [level])
                self.assertEqual([stage["irq"] for stage in report["stages"]], [141, 140] * 2)
                self.assertEqual([stage["size"] for stage in report["stages"][::2]], [[104, 90], [320, 180]])
                self.assertEqual([stage["destination_pitch"] for stage in report["stages"][1::2]], [128, 320])
                self.assertEqual(report["stages"][3]["descriptor_offset"], [0, -70])
                self.assertEqual(report["stages"][3]["destination_offset"], [0, 0])
                self.assertEqual(len(inputs[7]), 128 * 128 * 3)
                self.assertEqual(len(inputs[8]), 320 * 320 * 3)
                self.assertEqual(inputs[8][180 * 320:320 * 320], bytes(140 * 320))
                self.assertEqual(report["xed"], {"address": "0xfff0000", "bytes": 0x220})
                self.assertEqual(report["xhd"], {"address": "0xfff0220", "bytes": 0x260, "valid_bytes": 4})
                self.assertEqual(len(result), 0x480)
                self.assertEqual(result[0x84:0x87], bytes([1, 1, 1]))
                self.assertEqual(unpack_from("<I", result, 0x220), (0,))

    @unittest.skipUnless(os.getenv("A1M2_BIRD_MIXED_CACHE"), "real mixed slot 7 and 8 tensors required")
    def test_stock_tensor_cache_reproduces_wire_reply(self):
        cache = Path(os.environ["A1M2_BIRD_MIXED_CACHE"])
        slots = []

        def execute(graph, image):
            slot = 7 if graph == self.graphs[7] else 8
            self.assertEqual(graph, self.graphs[slot])
            slots.append(slot)
            directory = cache / f"slot{slot}-00"
            self.assertEqual(image, (directory / "input.raw").read_bytes())
            return bird_host.read_outputs(directory, slot)

        expected = json.loads((cache / "report.json").read_text())
        packet = self.data + self.parameters
        with tempfile.TemporaryDirectory(dir=cache.parent) as work:
            directory = Path(work)
            (directory / "request.bin").write_bytes(packet + self.frame)
            report = bird_replay.request(directory, execute)
            reply = (directory / "result.reply").read_bytes()
        self.assertEqual(slots, [7, 8])
        self.assertEqual(reply[:8], b"BIRDMIX1")
        self.assertEqual(reply[8:40], sha256(packet).digest())
        self.assertEqual(reply[40:72], sha256(self.graphs[7] + self.graphs[8]).digest())
        self.assertEqual(reply[104:136], sha256(self.frame).digest())
        self.assertEqual(reply[168:], (cache / "result.bin").read_bytes())
        self.assertEqual(report["result_sha256"], expected["result_sha256"])
