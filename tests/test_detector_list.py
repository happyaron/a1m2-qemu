"""Build detector list and transfer evidence without firmware or captured data."""
from hashlib import sha256
from struct import pack_into
import unittest

from vm.detector_list import verify_capture


class DetectorListTests(unittest.TestCase):
    def setUp(self):
        data = self.data = bytearray(0x2860)
        base, self.source = 0x10550c00, 0x13000000
        command = [0, base, 0x74, 0]
        classifiers = [0x7c0 + i * 0x414 for i in range(8)]
        entries = [(0, 2, 0x74), (1, 2, 0x11c), (0x10, 8, 0x530), (2, 2, 0x53c),
                   (0x10, 6, 0x59c), (0, 2, 0x61c), *((1, 2, o) for o in classifiers)]
        pack_into("<I", data, 0, 14)
        for i, (kind, op, offset) in enumerate(entries):
            pack_into("<HHI", data, 4 + 8 * i, kind, op, base + offset)

        for offset, geometry, count in ((0x74, 0x012001a0, 1), (0x61c, 0x00400020, 8)):
            pack_into("<6I", data, offset + 0x5c, 0x01680280, 640, *([self.source] * 3), geometry)
            pack_into("<I", data, offset + 0x80, count)
        detector_input = 0x0ff00000
        pack_into("<I", data, 0x74 + 0x84, detector_input)
        pack_into("<7I", data, 0x11c, 18, 0, 0, 1, 12, detector_input, 0x57c00)
        outputs = [0x83a0, 0x750, 0x83a0, 0x10740, 0xea0, 0x10740, 0x750,
                   0xea0, 0xea0, 0xea0, 0xea0, 0x750]
        address = 0x0ff57c00
        for i, size in enumerate(outputs):
            pack_into("<2I", data, 0x11c + 0x214 + 8 * i, address, size)
            address += size
        pack_into("<I", data, 0x59c + 0x24, 0x10553f00)
        for i, offset in enumerate(classifiers):
            crop = 0x0ffcdc80 + i * 0x1800
            pack_into("<I", data, 0x61c + 0x84 + i * 0x24, crop)
            pack_into("<7I", data, offset, 14, 0, 0, 1, 1, crop, 0x1800)
            pack_into("<2I", data, offset + 0x214, 0x10553f10 + 0x40 * i, 0x40)

        frames, lists = "0x68ae3b", "0x68adef"
        first = dict(id=3, type=8, callback=frames, host_us=1,
                     copies=[dict(cp="0x33efba00", adam="0x13258000", bytes=460800)])
        frame = dict(id=11, type=8, callback=frames, host_us=3,
                     copies=[dict(cp="0x3400ae00", adam=hex(self.source), bytes=460800)])
        upload = dict(id=12, type=8, callback=lists, host_us=4,
                      copies=[dict(cp="0x42726e00", adam=hex(base), bytes=0x2860)])
        self.samples = {
            "adam_command_queue": [first, frame, upload, dict(id=13, type=4, callback="0x68ae15",
                                                             host_us=5, request=command)],
            "adam_job_done": [dict(id=id_, type=39, status=0, target=target)
                              for id_, target in ((3, frames), (11, frames), (12, lists))],
            "frame_job_result": [3, 11], "frame_job_callback": [0, 0],
            "power_down_result": [0, 0], "wake_queued": [0, 0], "wake_dispatch": [14, 14],
            "adam_gpio_other": [[9, 11], [9, 11]],
            "adam_gpio_event": [6, 6, 14, 6, 6, 6, 14, 6],
            "adam_spi_cmd": [[], [], command.copy()], "adam_spi_result": [0, 0, 0, 0],
        }
        header = "header 00000501 0fe00000 00000010 00000000 bytes=16"
        self.trace = {
            "cp": dict(samples=self.samples, hits={"adam_strobe": 6}),
            "prc_planes": [dict(base="0x3400ae00", host_us=2, bytes=460800, sha256="2" * 64)],
            "adam_writes": [dict(address="0x13258000", host_us=2, bytes=460800, sha256="1" * 64),
                            dict(address=hex(self.source), host_us=6, bytes=460800, sha256="2" * 64),
                            dict(address=hex(base), host_us=7, bytes=0x2860, sha256=self.list_sha)],
            "commands": [[]] * 4 + [[1, 0, 0, 0], command.copy()],
            "completion": [""] * 10 + ["power-down matched", "P17.0 low ack=1",
                                       "P9.11 wake pulse", "P17.0 high wake=1"],
            "adam_spi": [header, header, "request phase=1", header, "request phase=2",
                         "DMA9 buffer bytes=16", "DMA3 buffer bytes=16", "request phase=3", "receipt bytes=16"],
            "adam_pending": 1,
        }

    @property
    def list_sha(self):
        return sha256(self.data).hexdigest()

    def test_returns_the_second_frame_and_exact_graph_order(self):
        self.assertEqual(verify_capture(self.trace, self.data),
                         dict(source=hex(self.source), frame_sha256="2" * 64, list_sha256=self.list_sha,
                              graph_ids=[18, 14, 14, 14, 14, 14, 14, 14, 14]))

    def test_list_hash_must_match_the_transfer(self):
        self.data[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "queued DMA copy"):
            verify_capture(self.trace, self.data)

    def test_structural_changes_are_rejected_even_at_the_correct_hash(self):
        for offset in (0, 8, 0x74 + 0x64, 0x11c + 0x10, 0x61c + 0x80,
                       0x7c0 + 0x14, 0x244c + 0x218):
            with self.subTest(offset=hex(offset)):
                self.data[offset] ^= 1
                self.trace["adam_writes"][-1]["sha256"] = self.list_sha
                with self.assertRaises(ValueError):
                    verify_capture(self.trace, self.data)
                self.data[offset] ^= 1

    def test_prior_callbacks_cannot_confirm_either_new_copy(self):
        done = self.samples["adam_job_done"]
        for index in (1, 2):
            with self.subTest(index=index):
                self.samples["adam_job_done"] = done[:index] + done[index + 1:]
                with self.assertRaises(ValueError):
                    verify_capture(self.trace, self.data)

    def test_prc_rotation_during_the_transfer_is_rejected(self):
        planes = self.trace["prc_planes"]
        planes.append(dict(planes[0], host_us=4, sha256="3" * 64))
        with self.assertRaisesRegex(ValueError, "PRC plane"):
            verify_capture(self.trace, self.data)

    def test_second_wake_requires_both_cp_and_device(self):
        self.samples["wake_dispatch"][1] = 0
        with self.assertRaisesRegex(ValueError, "power-down and wake"):
            verify_capture(self.trace, self.data)
        self.samples["wake_dispatch"][1] = 14
        self.trace["completion"].pop()
        with self.assertRaisesRegex(ValueError, "power-down and wake"):
            verify_capture(self.trace, self.data)

    def test_requires_both_command_views_bus_receipt_and_device_launch(self):
        for rows, i in ((self.trace["commands"], 5), (self.samples["adam_spi_cmd"], 2),
                        (self.samples["adam_spi_result"], 3), (self.trace["adam_spi"], -1)):
            with self.subTest(i=i):
                original, rows[i] = rows[i], None
                with self.assertRaisesRegex(ValueError, "command receipt or P0.6 launch"):
                    verify_capture(self.trace, self.data)
                rows[i] = original
        self.trace["adam_pending"] = 0
        with self.assertRaisesRegex(ValueError, "P0.6 launch"):
            verify_capture(self.trace, self.data)
