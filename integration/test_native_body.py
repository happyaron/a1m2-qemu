from hashlib import sha256
import os
from pathlib import Path
from struct import unpack_from
import unittest

from vm import bird_host, native_body as body
from vm.native_xhd import CP_IMAGE


@unittest.skipUnless(CP_IMAGE.is_file(), "local ILCE-1M2 firmware required")
class NativeBodyTests(unittest.TestCase):
    def test_stock_bird_descriptor(self):
        data, params = body.synthetic_list()
        self.assertEqual(len(params), body.PARAMETER_BYTES)
        self.assertEqual(unpack_from("<IHHIHHIHHI", data),
                         (3, 0, 2, body.PARAMETERS,
                          1, 2, body.PARAMETERS + 0xa8,
                          0x10, 3, body.PARAMETERS + 0x4bc))
        self.assertEqual(unpack_from("<I", params, 0xa8), (8,))
        self.assertEqual(unpack_from("<I", params, 0x4c4), (body.RESULT,))

    @unittest.skipUnless(os.getenv("A1M2_BODY_CACHE"), "cached slot 8 tensors required")
    def test_cached_tensors_reach_native_body_packer(self):
        cache = Path(os.environ["A1M2_BODY_CACHE"])
        data, params = body.synthetic_list()
        graph = bird_host.stock_graph(bird_host.DEV / "nflasha15_unpacked" /
                                      bird_host.NAB.lstrip("/"), 8)
        planar = (cache / "input.raw").read_bytes()

        def execute(image):
            self.assertEqual(image, planar)
            return bird_host.read_outputs(cache, 8)

        result, report = body.replay(data, params, graph=graph, planar=planar, execute=execute)
        self.assertEqual(report["ack"], [0, body.LIST, len(data), 1])
        self.assertEqual(report["gpio_levels"], [0])
        self.assertEqual([stage["irq"] for stage in report["stages"]], [141, 140])
        self.assertEqual(report["input_sha256"], sha256(planar).hexdigest())
        self.assertEqual(len(result), body.RESULT_BYTES)
        self.assertEqual(report["output"]["valid_bytes"], 4 + 12 * unpack_from("<I", result)[0])
        self.assertEqual(report["result_sha256"], sha256(result).hexdigest())
        if report["input_sha256"] == "ed7fab31abbc71e7076624faf83bc0160faf761b20ee34bebc65764075a46537":
            self.assertEqual(report["count"], 1)
            self.assertEqual(report["result_sha256"],
                             "7ee34449d7caaba5520ec02d620a661ffe5176b781b445c425fddb74ffdc2da0")
