#!/usr/bin/env python3
"""Execute the ILCE-1M2 Adam power workers with serialized RTOS services and idle devices."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from struct import pack, unpack

if __package__:
    from . import native_adam as adam, adam_params, adam_power_ack
    from .native_adam_dispatch import ARGUMENTS, EVENT, HIF_CONSTRUCTOR, HIF_DECODE, run
else:
    import native_adam as adam
    import adam_params
    import adam_power_ack
    from native_adam_dispatch import ARGUMENTS, EVENT, HIF_CONSTRUCTOR, HIF_DECODE, run

from unicorn import UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_WRITE, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R12

# The 21-pair idle-device initialization packet emitted by the 4.00 driver.
INIT_SHA = "5af359a8a62d1b87dd3f95596d21482627af8cc31de90ae590c6e1cffcc6744a"
GIC = 0x21000000  # Private scratch addresses for distributor and CPU interface.
VIP = 0x03000000
TIMER = 0x01000020
HIF = 0x0FE9678C
HIF_GPIO_FLAG = 0x0FE96770
HIF_INPUT0 = 0x0FE96788
POWER_STATE = 0x0FEBD078
COMMAND_WORKER = 0x0FE1F4CC
WAKE_WORKER = 0x0FE1F574


class PowerMachine:
    def __init__(self, params):
        self.cpu = cpu = adam.adam_cpu(adam.load_app())
        # Initialized .data includes resource owners and the driver's IRQ descriptor.
        cpu.mem_protect(0x0FE92000, 0x2000, UC_PROT_READ | UC_PROT_WRITE)
        cpu.mem_write(0x0FE0A500, params)
        cpu.mem_map(0x16DFE000, 0x142000)  # mailbox pages and driver heap
        cpu.mem_map(0x1A000000, 0x6000000)  # device pool from 0xfe88738
        for base, size in ((GIC, 0x2000), (TIMER & ~4095, 4096), (VIP, 4096),
                           (0x0300C000, 0x2000), (0x01010000, 0x2000), (0x01013000, 4096),
                           (0x01018000, 4096), (0x01031000, 0x3000), (0x031C0000, 4096),
                           (0x03200000, 0x10000)):
            cpu.mem_map(base, size)
        self.put(0x0FEC3A28, GIC)
        self.put(0x0FEC3A24, GIC + 4096)
        self.put(VIP + 4, 0x7FFFFFFF)  # Engines idle. No sensor jobs in this replay.
        self.flags, self.sems, self.mutexes, self.irqs = {}, {}, {}, {}
        self.calls, self.interrupts = Counter(), Counter()
        self.cache, self.transitions, self.timers = [], [], []
        self.gpio = {}
        self.edges = []
        self.input0 = []
        cpu.mmio_map(0x01005000, 4096, self.gpio_read, None, self.gpio_write, None)
        self.queues = {1: [], 2: [], 3: []}  # HIF completion, wake, command
        self.blocked = False
        self.pending = None
        self.packet = None
        for address in (adam.TRACE_EVENT, 0x0FE1E17C):
            cpu.hook_add(UC_HOOK_CODE, self.skip_log, begin=address, end=address)
        cpu.hook_add(UC_HOOK_INTR, self.service)
        for base, end in ((0x03207710, 0x03207713), (0x03207548, 0x0320754B), (0x01018000, 0x01018013),
                          (0x01011C00, 0x01011C03), (0x01013040, 0x01013063)):
            cpu.hook_add(UC_HOOK_MEM_WRITE, self.control, begin=base, end=end)

    def words(self, address, count):
        return unpack(f"<{count}I", self.cpu.mem_read(address, 4 * count))

    def word(self, address):
        return self.words(address, 1)[0]

    def put(self, address, value):
        self.cpu.mem_write(address, pack("<I", value))

    @staticmethod
    def skip_log(cpu, _pc, _size, _data):
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def gpio_read(self, _cpu, offset, _width, _data):
        value = self.gpio.get(offset, 0)
        if offset == 0x410 and self.input0:
            value |= self.input0.pop(0)
        return value

    def gpio_write(self, _cpu, offset, _width, value, _data):
        # The original GPIO driver reads bank 3 back after each set/clear.
        if offset in (0x404, 0x408):
            old = self.gpio.get(0x410, 0)
            new = old | value if offset == 0x404 else old & ~value
            self.gpio[0x410] = new
            if (old ^ new) & 0x80:
                self.edges.append((new >> 7) & 1)
        self.gpio[offset] = value

    def control(self, _cpu, _kind, address, _width, value, _data):
        # Register handshakes from the firmware tables at 0xfe89fcc and 0xfe8a09c.
        # The virtual controller settles synchronously after each supported trigger.
        self.transitions.append([address, value])
        if address == 0x03207710:
            clock = self.word(0x03207300)
            if value == 0x20000 and clock & 0x30000 == 0x20000:
                self.put(0x03207760, self.word(0x03207760) & ~0xF00)
            if value == 0x100 and clock & 0x300 == 0x200:
                self.put(0x03207760, (self.word(0x03207760) & ~0xF0) | 0x10)
            if value == 0x200:
                self.put(0x03207760, self.word(0x03207760) & ~0xF0)
        elif address == 0x03207548 and value == 0x80000000:
            self.put(0x03207800, self.word(0x03207800) | 1)
        elif address == 0x01018000 and value in (0xAA01, 0xAA02):
            key, bit = (0x01018040, 0x20) if value == 0xAA02 else (0x01018020, 0x10)
            if self.word(key) == 0xA6 and self.word(0x01018008) & bit:
                self.put(0x0101800C, self.word(0x0101800C) | bit)
        elif address == 0x01018010:
            self.put(0x0101800C, self.word(0x0101800C) & ~value)

    def service(self, cpu, interrupt, _data):
        pc = cpu.reg_read(UC_ARM_REG_PC)
        selector = cpu.reg_read(UC_ARM_REG_R12)
        a, b, c, d = (cpu.reg_read(reg) for reg in ARGUMENTS)
        if interrupt != 2:
            raise RuntimeError(f"Adam exception {interrupt} at {pc:#x}")
        self.calls[f"{selector:#x}"] += 1
        result = 0
        if pc == 0x0FE521D8:
            self.cache.append(list(self.words(a, 4)))
        elif selector in (0x802C0100, 0x80220100, 0x80270100):
            result = len(self.flags) + len(self.sems) + len(self.mutexes) + 1
            if selector == 0x802C0100:
                self.flags[result] = self.word(a + 8)
            elif selector == 0x80220100:
                self.sems[result] = self.words(a + 8, 2)
            else:
                self.mutexes[result] = False
        elif selector in (0x80250300, 0x80240200):  # wait / signal semaphore
            count, limit = self.sems[a]
            count += -b if selector == 0x80250300 else b
            if not 0 <= count <= limit:
                raise RuntimeError(f"Unavailable or over-released Adam semaphore {a}")
            self.sems[a] = count, limit
        elif selector in (0x80290200, 0x802A0100):  # lock / unlock
            lock = selector == 0x80290200
            if self.mutexes[a] == lock:
                raise RuntimeError(f"Unbalanced Adam mutex {a}")
            self.mutexes[a] = lock
        elif selector == 0x800D0000:
            result = 1  # single task ID
        elif selector == 0x80430200:
            self.irqs[a] = self.word(b + 4)
        elif selector == 0x80440000:  # return from interrupt
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
            return
        elif selector == 0x802E0200:
            self.flags[a] |= b
        elif selector == 0x802F0200:
            self.flags[a] &= b
        elif selector == 0x80390400:  # send message
            self.queues[a].append(bytes(cpu.mem_read(b, c)))
        elif selector == 0x803A0300:  # receive message
            if not self.queues[a]:
                self.blocked = True
                cpu.emu_stop()
                return
            message = self.queues[a].pop(0)
            cpu.mem_write(b, message)
            result = len(message)
        elif selector in (0x80550100, 0x80560100) and a == 1:
            # HIF starts and stops its periodic command poll. No autonomous ticks.
            pass
        elif selector == 0x80300500 and c == 0x21:  # wait for any, clear matched bits
            if not self.flags[a] & b:
                self.blocked = True
                cpu.emu_stop()
                return
            self.put(d, self.flags[a])
            self.flags[a] &= ~b
        elif selector == 0x80300500 and c in (0, 0x11, 0x20):
            # Stop at the wait, run the installed ISR, then resume the waiting task.
            # The JNP driver's OR-and-clear wait uses a single-bit mask.
            if self.flags[a] & b != b:
                self.pending = (a, b, d, c)
                cpu.emu_stop()
                return
            self.put(d, self.flags[a])
            if c == 0x11:
                self.flags[a] = 0
            elif c == 0x20:
                self.flags[a] &= ~b
        else:
            raise RuntimeError(f"Unsupported Adam service {selector:#x} at {pc - 4:#x}")
        cpu.reg_write(UC_ARM_REG_R0, result)

    def device_event(self):
        start, control = self.word(VIP + 0x654), self.word(VIP + 0x3A4)
        if start != 0x1A000000 or control != 0x10015:
            raise RuntimeError("Expected VIP initialization queue")
        packet = self.cpu.mem_read(start, (control & 0xFFFF) * 8)
        self.packet = sha256(packet).hexdigest()
        if self.packet != INIT_SHA:
            raise RuntimeError("Unknown VIP command stream")
        # Only the known LOAD_STATE / STALL / EVENT / END stream is modeled.
        # The event ID comes from the packet. No inference commands are accepted.
        _, event, _, _ = unpack("<4I", packet[-16:])
        bits = (1 << (event & 31)) & self.word(VIP + 0x14)
        if not bits:
            raise RuntimeError("Masked VIP initialization event")
        self.put(VIP + 0x10, bits)
        self.irq(0x5E)
        self.put(VIP + 0x10, 0)
        self.put(VIP + 0x3A4, 0)

    def irq(self, number):
        enable = self.word(GIC + 0x100 + 4 * (number // 32))
        if not enable & (1 << (number & 31)):
            raise RuntimeError(f"Disabled Adam IRQ {number}")
        self.interrupts[number] += 1
        if not run(self.cpu, self.irqs[number]):
            raise RuntimeError(f"Adam IRQ {number} did not return")

    def call(self, entry, *args):
        cpu = self.cpu
        finished = run(cpu, entry, *args)
        while self.pending:
            ident, mask, output, mode = self.pending
            self.pending = None
            saved = cpu.context_save()
            if mask == 2 and self.word(TIMER + 8) & 0x80 and self.word(TIMER):
                self.timers.append(self.word(TIMER))
                self.put(TIMER + 0x14, 1)
                self.irq(0x34)
                self.put(TIMER + 0x14, 0)
            elif mask == 1:
                self.device_event()
            else:
                raise RuntimeError(f"No source for Adam event {mask:#x}")
            cpu.context_restore(saved)
            if self.flags[ident] & mask != mask:
                raise RuntimeError("Adam ISR did not release the waiting task")
            self.put(output, self.flags[ident])
            if mode == 0x11:
                self.flags[ident] = 0
            elif mode == 0x20:
                self.flags[ident] &= ~mask
            cpu.reg_write(UC_ARM_REG_R0, 0)
            cpu.emu_start(cpu.reg_read(UC_ARM_REG_PC), adam.END, count=1_000_000)
            finished = cpu.reg_read(UC_ARM_REG_PC) == adam.END
        if not finished and not self.blocked:
            raise RuntimeError(f"Adam stopped at {cpu.reg_read(UC_ARM_REG_PC):#x}")
        return cpu.reg_read(UC_ARM_REG_R0)

    def prepare(self):
        # Native static initializer array includes the device-manager constructor.
        for entry in self.words(0x0FE93140, 15):
            self.call(entry)
        self.call(HIF_CONSTRUCTOR, HIF)
        self.call(0x0FE1DE34)  # native GPIO descriptor setup
        self.gpio[0x410] = 0x80  # high from the preceding network load
        self.cpu.mem_write(HIF + 0x230, pack("<3I", 1, 2, 3))
        self.put(HIF + 0x23C, 1)  # HIF cyclic handler ID
        self.cpu.mem_write(adam.COMMAND, pack("<4I", *adam_power_ack.POWER_DOWN))
        if self.call(HIF_DECODE, HIF, 0, EVENT) != 1:
            raise RuntimeError("PowerDown event was not decoded")
        self.obj = self.word(self.word(EVENT + 4))
        self.vtable = self.word(self.obj)
        self.handler = self.word(self.vtable + 0x14)
        if self.handler != 0x0FE215D0 or self.word(EVENT) & 0xFF != 5:
            raise ValueError("Unexpected power controller")
        if self.call(self.word(self.vtable + 8), self.obj):
            raise RuntimeError("Power subsystem initialization failed")
        self.controllers = self.words(self.obj + 0x44, 4)
        self.common = [self.controllers[0] + 4, self.word(self.controllers[1] + 4),
                       self.controllers[2] + 4, self.controllers[3] + 4]

    def states(self):
        return [self.word(common + 8) for common in self.common]

    def run_until_blocked(self, entry):
        # Run until the next blocking receive, then return to the caller's stack.
        saved = self.cpu.context_save()
        self.call(entry, HIF)
        if not self.blocked:
            raise RuntimeError(f"Adam task {entry:#x} returned before waiting")
        self.cpu.context_restore(saved)
        self.blocked = False

    def run_task(self, entry):
        self.run_until_blocked(entry)
        message, = self.queues[1]
        self.queues[1].clear()
        return message

    def process(self, worker):
        if self.call(0x0FE1F930, HIF, EVENT):
            raise RuntimeError("Adam power resource acquisition failed")
        self.call(0x0FE1FA3C, HIF, EVENT)
        message = self.run_task(worker)
        self.cpu.mem_write(EVENT, message[4:])
        status = self.word(EVENT + 28) & 255
        self.call(0x0FE1F9A8, HIF, EVENT)
        self.call(adam.COMPLETE_ENTRY, HIF, EVENT)
        return status

    def enable_wake(self):
        self.cpu.mem_map(0x01006000, 4096)
        self.put(HIF_GPIO_FLAG, self.call(0x0FE52784, 0x0FE87764))
        if self.call(0x0FE48ECD, 0, 0x0FE1EA54, 1, HIF_INPUT0):
            raise RuntimeError("Adam GPIO input 0 registration failed")

    def wake(self):
        # A synthetic high-to-low input pulse. The native IRQ and HIF task
        # must produce the selector before decoding and scheduling a worker.
        self.input0 = [1, 0]
        number = self.word(HIF_INPUT0)
        self.irq(number)
        flag = self.flags[self.word(HIF_GPIO_FLAG)]
        selector = self.run_task(0x0FE1EC7C)[0]
        if self.call(HIF_DECODE, HIF, selector, EVENT) != 1:
            raise RuntimeError("Adam did not decode the GPIO wake event")
        event, ref, mode = self.words(EVENT, 3)
        if (event, self.word(ref), mode) != (3, self.obj, 1):
            raise RuntimeError("Unexpected Adam wake event")
        status = self.process(WAKE_WORKER)
        return dict(input="synthetic pulse on GPIO 3.0", irq=number, flag=flag, selector=selector,
                    event=event, mode=mode, handler_return=status, after=self.states(),
                    controller_state=self.word(POWER_STATE), words=list(self.words(adam.COMMAND + 0x50, 4)),
                    cache=self.cache[-1], gpio_levels=list(self.edges))


def replay(backup=adam_params.BACKUP, *, wake=False):
    machine = PowerMachine(adam_params.parameters(backup))
    machine.prepare()
    initialized = machine.states()
    if wake:
        machine.enable_wake()
    status = machine.process(COMMAND_WORKER)
    if machine.edges != [0] or machine.cache[-1] != [adam.COMMAND, 16, 1, 2]:
        raise RuntimeError("Adam PowerDown did not clean the command and lower GPIO 3.7")
    completion = dict(command_words=list(machine.words(adam.COMMAND, 4)),
                      gpio=dict(port=3, pin=7, level=machine.edges[0]), handler_return=status)
    result = dict(backend="isolated ARM workers, serialized RTOS, idle VIP and modeled controller registers",
                  adam_sha256=adam.APP_SHA256, parameter_sha256=adam_params.TRANSFER_SHA256,
                  command_words=list(adam_power_ack.POWER_DOWN), handler=machine.handler,
                  initialized=initialized, after=machine.states(), handler_return=status,
                  controller_state=machine.word(POWER_STATE), completion=completion)
    if wake:
        result["wake"] = machine.wake()
    result.update(services=dict(machine.calls), interrupts=dict(machine.interrupts),
                  timer_counts=machine.timers, vip_init_sha256=machine.packet,
                  cache_calls=machine.cache, register_writes=machine.transitions)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wake", action="store_true", help="Pulse GPIO 3.0 after PowerDown")
    print(json.dumps(replay(wake=parser.parse_args().wake), indent=2))
