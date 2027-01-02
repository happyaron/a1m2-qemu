from hashlib import sha256
from struct import pack_into, unpack
import unittest

from vm import bird_list, observe


class BirdTests(unittest.TestCase):
    def setUp(self):
        self.data = bytearray(0x180)
        self.params = bytearray(0x2640)
        pack_into("<I", self.data, 0, 7)
        for i, (engine, offset) in enumerate(bird_list.layout(3)):
            pack_into("<HHI", self.data, 4 + i * 8, engine, 2, bird_list.PARAMS + offset)
        for i in range(3):
            pack_into("<3I", self.params, 0xa8 * i + 0x5c, 0x01680280, 640, 0x13258000)
            pack_into("<7I", self.params, 0x540 + i * 0x414, 7, 0, 0, 1, 4, 0xff00000 + i * 0xc000, 0xc000)

    def test_all_three_regions_share_frame_and_graph(self):
        self.assertEqual(bird_list.decode(self.data, self.params)["graph_ids"], [7, 7, 7])
        for buf, offset in ((self.data, 56), (self.params, 0x64 + 0xa8), (self.params, 0xd68)):
            buf[offset] ^= 1
            with self.assertRaises(ValueError):
                bird_list.decode(self.data, self.params)
            buf[offset] ^= 1

    def test_check_both_transfers(self):
        info = bird_list.decode(self.data, self.params)
        frame = info["frame_sha256"] = "0f" * 32
        result = sha256(bytes(0x520)).hexdigest()
        command = bird_list.COMMAND
        report = dict(info, command=command, ack=[*command[:3], 1], gpio_levels=[0],
                      result_sha256=result, graph_sha256=observe.SLOTS[7]["sha256"])
        trace = dict(bird=info, xed=[f"matched frame={frame} result={result}", "ack=1",
                                     f"read bytes=1312 sha256={result}"])
        bird_list.require_delivery(trace, report)
        for field in ("list_sha256", "parameters_sha256", "frame_sha256", "result_sha256", "graph_sha256"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                bird_list.require_delivery(trace, {**report, field: "f0" * 32})

    def test_validity_is_measured_separately_from_peak_count(self):
        row = bytearray(0xc8)
        pack_into("<BB", row, 0xa9, 2, 3)
        pack_into("<f4xffB", row, 0x58, 0.875, 44, 53, 1)
        self.assertEqual(observe.decode("xed_gate", [1], [2]), dict(enabled=True, passing=2))
        self.assertFalse(observe.decode("xed_output", [], unpack("<50I", row))["valid"])
        row[0] = 1
        rec = observe.decode("xed_publish", [0, 0, 3], unpack("<50I", row))
        self.assertEqual(rec["records"][0]["left"], dict(score=0.875, x=44.0, y=53.0, visibility=1))
        self.assertEqual(observe.decode("xed_publish", [0, 0, 0], [])["records"], [])

    def test_twelve_plane_schedule(self):
        pack_into("<I", self.data, 0, 9)
        for i, (engine, offset) in enumerate(bird_list.layout(4)):
            pack_into("<HHI", self.data, 4 + i * 8, engine, 2, bird_list.PARAMS + offset)
        pack_into("<3I", self.params, 3 * 0xa8 + 0x5c, 0x01680280, 640, 0x13258000)
        pack_into("<7I", self.params, 0x540 + 3 * 0x414, 7, 0, 0, 1, 4, 0xff24000, 0xc000)
        self.assertEqual(bird_list.decode(self.data, self.params)["graph_ids"], [7] * 4)

    def test_published_eye_needs_matching_valid_record(self):
        point = dict(score=1.0, x=320, y=180, visibility=255)
        record = dict(valid=True, target=2, left=point, right=point)
        samples = dict(xed_output=[record] * 3, xed_publish=[dict(count=3, records=[record] * 3)],
                       bird_invalid=[0], xed_peak_bits=[[1, 0, 1]],
                       bird_left_min=[180], bird_right_min=[180], xed_threshold=[0.89])
        trace = {"cp": {"samples": samples}}
        self.assertEqual(bird_list.require_eye(trace), dict(eye="left", **point))
        for key, value in (("bird_invalid", [1]), ("bird_left_min", [256]), ("xed_publish", []),
                           ("xed_peak_bits", [[0, 0, 1]])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bird_list.require_eye({"cp": {"samples": {**samples, key: value}}})

    def test_mixed_requires_both_copies_at_one_callback(self):
        digest = "87" * 32
        fields = [40, 0x23, 0x68ae15, 2, 1, 0, 0, 0x34d86140, 0xfff0000, 0x220,
                  0x34d8a5e0, 0xfff0220, 0x260, int(digest, 16)]
        job = observe.decode("adam_job_done", [0, 0x68ae15], fields)
        trace = {"cp": {"samples": {"adam_job_done": [job]}},
                 "adam_writes": [dict(bytes=460800, sha256="image"),
                                 dict(address=hex(bird_list.LIST), sha256="list"),
                                 dict(address=hex(bird_list.PARAMS), sha256="params")],
                 "mixed": [f"matched frame=image result={digest}", "ack=1",
                           f"read bytes=1152 sha256={digest}"]}
        report = dict(regions=1, frame_sha256="image", list_sha256="list", parameters_sha256="params",
                      graph_ids=[7, 8], graph_sha256={str(s): observe.SLOTS[s]["sha256"] for s in (7, 8)},
                      command=bird_list.COMMAND, ack=[*bird_list.COMMAND[:3], 1],
                      result_sha256=digest, count=2)
        self.assertEqual(bird_list.require_mixed(trace, report)["count"], 2)
        job["copies"][1]["bytes"] -= 4
        with self.assertRaises(ValueError):
            bird_list.require_mixed(trace, report)
