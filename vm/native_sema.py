#!/usr/bin/env python3
"""Replay the first captured CP job through Adam up to the VIP run call.

Only the image processors' completion interrupts are modeled. No pixels
are transformed, no inference runs, and no reply goes back to QEMU.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import pack

if __package__:
    from . import adam_list, observe
    from .adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from .native_adam_network import AdamNetwork
    from .native_jnp import HIF_TASK, SCHEDULER
    from .native_xhd import CP_SHA256
    from .prepare import SLOTS
else:
    import adam_list
    import observe
    from adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from native_adam_network import AdamNetwork
    from native_jnp import HIF_TASK, SCHEDULER
    from native_xhd import CP_SHA256
    from prepare import SLOTS

RESIZE = 0x0300d000
CONVERT = 0x0300c000


class AtVipRun(Exception):
    """Stop the CPU before any execution status or tensor is supplied."""


class SegmentationNetwork(AdamNetwork):
    graph = 5
    input_shapes = ((320, 180, 3), (320, 180, 1))
    output_shapes = ((320, 180, 1),)

    def run_graph(self):
        raise AtVipRun


class SegmentationMachine(PowerMachine):
    def __init__(self, data):
        super().__init__(adam_params.parameters())
        self.stages = []
        self.cpu.mem_map(0x104d0000, 0x90000)
        self.cpu.mem_map(0x13000000, 0x4b0000)
        self.cpu.mem_map(0x0ff00000, 0x100000)
        self.cpu.mem_map(0x03002000, 0x2000)
        self.cpu.mem_write(adam_list.BASE, data)
        for entry in self.words(0x0fe93140, 15):
            self.call(entry)
        self.call(HIF_CONSTRUCTOR, HIF)
        self.call(self.word(self.word(SCHEDULER) + 8), SCHEDULER)

    def device_event(self):
        if self.packet is None:
            return super().device_event()
        # The firmware's own ISRs release the two independent event flags.
        if self.word(RESIZE + 0x30) & 1 and self.word(RESIZE + 8) & (1 << 20):
            irq, start, status, factor = 141, RESIZE + 0x30, RESIZE + 0x10, 1 << 20
            self.stages.append(dict(irq=irq, source=hex(self.word(RESIZE + 0x100)),
                                    dest=hex(self.word(RESIZE + 0x110)),
                                    input_pitch=self.word(RESIZE + 0x88),
                                    output_pitch=self.word(RESIZE + 0xb0)))
        elif self.word(CONVERT) & 1 and self.word(CONVERT + 0x14) & 1:
            irq, start, status, factor = 140, CONVERT, CONVERT + 0xc, 1
            size = self.word(CONVERT + 0x78)
            self.stages.append(dict(irq=irq, size=[size & 0xffff, size >> 16],
                                    sources=[hex(self.word(CONVERT + x)) for x in (0x48, 0x50, 0x58)],
                                    dests=[hex(self.word(CONVERT + x)) for x in (0x60, 0x68, 0x70)],
                                    mode=self.word(CONVERT + 0x7c)))
        else:
            raise RuntimeError("No unmasked Adam image operation at event wait")
        self.put(start, 0)
        self.put(status, factor)
        self.irq(irq)
        self.put(status, 0)

    def submit(self, command):
        self.call(0x0fe1de34)
        self.cpu.mem_write(HIF + 0x230, pack("<4I", 1, 2, 3, 1))
        self.cpu.mem_write(adam.COMMAND, pack("<4I", *command))
        self.queues[1].append(pack("<I", 0))
        self.run_until_blocked(HIF_TASK)
        completion = self.run_task(COMMAND_WORKER)
        raise RuntimeError(f"Adam returned status {completion[32]} before VIP run")


def replay(trace, data):
    observe.require_adam_command(trace)
    info = adam_list.decode(data, trace["adam_writes"][1:])
    if info != trace["adam_list"] or trace["firmware"]["cpapp-b.bin"] != CP_SHA256:
        raise ValueError("Expected the verified 4.00 CP list")
    slot = SLOTS[5]
    record, = (g for g in trace["requests"][0]["graphs"] if g["id"] == 5)
    with (adam.DEV / "nflasha15_unpacked" / adam.NAB.lstrip("/")).open("rb") as nab:
        nab.seek(slot["start"])
        graph = nab.read(slot["size"])
    if (record["address"] != adam.NB_BASE + slot["start"] or record["size"] != len(graph) or
            record["sha256"] != slot["sha256"] or sha256(graph).hexdigest() != slot["sha256"]):
        raise ValueError("Expected the stock graph 5 transfer")
    machine = SegmentationMachine(data)
    network = SegmentationNetwork(machine)
    network.load(graph)
    try:
        machine.submit(trace["commands"][2])
    except AtVipRun:
        pass
    inputs = {i: (int(b["address"], 16), b["bytes"]) for i, b in enumerate(info["inputs"])}
    output = info["output"]
    if (network.inputs != inputs or network.outputs != {0: (int(output["address"], 16), output["bytes"])}
            or [stage["irq"] for stage in machine.stages] != [141, 140, 140]
            or machine.stages[0]["source"] != info["source"]):
        raise ValueError("Native Adam bindings or preprocessing differ from the CP list")
    return dict(graph=network.graph, stages=machine.stages, inputs=info["inputs"], output=output,
                stopped_at="vip_run_network", pixel_processing=False, inference=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("descriptors", type=Path)
    options = parser.parse_args()
    print(json.dumps(replay(json.loads(options.report.read_text()), options.descriptors.read_bytes()), indent=2))
