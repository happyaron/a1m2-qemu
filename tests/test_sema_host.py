"""The segmentation backend must fail before executing a different NBG."""
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from vm import sema_host


class StockGraphTests(unittest.TestCase):
    @patch("vm.sema_host.subprocess.run")
    def test_size_compatible_substitute_never_reaches_simulator(self, run):
        graph = bytes(sema_host.SLOTS[5]["size"])
        with self.assertRaisesRegex(ValueError, "byte-identical"):
            sema_host.simulate(Path("missing"), graph, bytes(172800), bytes(57600))
        run.assert_not_called()

    def test_every_output_must_arrive_and_warnings_survive_capture(self):
        graph = b"synthetic"
        outputs = [bytes([i, i + 1]) for i in range(12)]

        def simulate(argv, *, cwd, **_):
            self.assertEqual((cwd / "stock.nb").read_bytes(), graph)
            for i, tensor in enumerate(outputs):
                (cwd / f"output_{i:02}.raw").write_bytes(tensor)
            return CompletedProcess(argv, 0, stdout=b"Warning: SRAM overlap\n",
                                    stderr=b"Warning: SRAM overlap\n")

        slot = {"sha256": sha256(graph).hexdigest()}
        with (patch.dict(sema_host.SLOTS, {18: slot}), patch("vm.sema_host.subprocess.run", simulate),
              tempfile.TemporaryDirectory(dir=Path.cwd()) as work, redirect_stderr(StringIO()) as log):
            args = (Path(work) / "runner", 18, graph, (b"123",), (3,), (2,) * 12)
            self.assertEqual(sema_host.run_stock(*args), (outputs, 2))
            self.assertIn("2 SRAM overlap warnings", log.getvalue())
            outputs[9] = b"\x5a\x5a"
            with self.assertRaisesRegex(ValueError, "output_09"):
                sema_host.run_stock(*args)
            outputs.pop(9)
            with self.assertRaises(ValueError):
                sema_host.run_stock(*args)
