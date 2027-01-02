"""Firmware-free CP device checks using only QEMU's stdio qtest protocol."""
from hashlib import sha256
from pathlib import Path
import selectors
import subprocess
import tempfile
import unittest

from vm.frame_source import pattern_frames
from vm.observe import feed_ticks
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


if __name__ == "__main__":
    unittest.main()
