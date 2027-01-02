"""Compare the two AP RAM preloads using the user's local 4.00 defaults."""
import unittest

from vm.prepare import FW, power_on


class BirdSettingTests(unittest.TestCase):
    def test_only_recognition_target_changes(self):
        directory = FW / "0110_backup"
        path = directory.joinpath(*(directory / "MainDest.txt").read_text().splitlines())
        factory = power_on(path, False)
        bird = power_on(path, True)
        self.assertEqual(factory[0x9e10a], 1)
        self.assertEqual(bird[0x9e10a], 4)
        factory[0x9e10a] = 4
        self.assertEqual(bird, factory)
