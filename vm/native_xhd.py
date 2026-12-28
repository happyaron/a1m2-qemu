#!/usr/bin/env python3
"""Replay α1 II 4.00 CP graph selection and XHD descriptor construction offline."""

import argparse
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from struct import iter_unpack, pack, unpack


if __package__:
    from .prepare import DEV
else:
    from prepare import DEV

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc, UcError
from unicorn import UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import (
    UC_ARM_REG_FP,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_SB,
    UC_ARM_REG_SP,
)

CP_IMAGE = DEV / "nflasha8_unpacked/cpapp-b.bin"
CP_SHA256 = "96b41427958c1b412b3e15c5bd9b51e34657ae1e1246344438b8368031ca4859"
CP_BASE = 0x108000
AUTO_IPS = (2, 3, 4, 5)

# File offsets in the pinned CP image. See a1ii-auto-schedule.md in the
# Sony_Camera_Detection_Models reference's debug/deepseek_dispatch directory.
AUTO_CONSTRUCTOR = 0x755E6E
AUTO_VTABLE_INSTALLED = 0x755E86
AUTO_DRIVER_SETUP = 0x755EE6
AUTO_DRIVER_SETUP_END = 0x755F52
AUTO_SELECTOR = 0x1C1A24
AUTO_SELECTOR_END = 0x1C1A52
PARAMETER_VIEW_CALL = 0x1C3788
SERVICE_GETTER = 0x7553BE
RETURN_INSTRUCTION = 0x7553C6
SKIPPED_CALLS = (0x7822FE, 0x1C084C, 0x1B7488)  # Unused driver, two loggers.

# Private emulated storage, separate from the CP image and its MMIO ranges.
RAM = 0x02000000
MANAGER = RAM
BLOCK = RAM + 0x1000
REQUEST = RAM + 0x2000
REGION = RAM + 0x2100
FRAME_INFO = RAM + 0x2200
SCHEDULE = RAM + 0x2300
INDEX = RAM + 0x2400
DISPATCH_COUNT = RAM + 0x2404
RECORDS = RAM + 0x2500
VIEW = RAM + 0x2600
SERVICE = RAM + 0x2700
SERVICE_VTABLE = RAM + 0x2800
STACK = RAM + 0xFF00
RETURN = RAM + 0xF000


@dataclass(frozen=True)
class Replay:
    auto_ip: int
    selector: int
    driver_offset: int
    target: int
    graph: int
    input_count: int
    input_bytes: int
    output_bindings: int
    parameter_view_size: int
    long_schedule: tuple[tuple[int, int, int], ...]
    short_schedule: tuple[tuple[int, int, int], ...]


