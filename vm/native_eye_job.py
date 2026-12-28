"""Build an XED job from crop geometry with the α1 II 4.00 CP driver."""
from hashlib import sha256
from struct import pack, unpack_from
import sys

if __package__:
    from .adam_params import BACKUP, EMU
    from .native_eye import choose_eye_driver, cp, eye_schedule, MAX_REGIONS
else:
    from adam_params import BACKUP, EMU
    from native_eye import choose_eye_driver, cp, eye_schedule, MAX_REGIONS

from unicorn.arm_const import UC_ARM_REG_FPEXC

# Private shared RAM, outside the boot/load buffers. The fixture supplies
# a frame address and the RGB tensors, never emulates the raw sensor here.
BLOCK = 0x16DF0000
FRAME = 0x11000000
POINTERS = cp.RAM + 0x3000
TUNING = 0x01738F40
TUNING_SHA256 = "1d5d7bfd19c09139fb8656629a83d00d25b1257f7a887d98e52949075046dec5"


def tuning(backup, index, expected_sha256):
    """Read the length-prefixed group 6 resource from the CP Map B fixture."""
    sys.path.insert(0, str(EMU / "third_party/prism-research"))
    try:
        from tools.research.cp_volume import Volume
        data = backup.read_bytes()
        block = Volume(data).blocks[0]
        entry = block.record(block.directory()[6].first_index + index)
    finally:
        sys.path.pop(0)
    offset = block.offset + entry.data_offset
    size, = unpack_from("<H", data, offset)
    contents = data[offset + 2:offset + 2 + size]
    if sha256(contents).hexdigest() != expected_sha256:
        raise ValueError(f"Unexpected 4.00 XED tuning record {0x60000 + index:#x}")
    return contents


class EyeJob:
    """The XED driver caches the actual regions for its later GetResult calls."""

    def __init__(self, regions, frame_size, image=None, backup=BACKUP):
        if not 1 <= len(regions) <= MAX_REGIONS:
            raise ValueError("XED requires one to eight regions")
        self.fixture = f = cp.Fixture(cp.CP_IMAGE.read_bytes() if image is None else image)
        self.selector, self.driver = choose_eye_driver(f, 0, len(regions))
        driver = self.driver
        f.cpu.cpr_write(15, 0, 1, 0, 2, 0, False, 0xF << 20)
        f.cpu.reg_write(UC_ARM_REG_FPEXC, 1 << 30)
        # The first page is already mapped for the CP debug controls.
        f.cpu.mem_map(0x01739000, 4096)
        if f.read_words(driver + 0x18, 1) != (TUNING,):
            raise ValueError("Unexpected XED tuning destination")
        f.cpu.mem_write(TUNING, tuning(backup, 0x11, TUNING_SHA256))
        f.cpu.mem_map(BLOCK, 0x4000)
        f.run(f.virtual_method(driver, 0x1C), args=(driver, BLOCK))
        f.run(f.virtual_method(driver, 0x14), args=(driver, cp.VIEW))
        address, view_size = f.read_words(cp.VIEW, 2)
        f.run(f.virtual_method(driver, 0x18), args=(driver, cp.VIEW, len(regions)))
        self.result, self.result_size = f.read_words(cp.VIEW, 2)

        # SetParameters takes an array of region pointers, unlike the route
        # selector's contiguous region array. Each rectangle uses center units.
        f.write_words(cp.REQUEST, len(regions), POINTERS)
        for index, region in enumerate(regions):
            pointer = cp.REGION + 32 * index
            f.write_words(POINTERS + 4 * index, pointer)
            f.cpu.mem_write(pointer + 8, pack("<4Hh", *region))
        f.run(f.virtual_method(driver, 0x0C), args=(driver, cp.REQUEST, self.result, 0))
        width, height = frame_size
        f.cpu.mem_write(cp.FRAME_INFO, pack("<I4H", FRAME, width, height, width, 0))
        f.run(f.virtual_method(driver, 0x10), args=(driver, cp.FRAME_INFO))
        self.schedule = eye_schedule(f, driver, len(regions), view_size, address)
        self.parameters = bytes(f.cpu.mem_read(address, view_size))
        self.graphs = [self.parameters[offset:offset + 0x414] for proc, op, offset in self.schedule
                       if (proc, op) == (1, 2)]
