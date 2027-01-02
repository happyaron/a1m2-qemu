"""Segmentation replay correlation with synthetic identities and device logs."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from vm import observe


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.frame = "73" * 32
        self.result = "08" * 32
        self.execution = dict(inference=True, frame_sha256=self.frame, result_sha256=self.result,
                              graph=5, graph_sha256=observe.SLOTS[5]["sha256"], list_sha256="fe" * 32,
                              ack=[0, 0x104dfe00, 0x550, 1], gpio_levels=[0])
        fields = [7, 13, 0x68ae15, 1, 0, 0, 0, 0x42b722c0, 0x10518840, 0x900]
        job = observe.decode("adam_command_queue", [], fields)
        fields[1] = 0x24
        done = observe.decode("adam_job_done", [0, 0x68ae15], [*fields, int(self.result, 16)])
        self.trace = {
            "adam_frame": {"sha256": self.frame, "frame_id": 42}, "adam_list_sha256": "fe" * 32,
            "cp": {"hits": {"adam_gpio_irq": 4},
                   "first_hits": ["sema_handler", "sema_pointer", "sema_geometry", "sema_valid"],
                   "samples": {"adam_command_queue": [job], "adam_job_done": [done],
                               "sema_handler": [[0, 0, 0, 0, 42]], "sema_pointer": [[0, 0x42b722c0]],
                               "sema_geometry": [[0, 64, 36]], "sema_valid": [[3, 0xe0219, 1]]}},
            "sema": [f"matched frame={self.frame} result={self.result}", "ack=1",
                     f"read bytes=2304 sha256={self.result}"],
        }

    @patch.object(observe, "require_adam_command")
    def test_exact_read_required(self, command):
        observe.require_sema(self.trace, self.execution)
        command.assert_called_once_with(self.trace)
        for index in range(3):
            trace = deepcopy(self.trace)
            del trace["sema"][index]
            with self.subTest(missing=index), self.assertRaises(ValueError):
                observe.require_sema(trace, self.execution)
        for prop in self.trace["cp"]["first_hits"]:
            trace = deepcopy(self.trace)
            trace["cp"]["samples"][prop][0][-1] = 0
            with self.subTest(publication=prop), self.assertRaises(ValueError):
                observe.require_sema(trace, self.execution)
        for prop in ("destination", "result_sha256", "status", "id", "target"):
            trace = deepcopy(self.trace)
            trace["cp"]["samples"]["adam_job_done"][0][prop] = None
            with self.subTest(callback=prop), self.assertRaises(ValueError):
                observe.require_sema(trace, self.execution)
        for prop in ("frame_sha256", "result_sha256", "graph_sha256", "list_sha256", "ack", "gpio_levels"):
            with self.subTest(field=prop), self.assertRaises(ValueError):
                observe.require_sema(self.trace, {**self.execution, prop: None})
        with self.assertRaises(ValueError):
            observe.require_sema(self.trace, {"inference": False})

    def test_scene_requires_the_second_callback_and_score_buffer(self):
        fields = [8, 0, 0x68ae15, 1, 0, 0x10496000, 0x4d0, 0x139a780, 0x104dfcd0, 64]
        job = observe.decode("adam_command_queue", [], fields)
        command = job["request"]
        fields[1] = 0x23
        digest = "02" * 32
        done = observe.decode("adam_job_done", [0, 0x68ae15], [*fields, int(digest, 16)])
        self.trace.update(commands=[None] * 3 + [command],
                          adam_writes=[{}] * 8 + [dict(address="0x10496000", bytes=1232, sha256="aa" * 32)],
                          scene=[f"matched frame={self.frame} result={digest}", "ack=1",
                                 f"read bytes=64 sha256={digest}"])
        self.trace["cp"]["hits"]["adam_gpio_irq"] = 5
        samples = self.trace["cp"]["samples"]
        samples["adam_spi_cmd"] = [observe.adam_list.COMMAND, command]
        samples["adam_spi_result"] = [0, 0]
        samples["adam_command_queue"].append(job)
        samples["adam_job_done"].append(done)
        execution = dict(inference=True, graph=4, graph_sha256=observe.SLOTS[4]["sha256"],
                         frame_sha256=self.frame, gpio_levels=[1], result_sha256=digest,
                         list_sha256="aa" * 32, ack=[*command[:3], 1])
        observe.require_scene(self.trace, execution)
        done["result_sha256"] = self.result
        with self.assertRaisesRegex(ValueError, "CP memory"):
            observe.require_scene(self.trace, execution)
