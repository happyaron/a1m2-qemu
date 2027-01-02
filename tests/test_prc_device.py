"""Synthetic CP image-pyramid jobs through QEMU's stdio qtest interface."""
from pathlib import Path
import tempfile
import unittest

from test_frame_device import IIF, PERIOD_NS, PHASE_NS, QTest, configure_frame_clock
from vm.run import QEMU

PRC = 0xf35a0000
STRIDES = (1280, 640, 384, 256, 128)
DESTINATIONS = [0x02010000]
for delta in (0x96000, 0x25800, 0xb400, 0x3c00):
    DESTINATIONS.append(DESTINATIONS[-1] + delta)
SIZES = tuple(stride * (360 >> level) for level, stride in enumerate(STRIDES))
GUARD = b"\xa5\x5a\xc3\x3c"


def chunks(data):
    for offset in range(0, len(data), 2048):
        yield offset, data[offset:offset + 2048]


@unittest.skipUnless(QEMU.is_file(), "QEMU has not been built")
class PrcDeviceTests(unittest.TestCase):
    def test_pyramid_dma_guards_timing_and_rejected_jobs(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            directory = Path(directory)
            source = directory / "black-white.rgb"
            source.write_bytes(bytes(640 * 480 * 3) + bytes([255]) * (640 * 480 * 3))
            options = (f"cp-frame-events=7,cp-frame-source={source},"
                       "cp-camcore=on,cp-prc=on,cp-prc-ports=on")
            with QTest(directory, options) as qtest:
                def configure():
                    for offset, value in ((0x100, 1), (0x108, 1), (0x124, 1),
                                          (0x120, 0x00a00168), (0x13c, 0x1f), (8, 6)):
                        qtest.writel(PRC + offset, value)
                    for level, address in enumerate(DESTINATIONS):
                        qtest.writel(PRC + 0x128 + 4 * level, address)

                def fill():
                    for address, size in zip(DESTINATIONS, SIZES):
                        for offset, data in chunks(GUARD + bytes([0xa5]) * size + GUARD):
                            qtest.write(address - 4 + offset, data)

                def compare(address, expected):
                    for offset, data in chunks(expected):
                        self.assertEqual(qtest.read(address + offset, len(data)), data,
                                         f"RAM differs at {address + offset:#x}")

                def untouched():
                    for address, size in zip(DESTINATIONS, SIZES):
                        compare(address - 4, GUARD + bytes([0xa5]) * size + GUARD)

                def start(aif=0x1803, run=1):
                    qtest.writel(PRC + 0x1200, aif)
                    qtest.writel(PRC + 0x110, run)

                def next_frame():
                    qtest.writel(IIF + 0x48, 1)
                    qtest.step(PERIOD_NS)

                configure()
                configure_frame_clock(qtest)
                qtest.step(PERIOD_NS + PHASE_NS)
                self.assertEqual(qtest.feed()[-1]["index"], 0)
                for luma in (0x10, 0xeb):
                    fill()
                    start()
                    qtest.step(99_999)
                    self.assertEqual(qtest.readl(PRC + 4) & 2, 0)
                    untouched()
                    qtest.step(1)
                    self.assertEqual(qtest.readl(PRC + 4) & 2, 2)
                    self.assertEqual(qtest.readl(PRC + 0x110) & 1, 0)
                    self.assertEqual(qtest.readl(PRC + 0x1200) & 1, 0)
                    for level, (address, stride) in enumerate(zip(DESTINATIONS, STRIDES)):
                        width, height = 640 >> level, 360 >> level
                        row = bytes((0x80, luma, 0x80, luma)) * (width // 2)
                        row += bytes(stride - 2 * width)
                        compare(address - 4, GUARD + row * height + GUARD)

                    # On the second pass, also block a different, fresh frame.
                    if luma == 0xeb:
                        next_frame()
                    # An unacknowledged cause blocks a fresh command and all DMA.
                    fill()
                    start()
                    qtest.step(100_000)
                    untouched()
                    self.assertEqual(qtest.readl(PRC + 4) & 2, 2)
                    qtest.writel(PRC + 4, 4)
                    self.assertEqual(qtest.readl(PRC + 4) & 2, 2)
                    qtest.writel(PRC + 4, 2)
                    self.assertEqual(qtest.readl(PRC + 4) & 2, 0)
                    if luma == 0x10:
                        # A consumed frame cannot be submitted again after ACK.
                        start()
                        qtest.step(100_000)
                        untouched()
                        self.assertEqual(qtest.readl(PRC + 4) & 2, 0)
                        next_frame()
                        self.assertEqual(qtest.feed()[-1]["index"], 1)

                for invalid in ("geometry", "overlap", "mmio", "disabled", "replaced",
                                "outputs", "aif", "run"):
                    with self.subTest(invalid=invalid):
                        configure()
                        next_frame()
                        fill()
                        if invalid == "geometry":
                            qtest.writel(PRC + 0x120, 0x00a00169)
                        elif invalid == "overlap":
                            qtest.writel(PRC + 0x12c, DESTINATIONS[0])
                        elif invalid == "mmio":
                            for level, address in enumerate(DESTINATIONS):
                                qtest.writel(PRC + 0x128 + level * 4,
                                             PRC + address - DESTINATIONS[0])
                        elif invalid == "disabled":
                            qtest.writel(PRC + 0x100, 0)
                        elif invalid == "outputs":
                            qtest.writel(PRC + 0x13c, 0x0f)
                        start(aif=0x1802 if invalid == "aif" else 0x1803,
                              run=0 if invalid == "run" else 1)
                        if invalid == "replaced":
                            qtest.step(50_000)
                            qtest.writel(PRC + 0x138, DESTINATIONS[-1] + 4)
                        qtest.step(100_000)
                        self.assertEqual(qtest.readl(PRC + 4) & 2, 0)
                        untouched()


if __name__ == "__main__":
    unittest.main()
