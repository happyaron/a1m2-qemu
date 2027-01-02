from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest

from vm import bird_host, bird_replay, native_bird as bird, native_sema, sema_frame


@unittest.skipUnless(os.getenv("A1M2_BIRD_CAPTURE") and os.getenv("A1M2_BIRD_FEED"),
                     "private captured Bird list and feed required")
class NativeBirdTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture = Path(os.environ["A1M2_BIRD_CAPTURE"])
        cls.data = (capture / "adam-11-10752600.bin").read_bytes()
        cls.parameters = (capture / "adam-12-10752900.bin").read_bytes()
        cls.frame = sema_frame.level0(Path(os.environ["A1M2_BIRD_FEED"]).read_bytes())
        cls.graph = bird_host.stock_graph(bird_host.DEV / "nflasha15_unpacked" /
                                          bird_host.NAB.lstrip("/"), 7)

    def test_empty_command_after_second_scene(self):
        machine = native_sema.SegmentationMachine(b"", True, 0x13000000)
        machine.operations = 0
        machine.cpu.mem_write(0x0ff00000, bytes(12))
        self.assertEqual(machine.submit([0, 0x0ff00000, 12, 0]), [0, 0x0ff00000, 12, 1])
        self.assertEqual(machine.edges, [0])
        self.assertEqual(machine.stages, [])

    def test_three_crops_and_native_jnp_completion(self):
        crops = []
        heatmap = bytearray(3072)
        for i, cell in enumerate((123, 249, 563)):
            heatmap[i * 1024 + cell] = 200 - i * 4

        def execute(image):
            self.assertEqual(len(image), 128 * 128 * 3)
            crops.append(image)
            return bytes(3), bytes(heatmap), bytes(3), bytes(3)

        result, report = bird.replay(self.data, self.parameters, graph=self.graph,
                                     frame=self.frame, execute=execute)
        self.assertEqual(len(crops), 3)
        self.assertEqual(len(set(crops)), 3)
        self.assertEqual(crops[0][96 * 128:128 * 128], bytes(32 * 128))
        self.assertEqual(report["ack"], [0, bird.LIST, 0x180, 1])
        self.assertEqual(report["gpio_levels"], [0])
        self.assertEqual([stage["irq"] for stage in report["stages"]], [141, 140] * 3)
        self.assertEqual(report["jnp"]["counts"], [1] * 9)
        self.assertEqual(len(result), 0x520)
        self.assertEqual(result[0x84:0x8d], bytes([1]) * 9)
        self.assertEqual(report["result_sha256"], sha256(result).hexdigest())

    @unittest.skipUnless(os.getenv("A1M2_BIRD_CACHE"), "real slot 7 tensor cache required")
    def test_saved_tensor_cache_reproduces_paired_reply(self):
        cache = Path(os.environ["A1M2_BIRD_CACHE"])
        index = 0

        def execute(image):
            nonlocal index
            slot = cache / f"slot7-{index:02d}"
            index += 1
            self.assertEqual(image, (slot / "input.raw").read_bytes())
            return bird_host.read_outputs(slot, 7)

        result, report = bird.replay(self.data, self.parameters, graph=self.graph,
                                     frame=self.frame, execute=execute)
        expected = json.loads((cache / "report.json").read_text())
        self.assertEqual(index, 3)
        self.assertEqual(result, (cache / "result.bin").read_bytes())
        self.assertEqual(report["result_sha256"], expected["result_sha256"])
        self.assertEqual(report["jnp"], expected["jnp"])
        index = 0
        with tempfile.TemporaryDirectory(dir=cache.parent) as work:
            directory = Path(work)
            (directory / "request.bin").write_bytes(self.data + self.parameters + self.frame)
            execution = bird_replay.request(directory, lambda graph, image: execute(image))
            reply = (directory / "result.reply").read_bytes()
            self.assertEqual(reply[:8], b"BIRDXED1")
            self.assertEqual(reply[8:40], sha256(self.data + self.parameters).digest())
            self.assertEqual(reply[104:136], sha256(self.frame).digest())
            self.assertEqual(reply[168:], result)
            self.assertEqual(execution["result_sha256"], report["result_sha256"])
