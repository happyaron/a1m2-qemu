"""Exercise the scene pixel model and, with a private capture, Adam scheduling."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import pack_into
from unittest.mock import patch
import unittest

from vm import native_scene, sema_frame
from vm.prepare import SLOTS


class ScenePixelTests(unittest.TestCase):
    def test_box_resize_preserves_chroma_layout_and_constant_regions(self):
        left = bytes((128, 16, 128, 16))
        right = bytes((0, 235, 255, 235))
        row = left * 160 + right * 160
        scaled = native_scene.resize_uyvy(row * 360)
        self.assertEqual(len(scaled), 224 * 224 * 2)
        self.assertEqual(scaled, (left * 56 + right * 56) * 224)
        planar = native_scene.planar_rgb(scaled)
        n = 224 * 224
        for channel in range(3):
            self.assertEqual(planar[channel * n:channel * n + 112], bytes((16,)) * 112)
        self.assertEqual((planar[112], planar[n + 112], planar[2 * n + 112]), (255, 200, 0))


CAPTURE = ("A1M2_SCENE_REPORT", "A1M2_SCENE_LIST", "A1M2_SCENE_FEED")


@unittest.skipUnless(all(os.environ.get(key) for key in CAPTURE),
                     "Set A1M2_SCENE_REPORT, A1M2_SCENE_LIST and A1M2_SCENE_FEED")
class NativeSceneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        report, descriptors, feed = (Path(os.environ[key]) for key in CAPTURE)
        cls.trace = json.loads(report.read_text())
        cls.data = descriptors.read_bytes()
        cls.frame = sema_frame.recorded_frame(feed, cls.trace)

    def test_native_scene_bindings_and_mailbox(self):
        scores = bytes(range(13))
        with patch.object(native_scene.sema_host, "simulate_scene", return_value=scores) as simulate:
            report = native_scene.replay(self.trace, self.data, frame=self.frame, exe="test")
        self.assertEqual(simulate.call_count, 1)
        _, graph, image = simulate.call_args.args
        self.assertEqual(sha256(graph).hexdigest(), SLOTS[4]["sha256"])
        self.assertEqual(image, native_scene.planar_rgb(native_scene.resize_uyvy(self.frame)))
        self.assertEqual([op["irq"] for op in report["stages"]], [141, 140])
        self.assertEqual(report["stages"][1]["size"], [224, 224])
        self.assertEqual(report["output"], {"address": "0x104dfcd0", "bytes": 64})
        self.assertEqual(report["ack"], [0, 0x10496000, 0x4d0, 1])
        self.assertEqual(report["gpio_levels"], [1])
        self.assertEqual(report["scores"], list(scores))
        self.assertEqual(report["result_sha256"], sha256(scores + bytes(51)).hexdigest())

    def test_rejects_unmatched_descriptors_frame_and_command(self):
        data = bytearray(self.data)
        data[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "Scene list or command"):
            native_scene.verify_capture(self.trace, data, self.frame)
        frame = bytearray(self.frame)
        frame[0] ^= 1
        with self.assertRaisesRegex(ValueError, "Scene frame"):
            native_scene.verify_capture(self.trace, self.data, frame)
        trace = deepcopy(self.trace)
        trace["commands"][3][2] -= 1
        with self.assertRaisesRegex(ValueError, "Scene list or command"):
            native_scene.verify_capture(trace, self.data, self.frame)

    def test_new_frame_keeps_original_command_checks(self):
        new_frame = bytes(len(self.frame))
        with patch.object(native_scene.sema_host, "simulate_scene", return_value=bytes(13)):
            report = native_scene.replay(self.trace, self.data, frame=new_frame, exe="test", new_frame=True)
        self.assertFalse(report["matches_capture"])
        self.assertEqual(report["frame_sha256"], sha256(new_frame).hexdigest())
        with self.assertRaisesRegex(ValueError, "Scene list or command"):
            native_scene.verify_capture(self.trace, self.data[:-1], new_frame, new_frame=True)

    def test_alternate_adam_frame_buffer(self):
        trace = deepcopy(self.trace)
        data = bytearray(self.data)
        source = 0x13258000
        pack_into("<3I", data, 0x78, source, source, source)
        trace["adam_frame"]["adam"] = hex(source)
        trace["adam_list"]["source"] = hex(source)
        trace["adam_writes"][0]["address"] = hex(source)
        trace["adam_writes"][-1]["sha256"] = sha256(data).hexdigest()
        with patch.object(native_scene.sema_host, "simulate_scene", return_value=bytes(13)):
            report = native_scene.replay(trace, bytes(data), frame=self.frame, exe="test")
        self.assertEqual(report["stages"][0]["source"], hex(source))
