from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vm import bird_host, bird_replay, native_bird as bird, native_eye_job, native_sema, sema_frame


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

    def test_cache_requires_identical_graph_and_image(self):
        outputs = [bytes([0x5a if i == 2 else 0]) * n
                   for i, n in enumerate(bird_host.OUTPUT_SIZES[7])]
        with tempfile.TemporaryDirectory(dir=bird_host.ROOT / ".tmp") as work, patch.object(
                bird_host, "execute", return_value=(outputs, 0)) as execute, patch("builtins.print"):
            cache = Path(work) / "cache"
            image = bytes(3 * 128 ** 2)
            for _ in range(2):
                self.assertEqual(bird_replay.infer(None, self.graph, image, cache), outputs)
            self.assertEqual(execute.call_count, 1)
            bird_replay.infer(None, self.graph, bytes([1]) + image[1:], cache)
            bird_replay.infer(None, self.graph[:-1] + bytes([self.graph[-1] ^ 1]), image, cache)
            self.assertEqual(execute.call_count, 3)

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
        self.assertEqual(report["stages"][1]["descriptor_offset"], [0, -16])
        self.assertEqual(report["stages"][1]["destination_offset"], [0, 0])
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
            self.assertEqual(reply[:8], b"BIRDXED3")
            self.assertEqual(reply[8:40], sha256(self.data + self.parameters).digest())
            self.assertEqual(reply[104:136], sha256(self.frame).digest())
            self.assertEqual(reply[168:], result)
            self.assertEqual(execution["result_sha256"], report["result_sha256"])


class NativeBirdLayoutTests(unittest.TestCase):
    def test_result_sizes_match_stock_xed_driver(self):
        region = (281, 324, 87, 87, 0)
        for count in range(1, 9):
            with self.subTest(count=count):
                job = native_eye_job.EyeJob([region] * count, (640, 360))
                self.assertEqual(bird.result_size(count), job.result_size)


@unittest.skipUnless(os.getenv("A1M2_BIRD_FOUR_CAPTURE") and os.getenv("A1M2_BIRD_FOUR_FEED"),
                     "private four-region Bird capture and feed required")
class NativeBirdFourRegionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture = Path(os.environ["A1M2_BIRD_FOUR_CAPTURE"])
        cls.data = (capture / "four-list.bin").read_bytes()
        cls.parameters = (capture / "four-params.bin").read_bytes()
        cls.frame = sema_frame.level0(Path(os.environ["A1M2_BIRD_FOUR_FEED"]).read_bytes())
        cls.graph = bird_host.stock_graph(bird_host.DEV / "nflasha15_unpacked" /
                                          bird_host.NAB.lstrip("/"), 7)

    def test_clipped_crops_use_programmed_converter_bindings(self):
        crops = []

        def execute(image):
            crops.append(image)
            return bytes(3), bytes([232]) * 3072, bytes(3), bytes(3)

        result, report = bird.replay(self.data, self.parameters, graph=self.graph,
                                     frame=self.frame, execute=execute)
        self.assertEqual(report["regions"], 4)
        self.assertEqual(report["ack"], [0, bird.LIST, 0x180, 1])
        self.assertEqual(report["gpio_levels"], [0])
        self.assertEqual(len(report["padding_fills"]), 4)
        self.assertEqual([stage["irq"] for stage in report["stages"]], [141, 140] * 4)
        resize, convert = report["stages"][::2], report["stages"][1::2]
        self.assertEqual([stage["crop"] for stage in resize],
                         [[0, 0, 640, 368], [0, 0, 636, 360],
                          [64, 0, 576, 360], [0, 0, 416, 360]])
        self.assertEqual([stage["size"] for stage in resize], [[80, 46], [106, 60], [128, 90], [104, 90]])
        self.assertEqual([stage["descriptor_offset"] for stage in convert],
                         [[-24, -41], [-11, -34], [0, -19], [-12, -19]])
        self.assertEqual([stage["destination_offset"] for stage in convert], [[0, 0]] * 4)
        self.assertEqual([stage["source_pitch"] for stage in convert], [256] * 4)
        self.assertEqual([stage["destination_pitch"] for stage in convert], [128] * 4)
        self.assertEqual(len(set(crops)), 4)
        for image, stage in zip(crops, resize):
            width, height = stage["size"]
            for channel in range(3):
                start = channel * 128 * 128
                for row in range(height):
                    self.assertEqual(image[start + row * 128 + width:start + (row + 1) * 128],
                                     bytes(128 - width))
                self.assertEqual(image[start + height * 128:start + 128 * 128],
                                 bytes((128 - height) * 128))
        self.assertEqual(report["jnp"]["counts"], [1] * 12)
        self.assertEqual(len(result), 0x6a0)
        self.assertEqual(result[0x84:0x90], bytes([1]) * 12)

    @unittest.skipUnless(os.getenv("A1M2_BIRD_FOUR_CACHE"), "real four-region slot 7 tensor cache required")
    def test_saved_tensor_cache_reproduces_reply(self):
        cache = Path(os.environ["A1M2_BIRD_FOUR_CACHE"])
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
        self.assertEqual(index, 4)
        self.assertEqual(report["jnp"], expected["jnp"])
        self.assertEqual(result, (cache / "result.bin").read_bytes())
