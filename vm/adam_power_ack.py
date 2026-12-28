#!/usr/bin/env python3
"""Replay completion of Adam command 1 with a supplied handler return value."""
import argparse
import json
from struct import pack, unpack

if __package__:
    from . import native_adam as adam
else:
    import native_adam as adam

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0
from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2

POWER_DOWN = (1, 0, 0, 0)
CLOCK_PAGE = 0x01013000
TRACE_STAGE = 0x0FE0A71C
CACHE_SERVICE = 0x0FE521D4


def complete(command, handler_return, gpio_level=1):
    """Run the FE completion routine after the command 1 handler returns."""
    if tuple(command) != POWER_DOWN:
        raise ValueError("Expected the captured Adam PowerDown command")
    if not 0 <= handler_return <= 0xFFFFFFFF:
        raise ValueError("Adam handler return must fit in an ARM register")
    if gpio_level not in (0, 1):
        raise ValueError("Adam GPIO level must be 0 or 1")
    cpu = adam.adam_cpu(adam.load_app())
    cpu.mem_map(CLOCK_PAGE, 0x1000)
    cpu.mem_write(adam.COMMAND, pack("<4I", *command))
    cpu.mem_write(adam.MANAGER, pack("<I", adam.COMMAND))
    event_address = adam.MANAGER + 0x100
    event = bytearray(0x20)
    # The dispatcher selects event 5 for PowerDown. The worker's completion
    # event stores the handler's return byte and maps values above 3 to 4.
    event[0] = 5
    event[0x1C] = min(handler_return, 4)
    cpu.mem_write(event_address, bytes(event))
    cpu.reg_write(UC_ARM_REG_R1, event_address)
    cache_calls = adam.capture_cache_calls(cpu)
    actions = []
    level = gpio_level

    def before_cache(arm, _address, _size, _data):
        args = arm.reg_read(UC_ARM_REG_R0)
        actions.append({"cache": list(unpack("<4I", arm.mem_read(args, 16)))})

    def read_or_write_gpio(arm, address, _size, _data):
        nonlocal level
        port = arm.reg_read(UC_ARM_REG_R0)
        pin = arm.reg_read(UC_ARM_REG_R1)
        arg = arm.reg_read(UC_ARM_REG_R2)
        if (port, pin) != (3, 7):
            raise RuntimeError("Unexpected Adam completion GPIO")
        if address == adam.GPIO_READ:
            actions.append({"gpio_read": [port, pin, level]})
            arm.mem_write(arg, pack("<I", level))
        else:
            if cache_calls != [(adam.COMMAND, 16, 1, 2)]:
                raise RuntimeError("Adam signaled before cleaning the command buffer")
            level = arg
            actions.append({"gpio_write": [port, pin, level]})
        finish_service(arm)

    def finish_service(arm, *_):
        arm.reg_write(UC_ARM_REG_R0, 0)
        arm.reg_write(UC_ARM_REG_PC, arm.reg_read(UC_ARM_REG_LR))

    def record_write(_arm, _kind, address, width, value, _data):
        kind = "trace_stage" if address == TRACE_STAGE else "clock_write"
        actions.append({kind: [address, width, value]})

    cpu.hook_add(UC_HOOK_CODE, before_cache, begin=CACHE_SERVICE, end=CACHE_SERVICE)
    cpu.hook_add(UC_HOOK_CODE, finish_service, begin=adam.TRACE_EVENT, end=adam.TRACE_EVENT)
    for address in (adam.GPIO_READ, adam.GPIO_WRITE):
        cpu.hook_add(UC_HOOK_CODE, read_or_write_gpio, begin=address, end=address)
    cpu.hook_add(UC_HOOK_MEM_WRITE, record_write, begin=TRACE_STAGE, end=TRACE_STAGE + 3)
    cpu.hook_add(UC_HOOK_MEM_WRITE, record_write, begin=CLOCK_PAGE, end=CLOCK_PAGE + 0xFFF)
    cpu.emu_start(adam.COMPLETE_ENTRY, adam.END, count=1000)
    if cpu.reg_read(UC_ARM_REG_PC) != adam.END or level != (gpio_level ^ 1):
        raise RuntimeError("Adam did not complete PowerDown and toggle GPIO 3.7")
    return {
        "adam_sha256": adam.APP_SHA256,
        "event": event[0],
        "handler_return": handler_return,
        "command_words": list(unpack("<4I", cpu.mem_read(adam.COMMAND, 16))),
        "gpio": {"port": 3, "pin": 7, "toggle": True, "level": level},
        "cache_calls": [list(call) for call in cache_calls],
        "actions": actions,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handler_return", type=lambda value: int(value, 0))
    args = parser.parse_args()
    print(json.dumps(complete(POWER_DOWN, args.handler_return), indent=2))
