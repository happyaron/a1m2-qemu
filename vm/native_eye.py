#!/usr/bin/env python3
"""Replay α1 II 4.00 CP XED driver selection and eye graph descriptors offline."""

import argparse
from dataclasses import asdict, dataclass
import json
from struct import iter_unpack, pack

if __package__:
    from . import native_xhd as cp
else:
    import native_xhd as cp


# The manager constructor creates the two XED driver objects, then writes
# their pointers to the same IP-indexed table that the XHD fixture uses.
EYE_DRIVER_SETUP = 0x755ECA
EYE_DRIVER_SETUP_END = 0x755EEC
EYE_DRIVER_TABLE = 0x755F2E
EYE_DRIVER_TABLE_END = 0x755F3A
EYE_BLOCK = cp.RAM + 0x4000
EYE_IPS = (0, 1)
MAX_REGIONS = 8


@dataclass(frozen=True)
class GraphParameters:
    block_offset: int
    graph: int
    input_count: int
    input_bytes: int
    output_bindings: int


@dataclass(frozen=True)
class EyeReplay:
    auto_ip: int
    selector: int
    driver_offset: int
    tuning_config_address: int
    allocation_size: int
    parameter_view_size: int
    result_view_offset: int
    result_view_size: int
    schedule: tuple[tuple[int, int, int], ...]
    graphs: tuple[GraphParameters, ...]


def choose_eye_driver(fixture, ip, regions):
    fixture.run(cp.CP_BASE + cp.AUTO_CONSTRUCTOR, cp.CP_BASE + cp.AUTO_VTABLE_INSTALLED,
                args=(cp.MANAGER,))
    fixture.run(cp.CP_BASE + EYE_DRIVER_SETUP, cp.CP_BASE + EYE_DRIVER_SETUP_END,
                registers=((cp.UC_ARM_REG_R4, cp.MANAGER),))
    # Keep FP and the stack slot written by the first constructor slice.
    fixture.run(cp.CP_BASE + EYE_DRIVER_TABLE, cp.CP_BASE + EYE_DRIVER_TABLE_END)

    fixture.cpu.mem_write(cp.SCHEDULE + 0x1C, bytes([ip]))
    fixture.run(cp.CP_BASE + cp.AUTO_SELECTOR, cp.CP_BASE + cp.AUTO_SELECTOR_END,
                registers=((cp.UC_ARM_REG_SB, cp.INDEX), (cp.UC_ARM_REG_FP, cp.SCHEDULE),
                           (cp.UC_ARM_REG_R4, cp.DISPATCH_COUNT)))
    selector = fixture.read_reg(cp.UC_ARM_REG_R2)

    fixture.write_words(cp.MANAGER + 0xA3C, 1)
    fixture.write_words(cp.REQUEST, regions, cp.REGION)
    for index in range(regions):
        region = cp.REGION + index * 0x20
        fixture.cpu.mem_write(region + 8, pack("<4H", 160 + 32 * index, 240, 128, 128))
        fixture.cpu.mem_write(region + 0x1C, bytes([ip]))

    fixture.write_words(cp.STACK, 0)  # Fifth argument supplied by the native caller.
    driver = fixture.run(fixture.virtual_method(cp.MANAGER, 0x40),
                         cp.CP_BASE + cp.PARAMETER_VIEW_CALL,
                         args=(cp.MANAGER, cp.REQUEST, selector, cp.FRAME_INFO))
    if not cp.MANAGER <= driver < cp.BLOCK:
        raise RuntimeError("CP backend selected an eye driver outside the manager")
    if fixture.virtual_method(driver, 0x14) != fixture.read_reg(cp.UC_ARM_REG_R2):
        raise RuntimeError("CP backend did not select an XED parameter view")
    return selector, driver


def eye_schedule(fixture, driver, regions, view_size, block=EYE_BLOCK):
    count = fixture.run(fixture.virtual_method(driver, 0x08),
                        args=(driver, block, regions, cp.RECORDS))
    if count != 2 * regions + 1:
        raise RuntimeError(f"unexpected XED descriptor count {count}")
    records = iter_unpack("<HHI", fixture.cpu.mem_read(cp.RECORDS, count * 8))
    schedule = tuple((proc, operation, address - block)
                     for proc, operation, address in records)
    if any(not 0 <= offset < view_size for _, _, offset in schedule):
        raise RuntimeError("XED descriptor references memory outside the parameter view")
    return schedule


def graph_parameters(fixture, schedule):
    # Procedure 1 goes to the NPU. Its parameter records were written by
    # original XED initialization and located by the original descriptors.
    for proc, operation, offset in schedule:
        if (proc, operation) == (1, 2):
            words = fixture.read_words(EYE_BLOCK + offset, 7)
            graph, _, _, inputs, outputs, _, input_bytes = words
            yield GraphParameters(offset, graph, inputs, input_bytes, outputs)


def replay_eye(ip, regions=1, image=None):
    if ip not in EYE_IPS:
        raise ValueError(f"expected one of the XED fixture IPs {EYE_IPS}")
    if not 1 <= regions <= MAX_REGIONS:
        raise ValueError(f"expected between 1 and {MAX_REGIONS} regions")
    fixture = cp.Fixture(cp.CP_IMAGE.read_bytes() if image is None else image)
    selector, driver = choose_eye_driver(fixture, ip, regions)
    allocation_size = fixture.run(fixture.virtual_method(driver, 0x1C),
                                  args=(driver, EYE_BLOCK))
    fixture.run(fixture.virtual_method(driver, 0x14), args=(driver, cp.VIEW))
    block, view_size = fixture.read_words(cp.VIEW, 2)
    fixture.run(fixture.virtual_method(driver, 0x18), args=(driver, cp.VIEW, regions))
    result_address, result_size = fixture.read_words(cp.VIEW, 2)
    result_offset = result_address - EYE_BLOCK
    if block != EYE_BLOCK or not view_size <= result_offset <= allocation_size - result_size:
        raise RuntimeError("XED parameter or result view references unexpected memory")

    tuning_config_address, = fixture.read_words(driver + 0x18, 1)
    schedule = eye_schedule(fixture, driver, regions, view_size)
    graphs = tuple(graph_parameters(fixture, schedule))
    if len(graphs) != regions:
        raise RuntimeError("XED schedule did not contain one graph record per region")
    return EyeReplay(ip, selector, driver - cp.MANAGER, tuning_config_address, allocation_size,
                     view_size, result_offset, result_size, schedule, graphs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", type=int, choices=EYE_IPS, action="append",
                        help="repeat to select IPs; the default runs both XED routes")
    parser.add_argument("--regions", type=int, choices=range(1, MAX_REGIONS + 1), default=1)
    args = parser.parse_args()
    image = cp.CP_IMAGE.read_bytes()
    print(json.dumps({"cp_sha256": cp.CP_SHA256,
                      "routes": [asdict(replay_eye(ip, args.regions, image))
                                 for ip in args.ip or EYE_IPS]}, indent=2))


if __name__ == "__main__":
    main()
