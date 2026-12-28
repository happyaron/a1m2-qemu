#!/usr/bin/env python3
"""Decode an Adam command with the 4.00 firmware in an isolated CPU."""
import argparse
import json
from struct import pack, unpack

if __package__:
    from . import native_adam as adam
else:
    import native_adam as adam

from unicorn import UC_HOOK_CODE, UC_HOOK_INTR
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R12
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3

HIF_CONSTRUCTOR = 0x0FE1F1D8
HIF_DECODE = 0x0FE1F694
EVENT = adam.MANAGER + 0x600
# Static constructors for the four power-control subsystems.
SUBSYSTEM_CONSTRUCTORS = (0x0FE832F0, 0x0FE83FB8, 0x0FE84068, 0x0FE84118)
ARGUMENTS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)


def run(cpu, entry, *args):
    cpu.reg_write(UC_ARM_REG_LR, adam.END)
    for reg, value in zip(ARGUMENTS, args):
        cpu.reg_write(reg, value)
    cpu.emu_start(entry, adam.END, count=1_000_000)
    return cpu.reg_read(UC_ARM_REG_PC) == adam.END


def dispatch(words):
    """Return the event and firmware handler selected from four FE words."""
    if words[0] not in (1, 5):
        raise ValueError("This probe accepts Adam FE command 1 or 5")
    cpu = adam.adam_cpu(adam.load_app())
    report = {"adam_sha256": adam.APP_SHA256, "command_words": list(words), "cache_calls": []}

    def discard_trace(arm, _address, _size, _data):
        arm.reg_write(UC_ARM_REG_PC, arm.reg_read(UC_ARM_REG_LR))

    def service(arm, interrupt, _data):
        pc = arm.reg_read(UC_ARM_REG_PC)
        if interrupt != 2:
            raise RuntimeError(f"Unexpected Adam interrupt {interrupt}")
        args = [arm.reg_read(reg) for reg in ARGUMENTS]
        if pc == 0x0FE521D8:
            # The cache supervisor call acts on the probe's coherent memory.
            report["cache_calls"].append(list(unpack("<4I", arm.mem_read(args[0], 16))))
            arm.reg_write(UC_ARM_REG_R0, 0)
            return
        instruction, = unpack("<I", arm.mem_read(pc - 4, 4))
        report["unimplemented_service"] = {
            "instruction": pc - 4,
            "svc_immediate": instruction & 0xFFFFFF,
            "selector": arm.reg_read(UC_ARM_REG_R12),
            "arguments": args,
        }
        arm.emu_stop()

    cpu.hook_add(UC_HOOK_CODE, discard_trace, begin=adam.TRACE_EVENT, end=adam.TRACE_EVENT)
    cpu.hook_add(UC_HOOK_INTR, service)
    for entry in (*SUBSYSTEM_CONSTRUCTORS, HIF_CONSTRUCTOR):
        if not run(cpu, entry, adam.MANAGER):
            raise RuntimeError(f"Adam constructor stopped at {cpu.reg_read(UC_ARM_REG_PC):#x}")
    cpu.mem_write(adam.COMMAND, pack("<4I", *words))
    if not run(cpu, HIF_DECODE, adam.MANAGER, 0, EVENT) or cpu.reg_read(UC_ARM_REG_R0) != 1:
        raise RuntimeError("Adam's general request decoder did not produce an event")

    # The worker at 0xfe1f50c passes event+8 in r3. The byte at +12
    # controls the extra queue operation at 0xfe1faa8.
    event, event_ref, mode, queue_flag, parameter, length = unpack(
        "<B3xIIB7x2I", cpu.mem_read(EVENT, 28))
    obj, = unpack("<I", cpu.mem_read(event_ref, 4))
    vtable, = unpack("<I", cpu.mem_read(obj, 4))
    handler, = unpack("<I", cpu.mem_read(vtable + 0x14, 4))
    report.update(event=event, mode=mode, queue_flag=queue_flag, parameter=parameter,
                  length=length, handler=handler)

    if words[0] == 1:
        # Try the original initializer for this event's subsystem. It normally
        # runs at Adam startup before the worker can process a power request.
        initializer, = unpack("<I", cpu.mem_read(vtable + 8, 4))
        report["subsystem_initializer"] = initializer
        report["initializer_returned"] = run(cpu, initializer, obj)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("words", nargs=4, type=lambda value: int(value, 0))
    print(json.dumps(dispatch(parser.parse_args().words), indent=2))
