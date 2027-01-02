import tempfile
import unittest
from pathlib import Path

from vm import bird_host


class BirdHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = bird_host.ROOT / ".tmp"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name)
        cls.vision = bird_host.build_vision(cls.work)

    def test_raster_letterboxes_planar_rgb(self):
        frame = bytes((10, 20, 30)) * (640 * 480)
        tensor = bird_host.raster(self.vision, frame, 320)
        edge = bytes([128]) * (320 * 40)
        self.assertEqual(tensor, b"".join(edge + bytes([c]) * (320 * 240) + edge
                                          for c in (10, 20, 30)))

    def test_proposal_projects_from_letterboxed_raster(self):
        outputs = [bytes(size) for size in bird_host.OUTPUT_SIZES[8]]
        self.assertEqual(bird_host.proposals(self.vision, outputs), [])
        classes = bytearray(outputs[1])
        classes[40 * 40 + 20 * 40 + 20] = 255
        outputs[1] = bytes(classes)
        outputs[8] = bytes([129]) * len(outputs[8])
        region, = bird_host.proposals(self.vision, outputs)
        self.assertEqual(region["box"], [305, 189, 351, 307])
        self.assertEqual(region["crop"], [300, 177, 356, 319])
        self.assertGreater(region["score"], 0.99)

    def test_detector_output_validation_expects_three_unwritten_bindings(self):
        with tempfile.TemporaryDirectory(dir=self.work) as directory:
            work = Path(directory)
            outputs = []
            for i, size in enumerate(bird_host.OUTPUT_SIZES[8]):
                tensor = bytes([0x5A if i in (0, 7, 14) else 0]) * size
                outputs.append(tensor)
                (work / f"output_{i:02}.raw").write_bytes(tensor)
            self.assertEqual(bird_host.read_outputs(work, 8), outputs)
            (work / "output_01.raw").write_bytes(b"\x5a" * 48000)
            with self.assertRaisesRegex(ValueError, "binding 1"):
                bird_host.read_outputs(work, 8)


if __name__ == "__main__":
    unittest.main()