class Fixture:
    def __init__(self, image):
        if sha256(image).hexdigest() != CP_SHA256:
            raise ValueError("expected the pinned α1 II 4.00 CP image")

        self.cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        image_size = (len(image) + 4095) & ~4095
        self.cpu.mem_map(CP_BASE, image_size, UC_PROT_READ | UC_PROT_WRITE)
        self.cpu.mem_write(CP_BASE, image)
        self.cpu.mem_protect(CP_BASE, image_size, UC_PROT_READ | UC_PROT_EXEC)
        self.cpu.mem_map(RAM, 0x10000, UC_PROT_READ | UC_PROT_WRITE)
        # Zero debug controls suppress optional logging. The file image does
        # not contain this runtime page.
        self.cpu.mem_map(0x01738000, 0x1000, UC_PROT_READ)

        # The backend calls a peripheral service before choosing the driver.
        # Give it a synthetic object and an immediate-return callback.
        self.write_words(SERVICE, SERVICE_VTABLE)
        self.write_words(SERVICE_VTABLE + 0x38, CP_BASE + RETURN_INSTRUCTION + 1)
        for offset in (*SKIPPED_CALLS, SERVICE_GETTER):
            address = CP_BASE + offset
            self.cpu.hook_add(UC_HOOK_CODE, self.skip_call, begin=address, end=address)

    def skip_call(self, cpu, address, _size, _data):
        if address == CP_BASE + SERVICE_GETTER:
            cpu.reg_write(UC_ARM_REG_R0, SERVICE)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def read_reg(self, register):
        return self.cpu.reg_read(register)

    def write_words(self, address, *words):
        self.cpu.mem_write(address, pack(f"<{len(words)}I", *words))

    def read_words(self, address, count):
        return unpack(f"<{count}I", self.cpu.mem_read(address, 4 * count))

    def virtual_method(self, object_address, slot):
        table, = self.read_words(object_address, 1)
        method, = self.read_words(table + slot, 1)
        return method

    def run(self, start, stop=RETURN, args=(), registers=(), *, count=10000):
        self.cpu.reg_write(UC_ARM_REG_SP, STACK)
        self.cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
        for register, value in (*zip((UC_ARM_REG_R0, UC_ARM_REG_R1,
                                      UC_ARM_REG_R2, UC_ARM_REG_R3), args), *registers):
            self.cpu.reg_write(register, value)
        try:
            self.cpu.emu_start(start | 1, stop, count=count)
        except UcError as error:
            pc = self.read_reg(UC_ARM_REG_PC)
            raise RuntimeError(f"CP fixture stopped at VA {pc:#x}: {error}") from error
        if self.read_reg(UC_ARM_REG_PC) != stop:
            raise RuntimeError(f"CP fixture did not reach VA {stop:#x} within {count} instructions")
        return self.read_reg(UC_ARM_REG_R0)

    def choose_driver(self, ip):
        # Run the manager vtable store, then skip unrelated service setup.
        self.run(CP_BASE + AUTO_CONSTRUCTOR, CP_BASE + AUTO_VTABLE_INSTALLED,
                 args=(MANAGER,))
        # The XHD portion of the original manager constructor installs all
        # four drivers and populates the IP-indexed array. Its stack slot +8
        # and FP refer to unrelated XED objects and are zero in this fixture.
        self.write_words(STACK + 8, 0)
        self.run(CP_BASE + AUTO_DRIVER_SETUP, CP_BASE + AUTO_DRIVER_SETUP_END,
                 registers=((UC_ARM_REG_R4, MANAGER), (UC_ARM_REG_FP, 0)))
        self.cpu.mem_write(SCHEDULE + 0x1C, bytes([ip]))
        self.run(CP_BASE + AUTO_SELECTOR, CP_BASE + AUTO_SELECTOR_END,
                 registers=((UC_ARM_REG_SB, INDEX), (UC_ARM_REG_FP, SCHEDULE),
                            (UC_ARM_REG_R4, DISPATCH_COUNT)))
        selector = self.read_reg(UC_ARM_REG_R2)

        # One synthetic ROI and one available job slot in the manager.
        self.write_words(MANAGER + 0xA3C, 1)
        self.write_words(REQUEST, 1, REGION)
        self.cpu.mem_write(REGION + 8, pack("<4H", 320, 240, 128, 128))
        self.cpu.mem_write(REGION + 0x1C, bytes([ip]))
        self.write_words(STACK, 0)  # The original caller supplies this fifth argument.

        driver = self.run(self.virtual_method(MANAGER, 0x40), CP_BASE + PARAMETER_VIEW_CALL,
                          args=(MANAGER, REQUEST, selector, FRAME_INFO))
        if not MANAGER <= driver < BLOCK:
            raise RuntimeError("CP backend selected a driver outside the manager")
        if self.virtual_method(driver, 0x14) != self.read_reg(UC_ARM_REG_R2):
            raise RuntimeError("CP backend did not select an XHD parameter view")
        return selector, driver

    def descriptors(self, driver, full):
        method = self.virtual_method(driver, 0x08)
        count = self.run(method, args=(driver, BLOCK, full, RECORDS))
        if not 1 <= count <= 3:
            raise RuntimeError(f"unexpected XHD descriptor count {count}")
        return tuple((proc, operation, address - BLOCK) for proc, operation, address in
                     iter_unpack("<HHI", self.cpu.mem_read(RECORDS, count * 8)))

    def replay(self, ip):
        if ip not in AUTO_IPS:
            raise ValueError(f"expected one of the XHD fixture IPs {AUTO_IPS}")
        selector, driver = self.choose_driver(ip)
        target, = self.read_words(driver + 8, 1)

        # The original initialize vtable member sets the parameter-block
        # fields. These are ordinary writes to fixture RAM; engine addresses
        # embedded in descriptors are data and are never dereferenced here.
        self.run(self.virtual_method(driver, 0x1C), args=(driver, BLOCK))
        graph, _, _, inputs, outputs, _, input_bytes = self.read_words(BLOCK + 0xA8, 7)
        self.run(self.virtual_method(driver, 0x14), args=(driver, VIEW))
        block, view_size = self.read_words(VIEW, 2)
        if block != BLOCK:
            raise RuntimeError("XHD parameter view references an unexpected block")

        return Replay(ip, selector, driver - MANAGER, target, graph, inputs, input_bytes,
                      outputs, view_size,
                      self.descriptors(driver, 1), self.descriptors(driver, 0))


def replay_xhd(ip, image=None):
    return Fixture(CP_IMAGE.read_bytes() if image is None else image).replay(ip)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", type=int, choices=AUTO_IPS, action="append",
                        help="repeat to select IPs; the default runs all four XHD routes")
    args = parser.parse_args()
    image = CP_IMAGE.read_bytes()
    print(json.dumps({"cp_sha256": CP_SHA256,
                      "routes": [asdict(replay_xhd(ip, image)) for ip in args.ip or AUTO_IPS]},
                     indent=2))


if __name__ == "__main__":
    main()
