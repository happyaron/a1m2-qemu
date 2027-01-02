"""CP observations from synthetic probe records, independent of QEMU."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from vm import observe


class CameraProbeTests(unittest.TestCase):
    def test_running_feed_requires_progress_after_sampling_starts(self):
        with patch.object(observe.time, "sleep"):
            ticks = iter([100, 101, 102])
            self.assertEqual(observe.feed_window(100, ticks.__next__, True),
                             {"first": 100, "last": 102, "advanced": 2})
        with patch.object(observe.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaisesRegex(ValueError, "Fewer than two"):
                observe.feed_window(100, lambda: 100, True)
        self.assertEqual(observe.feed_window(100, lambda: 100, False)["advanced"], 0)

    def test_capture_descriptor_and_gate_snapshot(self):
        memory = {0x16126e0: bytes(48) + bytes.fromhex("41302010") + bytes(8) + bytes([2, 0, 0, 0]),
                  0x1612b70: bytes([0, 0, 1, 0, 0, 1, 0, 0]),
                  0x1612c00: bytes([3]) + bytes(12) + bytes([1, 0, 0]),
                  0x1a073a4: bytes(4)}

        def read(address, count):
            self.assertEqual(len(memory[address]), count * 4)
            return memory[address]

        self.assertEqual(observe.capture_sample(read), {
            "callback": "0x10203041", "busy": 2, "candidate": 1, "marks": [0, 1],
            "countdown": 3, "enabled": 1, "inhibit": 0})
        self.assertEqual(observe.decode("capture_descriptor", [0] * 4, []), {"address": "0x0"})
        self.assertEqual(observe.decode("capture_descriptor", [0x200, 0, 0, 0], [0]*12 + [0x91]),
                         {"address": "0x200", "callback": "0x91"})
        self.assertEqual(observe.decode("capture_handler", [2, 0, 0, 0x91], []),
                         {"mode": 2, "callback": "0x91"})

    def test_distinguish_init_stores_from_native_publishing(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "# probe opd_publish\n"
                "1 0 opd_a_status_write 1 0x40 0x8 0x40 0x70 4\n"
                "2 0 idt_sync_write 1 0x44 1 0x44 0x76 1\n"
                "3 0 idt_sync_state 1 0x48 0 1 0 0\n"
                "4 0 ec_sequence_write 1 0x50 0 0x50 0x72 4\n"
            )
            result = observe.events(log)
        self.assertEqual(result["hits"]["opd_publish"], 0)
        self.assertEqual(result["samples"]["idt_sync_state"], [1])
        self.assertEqual(result["sensor_writers"]["opd_a_status_write"]["0x40"]["values"], [8])
        self.assertEqual(result["sensor_writers"]["idt_sync_write"]["0x44"]["widths"], [1])
        self.assertEqual(list(result["ec_writers"]), ["ec_sequence_write"])

    def test_dfs_immediate_and_polled_mode_comparisons(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "1 0 dfs_upm_event 1 0xca37d6 2 0 0xca357b 0\n"
                "2 0 dfs_scu_request 1 0xca2cdc 2 0 0 0\n"
                "3 0 dfs_scu_compare 1 0xca3ef4 0 0 0 0 2\n"
                "4 0 dfs_scu_poll 1 0xca3ffa 2 0 0 0 2\n")
            samples = observe.events(log)["samples"]
        self.assertEqual(samples["dfs_upm_event"], [{"event": 2, "handler": "0xca357b"}])
        self.assertEqual(samples["dfs_scu_request"], [2])
        self.assertEqual(samples["dfs_scu_compare"], [{"current": 0, "target": 2}])
        self.assertEqual(samples["dfs_scu_poll"], [{"current": 2, "target": 2}])

    def test_dfs_command_state_and_branch_are_separate(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "# probe dfs_continue\n"
                "1 0 dfs_command 1 0x4fc8d6 0 2 0 0\n"
                "2 0 dfs_state_write 1 0x4fcf0a 1 0x4fcf0a 0 4\n"
                "3 0 dfs_state 1 0xbb3fc0 0 1 0 0\n"
                "4 0 dfs_check 1 0x5143a8 0 1 0 0\n"
                "5 0 dfs_early_return 1 0x514fb2 0 0 0 0\n")
            result = observe.events(log)
        self.assertEqual(result["samples"], {"dfs_command": [2], "dfs_state": [1],
                                             "dfs_check": [0]})
        self.assertEqual(result["sensor_writers"]["dfs_state_write"]["0x4fcf0a"]["values"], [1])
        self.assertEqual(result["hits"]["dfs_early_return"], 1)
        self.assertEqual(result["hits"]["dfs_continue"], 0)

    def test_dfs_requires_an_ordered_native_release(self):
        path = [
            ("dfs_scu_request", 0x101), ("dfs_scu_start", None),
            ("dfs_scu_compare", {"current": 0, "target": 1}),
            ("dfs_state_write", 1, "0x4fcf0a"),
            ("dfs_scu_poll", {"current": 1, "target": 1}),
            ("dfs_notify", 4), ("dfs_command", 4), ("dfs_set_fixed", None),
            ("dfs_state_write", 2, "0x4fc984"), ("dfs_continue", None),
        ]

        def check(rows):
            observe.require_dfs({"cp": {"dfs": rows}})

        check(path)
        check(path[:2] + [("dfs_scu_compare", {"current": 1, "target": 1})] + path[5:])
        for index in (0, 1, 4, 5, 6, 7, 8, 9):
            with self.subTest(index), self.assertRaises(ValueError):
                check(path[:index] + path[index+1:])
        with self.assertRaisesRegex(ValueError, "readback"):
            check([("dfs_scu_request", 2)] + path[1:])
        with self.assertRaisesRegex(ValueError, "store"):
            check(path[:8] + [("dfs_state_write", 2, "0x4fcf0a")] + path[9:])
        with self.assertRaises(ValueError):
            check(path[:-1] + [("dfs_state_write", 0, "0x4fc8f4"), path[-1]])

    def test_device_grid_and_native_submission_are_both_required(self):
        hits = ["dfs_continue", "fdt_update", "idt_update", "idt_params_copy",
                "idt_dispatch", "opd_process", "opd_submit", "opd_start_core1", "opd_start_core2"]
        trace = {"cp": {"first_hits": hits}}
        with self.assertRaisesRegex(ValueError, "grid"):
            observe.require_opd_job(trace)
        trace["opd_completions"] = [{"completed": 1, "sequence": 27}]
        observe.require_opd_job(trace)
        hits.remove("opd_submit")
        with self.assertRaisesRegex(ValueError, "submission"):
            observe.require_opd_job(trace)

    def test_opd_decoder_hashes_the_full_raw_grid(self):
        payload = [0x04030201] * (99 * 3)
        read = observe.decode("opd_grid_decode", [0x2400, 0, 0, 0], payload)
        self.assertEqual(read, {"output": "0x2400",
                                "sha256": sha256(bytes([1, 2, 3, 4]) * 297).hexdigest()})
        self.assertIsNone(observe.decode("opd_grid_decode", [0x2400, 0, 0, 0], payload[:-1]))

    def test_opd_reads_require_matching_address_bytes_and_write_time(self):
        a = {"output": "0xa000", "sha256": "blue"}
        b = {"output": "0xb000", "sha256": "green"}
        c = {"output": "0xa000", "sha256": "red"}
        writes = [row | {"completed": i, "sequence": i + 9, "host_us": i * 10}
                  for i, row in enumerate([a, b, c], 1)]
        reads = [a | {"host_us": 9}, a | {"host_us": 11}, a | {"host_us": 12},
                 b | {"host_us": 24}, c | {"host_us": 34}]
        matches = observe.opd_reads(writes, reads)
        self.assertEqual([m["sequence"] for m in matches], [10, 11, 12])
        for row in (a, b | {"output": "0xa000"}, c | {"output": "0xb000"}):
            self.assertEqual(observe.opd_reads(writes, [row | {"host_us": 36}]), [])
        self.assertEqual(observe.opd_reads(writes[1:], reads), [])

    def test_opd_stream_rejects_repeated_data_or_missing_exposure_progress(self):
        hits = ["dfs_continue", "fdt_update", "idt_update", "idt_params_copy",
                "idt_dispatch", "opd_process", "opd_submit", "opd_start_core1", "opd_start_core2",
                "opd_grid_decode", "opd_copy", "opd_publish", "ec_seq_changed"]
        trace = {"cp": {"first_hits": hits, "hits": dict.fromkeys(hits, 2)},
                 "opd_completions": [{"completed": 1, "sequence": 27}],
                 "opd_reads": [{"sequence": 27, "sha256": "blue"},
                               {"sequence": 28, "sha256": "green"}]}
        observe.require_opd_stream(trace)
        for key in ("sha256", "sequence"):
            with self.subTest(key), self.assertRaisesRegex(ValueError, "distinct"):
                first, last = trace["opd_reads"]
                observe.require_opd_stream(trace | {"opd_reads": [first, last | {key: first[key]}]})
        trace["cp"]["hits"]["ec_seq_changed"] = 1
        with self.assertRaisesRegex(ValueError, "publication"):
            observe.require_opd_stream(trace)

    def test_pig_registration_and_acknowledgment_use_different_registers(self):
        arm = observe.decode("cam_pig_start_enable", [4, 0xf3410000, 0xc000000, 0], [])
        self.assertEqual(arm, {"base": "0xf3410000", "value": "0xc000000"})
        ack = observe.decode("cam_pig_ack", [0xf3410000, 0, 0, 0x4000000], [])
        self.assertEqual(ack, {"base": "0xf3410000", "status": "0x4000000"})
        self.assertEqual(observe.decode("cam_pig_start_register", [0x24100000, 1, 2, 3],
                                        [1, 0, 0x264121, 0, 4]),
                         {"tag": "0x24100000", "descriptor": ["0x1", "0x0", "0x264121", "0x0", "0x4"]})
        self.assertEqual(observe.decode("cam_l2_error", [0, 0x2a06, 0, 0], []), "0x2a06")

    def test_camcore_requires_repeated_native_delivery_and_clean_stop(self):
        order = ["cam_pig_start_enable", "cam_l0_arm", "cam_pig_ack", "cam_pig_irq",
                 "cam_pig_dispatch", "cam_l0_callback", "cam_l0_signal", "cam_l0_poll"]
        samples = {"cam_l0_arm": [{"group": 62, "mask": "0xfffffffe"}] * 2,
                   "cam_l0_signal": [{"group": 62, "mask": "0x1"}] * 2,
                   "cam_l0_poll": [0, 0]}
        errors = {"cam_l0_lost": 0, "cam_l2_error": 0, "cam_refresh_limit": 0}
        cp = {"first_hits": order, "final_counts": True, "samples": samples, "hits": errors}
        trace = {"cp": cp, "cp_exception": None, "cp_link_errors": []}
        observe.require_camcore(trace)
        for change in ({"final_counts": False}, {"first_hits": order[:-2] + order[-2:][::-1]},
                       {"samples": samples | {"cam_l0_poll": [0, 0xffffffce]}},
                       {"samples": samples | {"cam_l0_signal": samples["cam_l0_signal"][:1]}},
                       {"hits": {}}, *({"hits": errors | {name: 1}} for name in errors)):
            with self.subTest(change), self.assertRaises(ValueError):
                observe.require_camcore(trace | {"cp": cp | change})
        for bad in ({"cp": cp}, trace | {"cp_exception": {"task": "CAM_VD_SEQUENCE"}},
                    trace | {"cp_link_errors": ["read failed"]}):
            with self.assertRaises(ValueError):
                observe.require_camcore(bad)

    @patch.object(observe, "require_camcore")
    def test_prc_requires_rotating_matching_planes_and_enqueue(self, camcore):
        order = ["prc_start", "prc_submit", "prc_trigger", "prc_irq", "prc_irq_status",
                 "prc_callback", "prc_value", "face_sequence", "frame_sync",
                 "frame_input", "frame_enqueue", "frame_enqueue_return"]
        samples = {"prc_irq_status": [2, 2], "prc_callback": [2, 2], "prc_value": [2, 2],
                   "frame_enqueue_return": [1, 1], "frame_input": []}
        trace = {"cp": {"first_hits": order, "hits": dict.fromkeys(order, 2), "samples": samples},
                 "prc_completions": []}
        for index, base in enumerate((0x2000000, 0x2100000), 1):
            payload = []
            for level, (offset, pitch) in enumerate(zip((0, 0x96000, 0xbb800, 0xc6c00, 0xca800),
                                                       (640, 320, 192, 128, 64))):
                height = (360 >> level) << 16
                payload.extend((base + offset, 8, height | pitch, height | (640 >> level)))
            payload.extend((0, index, index << 8, 0, 4, 0))
            samples["frame_input"].append(observe.decode("frame_input", [0] * 4, payload))
            trace["prc_completions"].append({"completed": index, "sequence": 72 + index, "base": hex(base)})
        observe.require_prc(trace)
        camcore.assert_called_once_with(trace)
        for name in ("prc_callback", "frame_enqueue_return"):
            with patch.dict(samples, {name: [0, 0]}), self.assertRaises(ValueError):
                observe.require_prc(trace)
        second = trace["prc_completions"][1]
        for change in ({"sequence": 73}, {"base": "0x2000000"}, {"base": "0x2100100"}):
            with patch.dict(second, change), self.assertRaises(ValueError):
                observe.require_prc(trace)
        samples["frame_input"][1]["pitch"][3] = 80
        with self.assertRaisesRegex(ValueError, "disagree"):
            observe.require_prc(trace)

    def test_capture_refresh_keeps_arm_poll_and_signal_distinct(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
            log = Path(work) / "cp.log"
            log.write_text(
                "1 2 cam_l0_arm 1 0x53270e 3e fffffffe 0 0\n"
                "2 3 cam_l0_poll 1 0x509e84 ffffffce 0 0 0\n"
                "3 3 cam_refresh_count 1 0x509c5e b 0 0 0\n"
                "4 0 cam_l0_signal 1 0xbc4958 3e 1 0 0\n")
            samples = observe.events(log)["samples"]
        self.assertEqual(samples["cam_l0_arm"], [{"group": 62, "mask": "0xfffffffe"}])
        self.assertEqual(samples["cam_l0_signal"], [{"group": 62, "mask": "0x1"}])
        self.assertEqual(samples["cam_l0_poll"], [0xffffffce])
        self.assertEqual(samples["cam_refresh_count"], [11])

    def test_receiver_and_source_addresses_remain_distinct(self):
        self.assertEqual(observe.decode("opd_output", [9, 0, 0x100, 0], []),
                         {"channel": 0, "address": "0x100"})
        self.assertEqual(observe.decode("opd_decode", [0, 0, 0x200, 0], [8]),
                         {"address": "0x200", "status": "0x8"})
        self.assertIsNone(observe.decode("opd_decode", [0] * 4, []))
