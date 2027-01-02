#!/usr/bin/env python3
"""Replay the first captured segmentation command through the stock Adam workers.

By default stop at VIP submission. Supply a frame to execute graph 5 on the
host and let the native worker produce the completion for that exact input.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import pack
import tempfile

if __package__:
    from . import adam_list, observe, sema_frame, sema_host, sema_pixels as pixels
    from .adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from .native_adam_network import AdamNetwork
    from .native_jnp import HIF_TASK, SCHEDULER
    from .native_xhd import CP_SHA256
    from .prepare import SLOTS
else:
    import adam_list
    import observe
    import sema_frame
    import sema_host
    import sema_pixels as pixels
    from adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from native_adam_network import AdamNetwork
    from native_jnp import HIF_TASK, SCHEDULER
    from native_xhd import CP_SHA256
    from prepare import SLOTS

RESIZE = 0x0300d000
CONVERT = 0x0300c000
RGB, MASK = 0x104e0440, 0x1050a740
SCALED, GRAY, RESULT = 0x1051a340, 0x1051b540, 0x10518840
COMPACT = 64 * 36
N = pixels.PIXELS


def gray_uyvy(labels):
    # Mode 1 reads three identical planes. Model neutral chroma and unity
    # luma for these grayscale labels, also after the compact resize.
    packed = bytearray(len(labels) * 2)
    packed[::2] = b"\x80" * len(labels)
    packed[1::2] = labels
    return bytes(packed)


class AtVipRun(Exception):
    """Stop the CPU before any execution status or tensor is supplied."""


class SegmentationNetwork(AdamNetwork):
    graph = 5
    input_shapes = ((320, 180, 3), (320, 180, 1))
    output_shapes = ((320, 180, 1),)

    def run_graph(self):
        if self.inputs != {0: (RGB, 3 * N), 1: (MASK, N)} or self.outputs != {0: (MASK, N)}:
            raise ValueError("Unexpected segmentation buffers or mask alias")
        if self.machine.exe is None:
            raise AtVipRun
        if len(self.machine.stages) != 3:
            raise ValueError("Expected all three preprocessing operations before VIP")
        image, prior = (bytes(self.cpu.mem_read(*self.inputs[i])) for i in range(2))
        self.input_hashes = [sha256(arg).hexdigest() for arg in (image, prior)]
        self.mask = sema_host.simulate(self.machine.exe, self.graph_bytes, image, prior)
        self.cpu.mem_write(self.outputs[0][0], self.mask)


class SegmentationMachine(PowerMachine):
    list_base = adam_list.BASE
    completion_level = 0
    operations = 6

    def __init__(self, data, exe, source):
        super().__init__(adam_params.parameters())
        self.stages = []
        self.exe = exe
        self.source = source
        self.cpu.mem_map(0x10496000, 0x10560000 - 0x10496000)
        self.cpu.mem_map(0x13000000, 0x4b0000)
        self.cpu.mem_map(0x0ff00000, 0x100000)
        self.cpu.mem_map(0x03002000, 0x2000)
        self.cpu.mem_write(self.list_base, data)
        for entry in self.words(0x0fe93140, 15):
            self.call(entry)
        self.call(HIF_CONSTRUCTOR, HIF)
        self.call(self.word(self.word(SCHEDULER) + 8), SCHEDULER)

    def transfer(self):
        # Support just the observed list. Check each DMA layout before
        # writing its destination and letting the native IRQ handler run.
        stage = len(self.stages)
        if stage in (1, 5):
            registers = tuple(self.word(RESIZE + off)
                              for off in (0x100, 0x110, 0x80, 0x88, 0x9c, 0xa4, 0xb0))
            expected = ((self.source, SCALED, 0x1680280, 1280, 0xb3013f, 0xb3013f, 640) if stage == 1 else
                        (GRAY, SCALED, 0xb40140, 640, 0x23003f, 0x23003f, 128))
            if self.stages[-1]["irq"] != 141 or registers != expected:
                raise ValueError("Unsupported segmentation resize")
            if stage == 1:
                data = pixels.resize_uyvy(self.cpu.mem_read(self.source, 640 * 360 * 2))
            else:
                labels = self.cpu.mem_read(GRAY, 2 * N)[1::2]
                data = gray_uyvy(pixels.compact_mask(labels))
            self.cpu.mem_write(SCALED, data)
            return

        sources = tuple(self.word(CONVERT + off) for off in (0x48, 0x50, 0x58))
        dests = tuple(self.word(CONVERT + off) for off in (0x60, 0x68, 0x70))
        rgb = (RGB, RGB + N, RGB + 2 * N)
        layout = {
            2: (2, 0xb40140, (SCALED, 0, 0), rgb),
            3: (3, 0x3c0140, rgb, (MASK, MASK + N // 3, MASK + 2 * N // 3)),
            4: (1, 0xb40140, (MASK,) * 3, (GRAY,)),
            6: (2, 0x240040, (SCALED, 0, 0), (RESULT, RESULT + COMPACT, RESULT + 2 * COMPACT)),
        }
        mode = self.word(CONVERT + 0x7c)
        if (self.stages[-1]["irq"] != 140 or
                layout.get(stage) != (mode, self.word(CONVERT + 0x78), sources, dests[:1] if mode == 1 else dests)):
            raise ValueError("Unsupported segmentation converter")
        if stage == 2:
            data = pixels.planar_rgb(self.cpu.mem_read(SCALED, N * 2))
        elif stage == 3:
            if self.words(CONVERT + 0x9c, 2) != (0, 1):
                raise ValueError("Unexpected initial mask fill")
            data = pixels.first_mask()
        elif stage == 4:
            data = gray_uyvy(self.cpu.mem_read(MASK, N))
        else:
            data = bytes(self.cpu.mem_read(SCALED, 2 * COMPACT)[1::2]) * 3
        self.cpu.mem_write(dests[0], data)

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
        if self.exe is not None:
            self.transfer()
        self.put(start, 0)
        self.put(status, factor)
        self.irq(irq)
        self.put(status, 0)

    def submit(self, command):
        self.call(0x0fe1de34)
        # The first command starts high after wake. Each completion toggles P17.0.
        self.gpio[0x410] = (1 - self.completion_level) << 7
        self.cpu.mem_write(HIF + 0x230, pack("<4I", 1, 2, 3, 1))
        self.cpu.mem_write(adam.COMMAND, pack("<4I", *command))
        self.queues[1].append(pack("<I", 0))
        self.run_until_blocked(HIF_TASK)
        completion = self.run_task(COMMAND_WORKER)
        if completion[32]:
            raise RuntimeError(f"Adam worker returned status {completion[32]}")
        self.queues[1].append(completion)
        self.run_until_blocked(HIF_TASK)
        ack = list(self.words(adam.COMMAND, 4))
        if (ack != [*command[:3], 1] or self.edges != [self.completion_level] or
                self.cache[-1] != [adam.COMMAND, 16, 1, 2] or len(self.stages) != self.operations):
            raise ValueError("Missing Adam image operation, mailbox clean or GPIO edge")
        return ack


def stock_graph(trace, index):
    slot = SLOTS[index]
    record, = (g for g in trace["requests"][0]["graphs"] if g["id"] == index)
    with (adam.DEV / "nflasha15_unpacked" / adam.NAB.lstrip("/")).open("rb") as nab:
        nab.seek(slot["start"])
        graph = nab.read(slot["size"])
    if (record["address"] != adam.NB_BASE + slot["start"] or record["size"] != len(graph) or
            record["sha256"] != slot["sha256"] or sha256(graph).hexdigest() != slot["sha256"]):
        raise ValueError(f"Expected the stock graph {index} transfer")
    return graph, bytes.fromhex(record["sha256"])


def write_reply(path, magic, list_sha, graph_sha, command, ack, frame_sha, result):
    header = pack("<8s32s32s4I4I32s32s", magic, list_sha, graph_sha, *command, *ack,
                  frame_sha, sha256(result).digest())
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(header + result)


def replay(trace, data, *, frame=None, exe=None, reply=None):
    observe.require_adam_command(trace)
    info = adam_list.decode(data, trace["adam_writes"][1:])
    if info != trace["adam_list"] or trace["firmware"]["cpapp-b.bin"] != CP_SHA256:
        raise ValueError("Expected the verified 4.00 CP list")
    graph, graph_sha = stock_graph(trace, 5)
    machine = SegmentationMachine(data, exe, int(info["source"], 16))
    if exe is not None:
        if len(frame) != sema_frame.LEVEL0_BYTES or int(info["result"], 16) != RESULT:
            raise ValueError("Unexpected frame or compact result layout")
        machine.cpu.mem_write(machine.source, frame)
    network = SegmentationNetwork(machine)
    network.load(graph)
    try:
        ack = machine.submit(trace["commands"][2])
    except AtVipRun:
        ack = None
    inputs = {i: (int(b["address"], 16), b["bytes"]) for i, b in enumerate(info["inputs"])}
    output = info["output"]
    if (network.inputs != inputs or network.outputs != {0: (int(output["address"], 16), output["bytes"])}
            or [stage["irq"] for stage in machine.stages[:3]] != [141, 140, 140]
            or machine.stages[0]["source"] != info["source"]):
        raise ValueError("Native Adam bindings or preprocessing differ from the CP list")
    report = dict(graph=network.graph, stages=machine.stages, inputs=info["inputs"], output=output,
                  graph_sha256=graph_sha.hex(), list_sha256=sha256(data).hexdigest(),
                  pixel_processing=exe is not None, inference=ack is not None)
    if ack is None:
        return dict(report, stopped_at="vip_run_network")
    compact = bytes(machine.cpu.mem_read(RESULT, COMPACT))
    frame_sha = sha256(frame).digest()
    result_sha = sha256(compact).digest()
    if reply:
        write_reply(reply, b"SEMA0001", sha256(data).digest(), graph_sha, trace["commands"][2],
                    ack, frame_sha, compact)
    return dict(report, stopped_at="hif_completion", frame_sha256=frame_sha.hex(),
                matches_capture=frame_sha.hex() == trace["adam_writes"][0]["sha256"],
                input_sha256=network.input_hashes, mask_sha256=sha256(network.mask).hexdigest(),
                mask_nonzero=N - network.mask.count(0), result_sha256=result_sha.hex(),
                result_nonzero=COMPACT - compact.count(0), ack=ack, gpio_levels=machine.edges)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("descriptors", type=Path)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--feed", type=Path, help="Find the captured frame in an RGB24 feed")
    sources.add_argument("--frame", type=Path, help="Reuse the list with one new 640x480 RGB24 frame")
    parser.add_argument("--reply", type=Path, help="New private reply file for the paired VM")
    args = parser.parse_args()
    trace = json.loads(args.report.read_text())
    data = args.descriptors.read_bytes()
    if args.feed or args.frame:
        frame = (sema_frame.recorded_frame(args.feed, trace) if args.feed else
                 sema_frame.level0(args.frame.read_bytes()))
        scratch = adam.ROOT / ".tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as work:
            result = replay(trace, data, frame=frame, exe=sema_host.build_simulator(work), reply=args.reply)
    elif args.reply:
        parser.error("--reply requires --feed or --frame")
    else:
        result = replay(trace, data)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
