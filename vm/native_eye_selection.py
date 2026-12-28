"""Replay the α1 II 4.00 CP XED-to-keypoint selector for one result record."""

from dataclasses import dataclass
from struct import pack, unpack_from

if __package__:
    from .native_eye_job import BACKUP, cp, tuning
    from .native_eye_result import CHANNEL_OFFSETS, MAX_PEAKS, RESULT_RECORD_SIZE
else:
    from native_eye_job import BACKUP, cp, tuning
    from native_eye_result import CHANNEL_OFFSETS, MAX_PEAKS, RESULT_RECORD_SIZE

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R5, UC_ARM_REG_R6


POST_CONFIG_CONSTRUCTOR = 0x88E4C2
POST_TUNING_SETUP = (0x88F812, 0x88F83E)
KEYPOINT_TABLE_SETUP = (0x89DABC, 0x89E13A)
POST_PROCESS_CONSTRUCTOR = 0x85BD42
SELECT_KEYPOINTS = 0x89D99A  # The manager adapter invokes the converter at 0x89D2D6.
THRESHOLD_RETURN = 0x89D564
COUNT_CHECK = 0x89D5C0
CLEAR_VALID = 0x89D5D2

POST_CONFIG = 0x0143EBE8
POST_TUNING_POINTER_PAGE = 0x011E8000
POST_TUNING = 0x01738B40
POST_TUNING_SHA256 = "6fd7e857e35db46595892338e85bdedec0979b0fbe1ea9ac586f69aad0a09c8a"
POST_PROCESS = cp.MANAGER + 0xA50
CONVERTER = POST_PROCESS + 0x180
INPUT_RECORD = cp.RAM + 0x9000
OUTPUT_RECORD = cp.RAM + 0x8800
KEYPOINT_RECORD_SIZE = 0xC8
POINT_OFFSETS = (0x58, 0x6C, 0x80)


@dataclass(frozen=True)
class SelectedPoint:
    x: float
    y: float
    score: float
    visibility: int


@dataclass(frozen=True)
class PeakGate:
    threshold: float
    passing: int
    enabled: bool
    rejected: bool


@dataclass(frozen=True)
class EyeSelection:
    valid: bool
    target: int
    part: int
    score: float
    left_eye: SelectedPoint | None
    right_eye: SelectedPoint | None
    nose: SelectedPoint | None
    peak_gate: PeakGate | None


class EyeSelector:
    """Use the configured EyeJob and the stock keypoint converter's default frame context."""

    def __init__(self, job, backup=BACKUP):
        self.fixture = fixture = job.fixture
        # Native constructors populate the configuration object, singleton
        # tables, and the manager's postprocessor. Zeroed BSS also provides the
        # firmware soft-float state. The EyeJob has already loaded BK4 0x60011.
        for page, size in ((0x0143E000, 0x1000), (0x019B5000, 0x2000),
                           (0x016A2000, 0x1000), (0x01488000, 0x1000),
                           (0x01983000, 0x1000)):
            fixture.cpu.mem_map(page, size, UC_PROT_READ | UC_PROT_WRITE)
        fixture.cpu.mem_write(POST_TUNING, tuning(backup, 0x10, POST_TUNING_SHA256))
        fixture.run(POST_CONFIG_CONSTRUCTOR, args=(POST_CONFIG,))
        # This CP .data pointer sits in the mapped firmware image.
        fixture.cpu.mem_protect(POST_TUNING_POINTER_PAGE, 0x1000,
                                UC_PROT_READ | UC_PROT_WRITE | UC_PROT_EXEC)
        try:
            fixture.run(*POST_TUNING_SETUP, registers=((UC_ARM_REG_R6, 0),))
        finally:
            fixture.cpu.mem_protect(POST_TUNING_POINTER_PAGE, 0x1000,
                                    UC_PROT_READ | UC_PROT_EXEC)
        fixture.run(*KEYPOINT_TABLE_SETUP)
        fixture.run(POST_PROCESS_CONSTRUCTOR, args=(POST_PROCESS, job.driver))
        for pc in (THRESHOLD_RETURN, COUNT_CHECK, CLEAR_VALID):
            fixture.cpu.hook_add(UC_HOOK_CODE, self.observe_gate, begin=pc, end=pc)

    def observe_gate(self, cpu, pc, size, user_data):
        # Observe the firmware's comparisons, including the actual invalidation
        # branch. Earlier exits can skip this gate entirely.
        if pc == THRESHOLD_RETURN:
            self.threshold, = unpack_from("<f", pack("<I", cpu.reg_read(UC_ARM_REG_R0)))
        elif pc == COUNT_CHECK:
            self.passing = cpu.reg_read(UC_ARM_REG_R5) & 255
            self.enabled = bool(cpu.reg_read(UC_ARM_REG_R0) & 1)
        elif pc == CLEAR_VALID:
            self.rejected = True

    def select(self, record):
        """Pass a native 0x344-byte GetResult record through the converter and invalidater."""
        if len(record) != RESULT_RECORD_SIZE:
            raise ValueError(f"GetResult record must be {RESULT_RECORD_SIZE:#x} bytes")
        counts = tuple(unpack_from("<I", record, offset)[0] for offset in CHANNEL_OFFSETS)
        if any(count > MAX_PEAKS for count in counts):
            raise ValueError(f"GetResult peak count exceeds {MAX_PEAKS} entries per channel")

        fixture = self.fixture
        self.passing = None
        self.rejected = False
        fixture.cpu.mem_write(INPUT_RECORD, bytes(record))
        fixture.cpu.mem_write(OUTPUT_RECORD, bytes(KEYPOINT_RECORD_SIZE))
        fixture.run(SELECT_KEYPOINTS, args=(OUTPUT_RECORD, CONVERTER, INPUT_RECORD),
                    count=1000000)
        result = fixture.cpu.mem_read(OUTPUT_RECORD, KEYPOINT_RECORD_SIZE)
        valid = bool(result[0])
        target, part = unpack_from("<BB", result, 0xA9)
        score, = unpack_from("<f", result, 8)
        points = []
        for count, offset in zip(counts, POINT_OFFSETS):
            if count:
                quality, x, y, visibility = unpack_from("<f4xffB", result, offset)
                points.append(SelectedPoint(x, y, quality, visibility))
            else:
                points.append(None)
        gate = None
        if self.passing is not None:
            gate = PeakGate(self.threshold, self.passing, self.enabled, self.rejected)
        return EyeSelection(valid, target, part, score, *points, gate)
