"""Synthetic segmentation descriptors, with no CP code or captured inputs."""
from hashlib import sha256
from struct import pack_into
import unittest

from vm import adam_list


class SegmentationListTests(unittest.TestCase):
    def setUp(self):
        self.data = data = bytearray(0x63c)
        pack_into("<I", data, 0, 4)
        for i, (kind, op, offset) in enumerate(((0, 2, 0x40), (0, 1, 0xf0),
                                                  (1, 2, 0x150), (0, 1, 0x570))):
            pack_into("<HHI", data, 4 + 8 * i, kind, op, adam_list.BASE + offset)
        pack_into("<4HI", data, 0x9c, 640, 360, 640, 0, 0x13000000)
        pack_into("<9I", data, 0x150, 5, 0, 0, 2, 1, 0x104e0440, 172800, 0x1050a740, 57600)
        pack_into("<II", data, 0x364, 0x1050a740, 57600)
        pack_into("<HH", data, 0x594, 64, 36)
        pack_into("<I", data, 0x5a8, 0x10518840)

    def writes(self):
        return [{"address": hex(adam_list.BASE + offset), "bytes": n,
                 "sha256": sha256(self.data[offset:offset + n]).hexdigest()}
                for offset, n in adam_list.SPANS]

    def test_mask_alias_and_downsampling(self):
        report = adam_list.decode(self.data, self.writes())
        self.assertEqual(report["graph"], 5)
        self.assertEqual(report["source"], "0x13000000")
        self.assertEqual(report["inputs"][0]["bytes"], 320 * 180 * 3)
        self.assertEqual(report["inputs"][1], report["output"])
        self.assertEqual(report["result_size"], [64, 36])
        self.assertEqual(report["result"], "0x10518840")

    def test_all_seven_transfers_are_required(self):
        writes = self.writes()
        with self.assertRaises(ValueError):
            adam_list.decode(self.data, writes[:-1])
        for offset, n in adam_list.SPANS:
            altered = self.data.copy()
            altered[offset + n - 1] ^= 1
            with self.assertRaisesRegex(ValueError, "differs from DMA"):
                adam_list.decode(altered, writes)

    def test_bad_pointer_is_rejected_even_when_the_hash_matches(self):
        self.data[8] ^= 1
        with self.assertRaisesRegex(ValueError, "procedure order"):
            adam_list.decode(self.data, self.writes())
