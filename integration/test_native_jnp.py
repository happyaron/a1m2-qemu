from struct import unpack_from
import unittest

from vm.native_eye_job import BLOCK, EyeJob
from vm.native_jnp import EyeMachine

REGION = (281, 324, 87, 87, 0)


class EyeJobTests(unittest.TestCase):
    def test_configured_addresses_and_native_packing(self):
        regions = [REGION, (400, 160, 64, 64, 0)]
        job = EyeJob(regions, (640, 480))
        self.assertEqual(job.result, BLOCK + 0x2640)
        self.assertEqual(job.result_size, 0x3A0)
        self.assertEqual(job.schedule[-1], (2, 2, 0x25E0))
        for i, graph in enumerate(job.graphs):
            out = job.result + 16 * i
            self.assertEqual(unpack_from("<8I", graph, 0x214),
                             (out, 4, 0x0FF88000 + 3072 * i, 3072, out + 4, 4, out + 8, 4))

        # Leave all but the last 32x32 plane empty. Verify the IRQ, sparse
        # counts, dense hardware scratch words and native fixed-stride record.
        machine = EyeMachine(job)
        machine.cpu.mem_write(0x0FF88000 + 5 * 1024 + 16 * 32 + 16, bytes([252]))
        data = machine.dispatch(job.schedule[-1:])
        self.assertEqual(machine.jnp["threshold_bytes"], [32, 32, 48])
        self.assertEqual(machine.jnp["counts"], [0, 0, 0, 0, 0, 1])
        self.assertEqual(data[0x84:0x8A], bytes(machine.jnp["counts"]))
        self.assertEqual(unpack_from("<I", data, 0x9C + 5 * 0x80)[0], 1056 | 1056 << 13 | 63 << 26)
        first, second = machine.consume(data)
        self.assertFalse(first["left_eye"] or first["right_eye"] or first["nose"])
        self.assertEqual(second["nose"], ({"x": 401, "y": 161, "score": 1.0},))

    def test_empty_device_and_changed_score_heads(self):
        job = EyeJob([REGION], (640, 480))
        machine = EyeMachine(job)
        data = bytearray(machine.dispatch(job.schedule[-1:]))
        self.assertEqual(machine.jnp["counts"], [0] * 3)
        data[:3] = bytes([5, 10, 20])
        data[8:11] = bytes([123, 14, 99])
        result, = machine.consume(data)
        self.assertEqual(result["subject_class"], 2)
        self.assertEqual(result["visibility"], (123, 14, 99))
        self.assertFalse(result["left_eye"] or result["right_eye"] or result["nose"])
        data[4:7] = bytes([255, 13, 99])
        self.assertEqual(machine.consume(data)[0], result)
        data[0] = 255
        self.assertEqual(machine.consume(data)[0]["subject_class"], 0)
        data[8] = 0
        self.assertEqual(machine.consume(data)[0]["visibility"], (0, 14, 99))

    def test_native_eight_region_layout(self):
        job = EyeJob([REGION] * 8, (640, 480))
        machine = EyeMachine(job)
        data = machine.dispatch(job.schedule[-1:])
        self.assertEqual(len(data), 0xCA0)
        self.assertEqual(machine.jnp["planes"], 24)
        self.assertEqual(machine.jnp["counts"], [0] * 24)
        self.assertEqual(len(machine.consume(data)), 8)
