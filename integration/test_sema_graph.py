"""Local x86 SDK runs with synthetic tensors and externally supplied stock graphs.

Set A1M2_FIRMWARE, TIM_VX_SDK (parser checkout), and TIM_VX_RGB_SDK
(6.4.8 runtime). For slot 5 execution set A1M2_RUN_SEMA_GRAPH=1 and
TIM_VX_SEMA_SDK to the 6.4.14 runtime.
No firmware, photographs, or captured run inputs are bundled.
"""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from vm import rgb_host, sema_host
from vm.frame_source import pattern_frames
from vm.sema_frame import level0
from vm.sema_pixels import first_mask, planar_rgb, resize_uyvy
from vm.prepare import DEV, ROOT, SLOTS


class SemaGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nab = DEV / "nflasha15_unpacked/data/ai_dict/default/default.nab"
        parser = rgb_host.TIM_VX.parent.parent / "src/tim/utils/nbg_parser/nbg_parser.c"
        if not nab.is_file() or not parser.is_file() or not (rgb_host.SDK / "include/VX/vx_khr_nn.h").is_file():
            raise unittest.SkipTest("Local stock dictionary and external TIM-VX parser/6.4.8 SDK required")
        scratch = ROOT / ".tmp"
        scratch.mkdir(exist_ok=True)
        cls.directory = tempfile.TemporaryDirectory(dir=scratch)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.work = Path(cls.directory.name)
        cls.exe = rgb_host.build_simulator(cls.work)
        cls.env = dict(os.environ, LD_LIBRARY_PATH=str(rgb_host.SDK / "lib"),
                       VIVANTE_SDK_DIR=str(rgb_host.SDK), VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
        cls.graphs = {}
        with nab.open("rb") as source:
            for slot in (5, 7):
                entry = SLOTS[slot]
                source.seek(entry["start"])
                graph = source.read(entry["size"])
                if len(graph) != entry["size"] or not graph.startswith(b"VPMN"):
                    raise ValueError("Expected stock 4.00 dictionary graph spans")
                if sha256(graph).hexdigest() != entry["sha256"]:
                    raise ValueError(f"Expected the stock 4.00 slot {slot} graph")
                cls.graphs[slot] = graph

    def execute(self, slot, inputs, expected_status=0):
        with tempfile.TemporaryDirectory(dir=self.work) as directory:
            work = Path(directory)
            (work / "graph.nb").write_bytes(self.graphs[slot])
            names = []
            for index, data in enumerate(inputs):
                path = work / f"input_{index}.raw"
                path.write_bytes(data)
                names.append(path.name)
            result = subprocess.run([self.exe, "graph.nb", *names], cwd=work, env=self.env,
                                    capture_output=True, timeout=210)
            self.assertEqual(result.returncode, expected_status,
                             (result.stdout + result.stderr).decode(errors="replace"))
            outputs = [path.read_bytes() for path in sorted(work.glob("output_*.raw"))]
            if expected_status:
                self.assertEqual(outputs, [])
            if expected_status == 1:
                # Exact-file-length rejection follows successful tensor binding.
                self.assertEqual(result.stderr, b"")
            return outputs

    def test_unchanged_single_input_cli(self):
        outputs = self.execute(7, [bytes(128 * 128 * 3)])
        self.assertEqual([len(data) for data in outputs], [3, 3072, 3, 3])
        self.assertTrue(any(data != bytes([0x5a]) * len(data) for data in outputs))

    def test_metadata_requires_exact_input_count(self):
        rgb, prior = bytes(320 * 180 * 3), bytes(320 * 180)
        self.execute(5, [rgb], expected_status=2)
        self.execute(5, [rgb, prior, prior], expected_status=2)
        self.execute(7, [bytes(128 * 128 * 3), prior], expected_status=2)

    def test_two_input_binding_requires_exact_second_input_size(self):
        rgb, prior = bytes(320 * 180 * 3), bytes(320 * 180)
        self.execute(5, [rgb, prior[:-1]], expected_status=1)
        self.execute(5, [rgb, prior + b"\x00"], expected_status=1)


@unittest.skipUnless(os.environ.get("A1M2_RUN_SEMA_GRAPH") == "1",
                     "Set A1M2_RUN_SEMA_GRAPH=1 for the 6.4.14 stock simulator replay")
class StockSegmentationTests(unittest.TestCase):
    def test_unchanged_graph_on_synthetic_prc_frame(self):
        slot = SLOTS[5]
        with (DEV / "nflasha15_unpacked/data/ai_dict/default/default.nab").open("rb") as nab:
            nab.seek(slot["start"])
            graph = nab.read(slot["size"])
        plane = level0(next(pattern_frames()))
        image = planar_rgb(resize_uyvy(plane))
        scratch = ROOT / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            exe = sema_host.build_simulator(directory)
            mask = sema_host.simulate(exe, graph, image, first_mask())
        self.assertEqual(sha256(mask).hexdigest(),
                         "7cfc6c147884df7ad8ff1aa152fd0f9a2b1c30b1075f9cd148ab0945e30c330c")


if __name__ == "__main__":
    unittest.main()
