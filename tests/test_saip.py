"""Synthetic CP trace records, without any camera binaries."""
from pathlib import Path
from struct import pack
import tempfile
import unittest

from vm import observe, saip


def job():
    # Reused low byte 7 must still match the complete 31-bit descriptor job.
    return {
        "zpd_destination": [0, 0, 0x1000, 0, 0x1084, 0x2000],
        "zpd_descriptor": [0, 0, 0x1000, 0] + [0]*30 + [0x80000107, 0, 0x3000, 0x2000,
                                                        0, 0, 0x3900, 2],
        "zpd_control": [0, 0, 0, 0, 0xf8100084, 0x4019],
        "zpd_request_ready": [0, 0, 0, 0, 0x4004, 3],
        "saip_build": [0, 0x4000, 0, 0, 0, 3, 0x107] + [0]*19 + [0x2000],
        "saip_input": [0, 0, 0, 0, 0x5000, 0, 0x3900, 128, 4, 56],
        "saip_submit": [0, 7, 0, 0, 0x4000],
        "saip_accepted": [0, 0, 0, 0, 0x4004, 4],
        "saip_callback": [0, 7, 0, 0],
        "saip_delivery": [0, 0x4000, 1, 0, 7, 0],
        "saip_matched": [7, 7, 0, 0, 0x4000],
        "saip_result": [0, 0, 0, 0],
        "saip_converted": [0, 0, 0, 0, 0x4004, 5],
    }


def trace(rows, final=True, number=1):
    probes = list(job()) + ["saip_init", "xed_output", "opd_submit"]
    lines = [f"# probe {event}" for event in probes]
    for i, (event, fields) in enumerate(rows.items()):
        values = " ".join(map(hex, fields))
        lines.append(f"{i} 0 {event} {number} 0x0 {values}")
    if final:
        lines.extend(f"# total {event} {number if event in rows else 0}" for event in probes)
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as work:
        path = Path(work) / "cp.log"
        path.write_text("\n".join(lines))
        return {"cp": observe.events(path)}


class SaipTests(unittest.TestCase):
    def test_preview_allocation_gates(self):
        words = {0x184c6c8: (2, 1), 0x1627b64: (0x1000, 0x2000),
                 0x1953a50: (0xad8235,), 0x1852c50: (0xa8b28b,),
                 0x1627c04: (19,), 0x1627c6c: (0x1201,), 0x19596e8: (0xbf317d,),
                 0x1953384: (0x1627db8,)}
        sample = saip.snapshot(lambda addr, count: pack(f"<{count}I", *words[addr]))
        self.assertEqual(sample, {"lc_modes": [2, 1], "resource": "0x1000",
                                  "frame_callback": "0xad8235", "allocation_callback": "0xa8b28b",
                                  "controller_input": "0x2000", "job_counter": 19, "busy": 1,
                                  "irq6_callback": "0xbf317d", "saip_driver": "0x1627db8"})

    def test_staging_and_direct(self):
        for addr, direct in ((0x1084, 0), (0xf8105384, 1)):
            rows = job()
            rows["zpd_destination"][-2] = addr
            rows["zpd_descriptor"][2] = addr - 0x84
            report = trace(rows)
            observe.require_saip(report)
            evidence = report["cp"]["saip"]
            self.assertEqual(evidence["direct_samples"], direct)
            self.assertEqual(evidence["matched_job"]["object"], "0x4000")
            self.assertEqual(evidence["matched_job"]["input"]["pitch"], 128)

    def test_missing_old_or_partial(self):
        for report in ({"cp": {}}, trace(job(), False), trace(job(), number=128)):
            with self.assertRaises(ValueError):
                observe.require_saip(report)

    def test_other_paths_and_control_do_not_count(self):
        rows = {"saip_init": [0]*4, "opd_submit": [0]*4, "xed_output": [0]*4,
                "zpd_control": job()["zpd_control"]}
        with self.assertRaisesRegex(ValueError, "nonzero"):
            observe.require_saip(trace(rows))

    def test_incomplete_or_inconsistent_job(self):
        for event in job():
            rows = job()
            del rows[event]
            with self.subTest(missing=event), self.assertRaises(ValueError):
                observe.require_saip(trace(rows))
        for event, index, value in (
                ("zpd_destination", -1, 0), ("zpd_descriptor", 34, 7),
                ("zpd_control", -1, 1), ("saip_build", -1, 0x2100),
                ("saip_input", 6, 0), ("saip_submit", 1, 8), ("saip_accepted", -1, 7),
                ("saip_callback", 2, 1), ("saip_delivery", 1, 0x4400),
                ("saip_delivery", -1, 2), ("saip_converted", -1, 6)):
            rows = job()
            rows[event][index] = value
            with self.subTest(mismatch=event), self.assertRaises(ValueError):
                observe.require_saip(trace(rows))
