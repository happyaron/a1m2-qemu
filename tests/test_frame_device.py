"""Firmware-free CP device checks using only QEMU's stdio qtest protocol."""
from hashlib import sha256
from pathlib import Path
import selectors
from struct import pack
import subprocess
import tempfile
import unittest

from vm.frame_source import pattern_frames
from vm.observe import feed_ticks, opd_completions
from vm.run import QEMU

PIPE = 0xF5410000
FRC0 = 0xF4830000
IIF = 0xF3480000
SGC = 0xF3481000
PERIOD_NS = 1_000_000
PHASE_NS = 100_000


class QTest:
    """One firmware-free CP process; synchronous MMIO and virtual clock helpers."""

    def __init__(self, directory, machine_options):
        directory = Path(directory)
        image = directory / "dummy-cp.bin"
        image.write_bytes(bytes(4))
        self.log_path = directory / "qemu.log"
        self.log = self.log_path.open("wb")
        machine = f"sony-a7m4-cp,cp-image={image},{machine_options}"
        self.process = subprocess.Popen(
            [QEMU, "-machine", machine, "-accel", "qtest", "-qtest", "stdio",
             "-display", "none", "-monitor", "none", "-serial", "none", "-nic", "none"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.selector.close()
        self.process.stdin.close()
        self.process.stdout.close()
        self.log.close()

    def command(self, command):
        self.process.stdin.write(command.encode("ascii") + b"\n")
        self.process.stdin.flush()
        if not self.selector.select(5):
            raise AssertionError(f"qtest timed out: {command}\n{self.logs()}")
        reply = self.process.stdout.readline().decode("ascii").strip()
        if reply != "OK" and not reply.startswith("OK "):
            raise AssertionError(f"qtest rejected {command}: {reply}\n{self.logs()}")
        return reply[2:].strip()

    def readl(self, address):
        return int(self.command(f"readl {address:#x}"), 0)

    def writel(self, address, value):
        self.command(f"writel {address:#x} {value:#x}")

    def read(self, address, size):
        return bytes.fromhex(self.command(f"read {address:#x} {size:#x}").removeprefix("0x"))

    def write(self, address, data):
        self.command(f"write {address:#x} {len(data):#x} 0x{data.hex()}")

    def step(self, nanoseconds):
        return int(self.command(f"clock_step {nanoseconds}"), 0)

    def logs(self):
        return self.log_path.read_text(errors="replace")

    def feed(self):
        return feed_ticks(self.logs())


def configure_frame_clock(qtest):
    """Program a 1 ms CamV clock with an IIF/output phase 100 us later."""
    for address, value in (
        (PIPE + 0x134, 0), (PIPE + 0x15c, 2700),
        (PIPE + 0x1404, 1), (PIPE + 0x8d8, 1 << 31),
        (FRC0 + 0x44, 25), (FRC0 + 0x60 + 25 * 4, 1), (FRC0 + 0x10, 2),
        (IIF, 1), (IIF + 0x10, 1), (IIF + 0x50, 1),
        (SGC, 1), (SGC + 0x10, 1), (SGC + 0x0c, 1 << 16),
        (PIPE + 0x888, (1 << 31) | 26999),
    ):
        qtest.writel(address, value)


@unittest.skipUnless(QEMU.is_file(), "QEMU has not been built")
class FrameDeviceTests(unittest.TestCase):
    def test_shooting_transfers_have_ram_in_both_loader_windows(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            with QTest(directory, "cp-loader=on") as qtest:
                first, second = 0xfe0b3300, 0xfe98a000
                chunk = bytes(range(256)) * 15
                qtest.write(first, chunk)
                qtest.write(second, chunk[::-1])
                self.assertEqual(qtest.read(first, len(chunk)), chunk)
                self.assertEqual(qtest.read(second, len(chunk)), chunk[::-1])

    def test_scu_mode_changes_only_on_go(self):
        status, go, request, mode = 0xf1388f48, 0xf1388f50, 0xf1388f54, 0xf1388f58
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        for option, expected in (("cp-scu-cmd=on", 0), ("cp-dfs-clock=on", 2)):
            with self.subTest(option), tempfile.TemporaryDirectory(dir=scratch) as directory:
                with QTest(directory, option) as qtest:
                    qtest.writel(status, 0x101)
                    qtest.writel(request, 0x102)
                    qtest.writel(go, 0)
                    self.assertEqual(qtest.readl(mode), 0)
                    self.assertEqual(qtest.readl(status), 0)
                    qtest.writel(go, 1)
                    self.assertEqual(qtest.readl(status), 1)
                    self.assertEqual(qtest.readl(mode), expected)
                    qtest.writel(status, 0x101)
                    qtest.writel(request, 0)
                    self.assertEqual(qtest.readl(status), 0)
                    self.assertEqual(qtest.readl(mode), expected)
                    qtest.writel(go, 1)
                    self.assertEqual(qtest.readl(mode), 0)
                    self.assertEqual(qtest.readl(status), 1)

    def test_camcore_boot_initialization_completes_before_frame_clock(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            with QTest(directory, "cp-camcore=on") as q:
                for base in (0xf3830000, 0xf3930000):
                    q.writel(base + 0x808, 1)
                    q.writel(base + 0x810, 1)
                    self.assertEqual(q.readl(base + 0x810) & 0x10001, 0)
                    q.writel(base + 0x808, 0)
                    q.writel(base + 0x810, 1)
                    self.assertEqual(q.readl(base + 0x810), 1)
                    q.writel(base + 0x6c, 0xff)
                    self.assertEqual(q.readl(base + 0x6c), 0)

    def test_camcore_latched_frame_consumes_only_running_ports_and_armed_events(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            source = Path(directory) / "frame.rgb"
            source.write_bytes(bytes(640 * 480 * 3))
            opts = (f"cp-frame-events=7,cp-frame-source={source},cp-camcore=on,"
                    "cp-aif-window=on,cp-aif-window2=on,cp-aif-family=9")
            with QTest(directory, opts) as q:
                configure_frame_clock(q)
                start, end = 1 << 26, 1 << 27
                cam0, cam1, level2 = 0xf3410000, 0xf3510000, 0xf3830000
                for base, mask in ((cam0, start | end), (cam1, 0), (level2, start)):
                    q.writel(base + 0x20, 1)
                    q.writel(base + 0x24, 1)
                    q.writel(base + 0x70, mask)
                q.step(PERIOD_NS + PHASE_NS)
                self.assertEqual(q.readl(cam0 + 0x68), 0)
                q.writel(IIF + 0x48, 1)
                for base in (cam0, cam1, level2):
                    q.writel(base + 0x410, 1)
                for port in (0xf3411480, 0xf3511480, 0xf3832200):
                    q.writel(port, 0x1803)
                q.writel(SGC + 0xc10, 1)
                q.writel(SGC + 0x810, 1)
                q.step(PERIOD_NS - 1)
                self.assertEqual(q.readl(cam0 + 0x410), 1)
                self.assertEqual(q.readl(cam0 + 0x68), 0)
                q.step(1)
                for port in (0xf3411480, 0xf3511480, 0xf3832200):
                    self.assertEqual(q.readl(port), 0x1802)
                self.assertEqual(q.readl(cam0 + 0x410), 0)
                self.assertEqual(q.readl(SGC + 0xc10), 0)
                self.assertEqual(q.readl(SGC + 0x810), 0)
                self.assertEqual(q.readl(cam0 + 0x68), start)
                self.assertEqual(q.readl(level2 + 0x68), start)
                q.writel(cam0 + 0x68, end)
                self.assertEqual(q.readl(cam0 + 0x68), start)
                q.writel(cam0 + 0x68, start)
                self.assertEqual(q.readl(cam0 + 0x68), 0)
                self.assertEqual(q.readl(level2 + 0x68), start)
                q.step(100_000)
                self.assertEqual(q.readl(cam0 + 0x68), end)
                self.assertEqual(q.readl(cam1 + 0x68), 0)
                self.assertEqual(q.readl(level2 + 0x68), start)
                q.writel(cam0 + 0x68, end)
                q.writel(IIF + 0x48, 1)
                q.step(PERIOD_NS)
                self.assertEqual(q.readl(cam0 + 0x68), 0)

    def test_camcore_releases_layer2_and_auxiliary_channels_on_each_frame(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            source = Path(directory) / "frame.rgb"
            source.write_bytes(bytes(640 * 480 * 3))
            opts = (f"cp-frame-events=7,cp-frame-source={source},cp-camcore=on,"
                    "cp-aif-family=9,cp-camtdl-ports=3,cp-prc-ports=on")
            ports = (0xf3832300, 0xf3832380, 0xf3932300, 0xf3932380,
                     0xf3858200, 0xf3858280, 0xf3858300, 0xf3858380,
                     0xf3580200, 0xf3580280, 0xf3582200, 0xf3582300, 0xf3582400, 0xf35a1200)
            with QTest(directory, opts) as q:
                configure_frame_clock(q)
                q.writel(0xf3582280, 0x101)
                for elapsed in (PERIOD_NS + PHASE_NS, PERIOD_NS):
                    for port in ports:
                        q.writel(port, 0x20803)
                    q.step(elapsed - 1)
                    for port in ports:
                        self.assertEqual(q.readl(port), 0x20803, hex(port))
                    q.step(1)
                    for port in ports:
                        self.assertEqual(q.readl(port), 0x20802, hex(port))
                    self.assertEqual(q.readl(0xf3582280), 0x101)
                    q.writel(IIF + 0x48, 1)

    def test_sensor_continues_without_raising_an_unarmed_receiver_irq(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            source = Path(directory) / "frames.rgb"
            source.write_bytes(b"".join(pattern_frames()))
            with QTest(directory, f"cp-frame-source={source},cp-frame-events=3") as qtest:
                configure_frame_clock(qtest)
                qtest.step(PERIOD_NS + PHASE_NS)
                qtest.writel(IIF + 0x48, 1)
                qtest.writel(IIF, 0x50)
                qtest.writel(IIF + 0x10, 0x10)
                for _ in range(2):
                    qtest.step(PERIOD_NS)
                    self.assertEqual(qtest.readl(IIF + 0x48), 0)
                self.assertEqual([tick["index"] for tick in qtest.feed()], [0, 1, 0])
                qtest.writel(SGC, 0)
                qtest.step(2 * PERIOD_NS)
                self.assertEqual(len(qtest.feed()), 3)

    def test_frame_latch_backpressure_w1c_and_loop(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            directory = Path(directory)
            frames = list(pattern_frames())
            hashes = [sha256(frame).hexdigest() for frame in frames]
            source = directory / "frames.rgb"
            source.write_bytes(b"".join(frames))
            with QTest(directory, f"cp-frame-source={source},cp-frame-events=3") as qtest:
                configure_frame_clock(qtest)
                self.assertEqual(qtest.readl(IIF + 0x48), 0)
                qtest.step(PERIOD_NS)
                self.assertEqual(qtest.readl(PIPE + 0x1414), 1)
                self.assertEqual(qtest.readl(IIF + 0x48), 0)
                self.assertEqual(qtest.feed(), [])
                qtest.step(PHASE_NS)
                self.assertEqual(qtest.readl(IIF + 0x48), 1)
                self.assertEqual(qtest.readl(FRC0 + 0x04) & 2, 2)
                self.assertEqual(len(qtest.feed()), 1)

                # A pending IIF owns its frame even as camera/output clocks advance.
                qtest.step(3 * PERIOD_NS)
                self.assertEqual(qtest.readl(PIPE + 0x1414), 4)
                self.assertEqual(len(qtest.feed()), 1)
                self.assertEqual(qtest.readl(IIF + 0x48), 1)
                for value in (0, 2):
                    qtest.writel(IIF + 0x48, value)
                    self.assertEqual(qtest.readl(IIF + 0x48), 1)
                qtest.writel(IIF + 0x48, 1)
                self.assertEqual(qtest.readl(IIF + 0x48), 0)
                qtest.writel(FRC0 + 0x08, 2)
                self.assertEqual(qtest.readl(FRC0 + 0x04) & 2, 0)

                # Acknowledge each following frame and reach the two-record wrap.
                for sequence in range(2, 18):
                    qtest.step(PERIOD_NS)
                    self.assertEqual(qtest.readl(IIF + 0x48), 1)
                    self.assertEqual(qtest.readl(FRC0 + 0x04) & 2, 2)
                    ticks = qtest.feed()
                    self.assertEqual(len(ticks), min(sequence, 8) + int(sequence >= 16))
                    if sequence <= 8 or sequence == 16:
                        self.assertEqual(ticks[-1]["sequence"], sequence)
                        self.assertEqual(ticks[-1]["index"], (sequence - 1) % 2)
                        self.assertEqual(ticks[-1]["sha256"], hashes[(sequence - 1) % 2])
                    qtest.writel(IIF + 0x48, 1)
                    self.assertEqual(qtest.readl(IIF + 0x48), 0)
                    qtest.writel(FRC0 + 0x08, 2)
                ticks = qtest.feed()
                self.assertEqual([t["sequence"] for t in ticks], [*range(1, 9), 16])
                self.assertEqual(ticks[0]["sha256"], hashes[0])
                self.assertTrue(all(a["time_ns"] < b["time_ns"]
                                    for a, b in zip(ticks, ticks[1:])))
                self.assertEqual(ticks[1]["time_ns"] - ticks[0]["time_ns"], 4 * PERIOD_NS)

    def test_opd_paired_jobs_write_only_valid_brightness_results(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            directory = Path(directory)
            source = directory / "black-white.rgb"
            source.write_bytes(bytes(640 * 480 * 3) + bytes([255]) * (640 * 480 * 3))
            options = f"cp-frame-events=3,cp-frame-source={source},cp-idt-sa=on"
            with QTest(directory, options) as qtest:
                sa, params, result = 0xf3590000, 0x02005f00, 0x02006000
                result_size = 99 * 12
                sentinel = bytes([0xa5]) * (result_size + 4)
                for address, value in ((sa, 1), (sa + 0x208, 1), (sa + 0x308, 1),
                                       (sa + 0x1098, params // 4), (sa + 0x109c, result // 4)):
                    qtest.writel(address, value)
                for offset, edges in ((0x14, bytes(range(12))), (0x20, bytes(range(10)) + bytes(2))):
                    for index in range(0, len(edges), 4):
                        qtest.writel(params + offset + index,
                                     int.from_bytes(edges[index:index + 4], "little"))
                original_params = qtest.read(params, 0x2c)
                qtest.writel(result - 4, 0x76543210)

                def submit():
                    qtest.writel(sa + 0xc, 2)
                    qtest.writel(sa + 0xc, 4)

                def untouched(factor=0):
                    self.assertEqual(qtest.read(result, len(sentinel)), sentinel)
                    self.assertEqual(qtest.readl(sa + 0x204), factor)
                    self.assertEqual(qtest.readl(sa + 0x304), factor)

                qtest.write(result, sentinel)
                submit()  # No frame has been latched yet.
                qtest.step(100_000)
                untouched()
                configure_frame_clock(qtest)
                qtest.step(PERIOD_NS + PHASE_NS)
                self.assertEqual(qtest.feed()[-1]["index"], 0)
                # One core, even if retriggered, cannot retire a paired job.
                qtest.writel(sa + 0xc, 2)
                qtest.step(100_000)
                untouched()

                # Returning the destination to the guest before completion
                # cancels the write, even with both commands issued.
                submit()
                qtest.writel(sa + 0x109c, 0)
                qtest.step(100_000)
                untouched()
                qtest.writel(sa + 0x109c, result // 4)

                for luma16 in (0, 65535):
                    qtest.write(result, sentinel)
                    submit()
                    qtest.step(99_999)
                    untouched(factor=int(luma16 != 0))
                    qtest.step(1)
                    self.assertEqual(qtest.readl(sa + 0x10b8) & 0xffff, 0x1000)
                    expected = bytearray()
                    for y in range(9):
                        for x in range(11):
                            count = ((x + 1) * 640 // 11 - x * 640 // 11) * (
                                (y + 1) * 480 // 9 - y * 480 // 9)
                            expected.extend(pack("<III", count, 2 * count * luma16, 2 * luma16))
                    self.assertEqual(qtest.read(result, result_size), bytes(expected))
                    write = opd_completions(qtest.logs())[-1]
                    self.assertGreater(write.pop("host_us"), 0)
                    self.assertEqual(write, {
                        "completed": 1 if not luma16 else 2,
                        "sequence": qtest.feed()[-1]["sequence"],
                        "masks": [1, 1] if not luma16 else [0, 0],
                        "output": hex(result), "sha256": sha256(expected).hexdigest()})
                    self.assertEqual(qtest.readl(result + result_size), 0xa5a5a5a5)
                    self.assertEqual(qtest.readl(result - 4), 0x76543210)
                    self.assertEqual(qtest.read(params, 0x2c), original_params)
                    for factor in (sa + 0x204, sa + 0x304):
                        self.assertEqual(qtest.readl(factor), 1)
                        qtest.writel(factor, 2)
                        self.assertEqual(qtest.readl(factor), 1)
                        if luma16:
                            qtest.writel(factor, 1)
                            self.assertEqual(qtest.readl(factor), 0)
                    if luma16 == 0:
                        qtest.writel(IIF + 0x48, 1)
                        qtest.step(PERIOD_NS)
                        self.assertEqual(qtest.feed()[-1]["index"], 1)
                        # Either enabled bank holds off the next job. In
                        # polling mode both factors can remain latched.
                        for first, second in ((1, 0), (0, 1)):
                            qtest.writel(sa + 0x208, first)
                            qtest.writel(sa + 0x308, second)
                            submit()
                            qtest.step(100_000)
                            self.assertEqual(qtest.read(result, result_size), bytes(expected))
                            self.assertEqual(len(opd_completions(qtest.logs())), 1)
                        qtest.writel(sa + 0x308, 0)

                # Bad geometry, a displaced destination, and an MMIO destination fail closed.
                for invalid in ("geometry", "destination", "mmio"):
                    with self.subTest(invalid=invalid):
                        qtest.write(result, sentinel)
                        qtest.write(params, original_params)
                        qtest.writel(sa + 0x109c, result // 4)
                        if invalid == "geometry":
                            qtest.writel(params + 0x14, 0)
                        else:
                            destination = result + 4 if invalid == "destination" else sa + 0x200
                            qtest.writel(sa + 0x109c, destination // 4)
                        submit()
                        qtest.step(100_000)
                        untouched()
                self.assertEqual(len(opd_completions(qtest.logs())), 2)


if __name__ == "__main__":
    unittest.main()
