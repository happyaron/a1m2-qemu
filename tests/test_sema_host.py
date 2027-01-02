"""The segmentation backend must fail before executing a different NBG."""
from pathlib import Path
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
