"""Read completed α1 II 4.00 XED result records with the original CP driver."""

from dataclasses import dataclass
from struct import Struct, pack, unpack_from

if __package__:
    from .native_eye import EYE_BLOCK, EYE_IPS, MAX_REGIONS, choose_eye_driver, cp
else:
    from native_eye import EYE_BLOCK, EYE_IPS, MAX_REGIONS, choose_eye_driver, cp

from unicorn.arm_const import UC_ARM_REG_FPEXC


RESULT_VIEW = 0x18
GET_RESULT = 0x24
# The result view starts with eight 0x10-byte classification records. The
# remaining offsets are byte counts and 32 packed words for each ROI channel.
PEAK_COUNTS_OFFSET = 0x84
PEAKS_OFFSET = 0x9C
PEAKS_STRIDE = 0x80
MAX_PEAKS = PEAKS_STRIDE // 4
RESULT_RECORD_SIZE = 0x344
RESULT_RECORD = cp.RAM + 0xF400
CHANNEL_OFFSETS = (0x38, 0x13C, 0x240)
PEAK_RECORD = Struct("<fhh")


@dataclass(frozen=True)
class Peak:
    x: int
    y: int
    score: float


@dataclass(frozen=True)
class EyeResult:
    region: tuple[int, int, int, int, int]
    subject_class: int
    visibility: tuple[int, int, int]
    left_eye: tuple[Peak, ...]
    right_eye: tuple[Peak, ...]
    nose: tuple[Peak, ...]
    record: bytes


def _read_peaks(record, offset):
    count, = unpack_from("<I", record, offset)
    start = offset + 4
    peaks = record[start:start + count * PEAK_RECORD.size]
    return tuple(Peak(x, y, score) for score, x, y in PEAK_RECORD.iter_unpack(peaks))


def consume_eye_result(fixture, driver, result_bytes):
    """Run native GetResult for each region on a configured XED driver."""
    region_count, = fixture.read_words(driver + 0x1C, 1)
    fixture.run(fixture.virtual_method(driver, RESULT_VIEW),
                args=(driver, cp.VIEW, region_count))
    address, size = fixture.read_words(cp.VIEW, 2)
    if len(result_bytes) != size:
        raise ValueError(f"XED result view requires {size:#x} bytes")

    # GetResult uses the reported counts directly to walk the fixed arrays.
    counts = result_bytes[PEAK_COUNTS_OFFSET:PEAK_COUNTS_OFFSET + 3 * region_count]
    if any(count > MAX_PEAKS for count in counts):
        raise ValueError(f"XED peak count exceeds {MAX_PEAKS} entries per channel")

    fixture.cpu.mem_write(address, bytes(result_bytes))
    cpacr = (15, 0, 1, 0, 2, 0, False)
    fixture.cpu.cpr_write(*cpacr, fixture.cpu.cpr_read(*cpacr) | (0xF << 20))
    fpexc = fixture.cpu.reg_read(UC_ARM_REG_FPEXC)
    fixture.cpu.reg_write(UC_ARM_REG_FPEXC, fpexc | (1 << 30))
    get_result = fixture.virtual_method(driver, GET_RESULT)
    results = []
    for index in range(region_count):
        fixture.cpu.mem_write(RESULT_RECORD, bytes(RESULT_RECORD_SIZE))
        fixture.run(get_result, args=(driver, index, RESULT_RECORD), count=20000)
        record = bytes(fixture.cpu.mem_read(RESULT_RECORD, RESULT_RECORD_SIZE))
        region = unpack_from("<4Hh", record, 8)
        subject_class, = unpack_from("<I", record, 0x20)
        visibility = unpack_from("<3B", record, 0x30)
        left_eye, right_eye, nose = (_read_peaks(record, offset) for offset in CHANNEL_OFFSETS)
        results.append(EyeResult(region, subject_class, visibility, left_eye, right_eye,
                                 nose, record))
    return tuple(results)


def replay_eye_result(ip, regions, frame_size, result_bytes, image=None):
    """Set up a driver with cached regions (cx, cy, width, height, roll) in frame units."""
    if ip not in EYE_IPS:
        raise ValueError(f"expected one of the XED fixture IPs {EYE_IPS}")
    if not 1 <= len(regions) <= MAX_REGIONS:
        raise ValueError(f"expected between 1 and {MAX_REGIONS} regions")

    fixture = cp.Fixture(cp.CP_IMAGE.read_bytes() if image is None else image)
    _, driver = choose_eye_driver(fixture, ip, len(regions))
    fixture.run(fixture.virtual_method(driver, 0x1C), args=(driver, EYE_BLOCK))
    fixture.write_words(driver + 0x1C, len(regions))
    fixture.cpu.mem_write(driver + 0x128, pack("<2H", *frame_size))
    for index, region in enumerate(regions):
        address = driver + 0x20 + index * 0x20
        fixture.cpu.mem_write(address + 8, pack("<4Hh", *region))
        fixture.cpu.mem_write(address + 0x1C, bytes([ip]))
    return consume_eye_result(fixture, driver, result_bytes)
