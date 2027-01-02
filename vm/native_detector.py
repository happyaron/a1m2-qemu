#!/usr/bin/env python3
"""Replay the second Adam frame through stock slot 18 and optional JNP completion."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import pack
import tempfile

if __package__:
    from . import detector_jnp, detector_list as packet, native_adam_network as vip, native_scene
    from . import native_sema as sema
    from .native_jnp import JNP, JNP_IRQ, JNP_OUTPUT
else:
    import detector_jnp
    import detector_list as packet
    import native_adam_network as vip
    import native_scene
    import native_sema as sema
    from native_jnp import JNP, JNP_IRQ, JNP_OUTPUT

from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R3

CROP_WIDTH, CROP_HEIGHT = 32, 64
CROP_PIXELS = CROP_WIDTH * CROP_HEIGHT
CROP_RESULT = 64
CROP_HANDLE = vip.NETWORK_HANDLE + 0x20
DETECTOR_RESULT_BYTES = 0x900
# The CP's type 12 queue entry reads 0x7f4 bytes from the 0x900-byte
# allocation, then the classifier header and all eight score tensors.
# The first span includes native elapsed-time halfwords at +0x7e4..+0x7e9.
DETECTOR_READ_BYTES = 0x7f4


def resize_default_crop(frame):
    """Area average the observed top-left 64x128 window into 32x64 UYVY."""
    output = bytearray(2 * CROP_PIXELS)
    for y in range(CROP_HEIGHT):
        for pair in range(CROP_WIDTH // 2):
            source = 2560 * y + 8 * pair
            dest = 64 * y + 4 * pair
            # U/V average both input pairs. Each Y averages two input pixels.
            for i, (left, right) in enumerate(((0, 4), (1, 3), (2, 6), (5, 7))):
                left, right = source + left, source + right
                output[dest + i] = (frame[left] + frame[right] +
                                    frame[left + 1280] + frame[right + 1280] + 2) // 4
    return bytes(output)


class AtJnpStart(Exception):
    """The native driver is waiting for peak hardware. Do not supply a result."""


class DetectorMachine(native_scene.PlanarMachine):
    list_base = packet.BASE
    width, height = 416, 288
    scaled, rgb = 0x0ff80000, 0x0ff00000
    operations = 2 + 2 * len(packet.CLASSIFIERS)

    def device_event(self):
        if self.words(JNP + 0x14, 2) == (3, 1):
            if self.network.crop is None:
                raise AtJnpStart
            if self.interrupts[JNP_IRQ] or not self.word(JNP + 0x08) & 1:
                raise ValueError("Unexpected additional or masked detector JNP job")
            self.jnp = jnp_start(self, self.network)
            pitch = self.jnp["pitch"]
            source = self.word(JNP + 0xc8)
            primary = self.cpu.mem_read(source, pitch * self.jnp["planes"])
            routes = self.cpu.mem_read(JNP + 0x48, self.jnp["planes"])
            counts, words = detector_jnp.produce(primary, routes, self.jnp["threshold_bytes"])
            scratch = self.word(JNP_OUTPUT)
            self.cpu.mem_write(JNP + 0xa8, counts)
            if words:
                self.cpu.mem_write(scratch, pack(f"<{len(words)}I", *words))
            self.peak_words = words
            self.jnp.update(counts=list(counts[:self.jnp["planes"]]), peak_words=len(words))
            self.irq(JNP_IRQ)
            return
        super().device_event()

    def transfer(self):
        count = len(self.stages)
        if count <= 2:
            return super().transfer()
        index = (count - 3) // 2
        if index >= len(packet.CLASSIFIERS):
            raise ValueError("Unexpected additional detector crop")
        crop = packet.BASE + packet.CROPS + 0x84 + 0x24 * index
        red, green, blue, *window = self.words(crop, 9)
        if window != [0, 0, 0, 0, 0, 0x7f003f]:
            raise ValueError("Only the observed default detector crop is modeled")
        if self.stages[-1]["irq"] == 141:
            registers = tuple(self.word(sema.RESIZE + off)
                              for off in (0x100, 0x110, 0x80, 0x88, 0x9c, 0xa4, 0xb0, 0x168))
            expected = (self.source, self.scaled, 0x01680280, 1280, 0x3f001f, 0x3f001f, 64, 0x3f000000)
            if count % 2 != 1 or registers != expected:
                raise ValueError("Unexpected detector crop resize registers")
            frame = self.cpu.mem_read(self.source, packet.FRAME_BYTES)
            self.cpu.mem_write(self.scaled, resize_default_crop(frame))
            return
        registers = tuple(self.word(sema.CONVERT + off)
                          for off in (0x78, 0x7c, 0x40, 0x44, 0x48, 0x50, 0x58, 0x60, 0x68, 0x70))
        expected = (0x400020, 2, 64, 32, self.scaled, 0, 0, red, green, blue)
        if (count % 2 or registers != expected or (green, blue) != (red + CROP_PIXELS, red + 2 * CROP_PIXELS) or
                self.words(sema.CONVERT + 0x80, 6) !=
                (0x800, 0x08000c99, 0x3c423e81, 0x0ed80800, 0, 0x00808000) or
                self.words(sema.CONVERT + 0xa0, 5) != (0, 1, 1, 0, 0x00ffffff)):
            raise ValueError("Unexpected detector crop converter registers")
        scaled = self.cpu.mem_read(self.scaled, 2 * CROP_PIXELS)
        self.cpu.mem_write(red, sema.pixels.planar_rgb(scaled, CROP_PIXELS))


class CropNetwork(sema.AdamNetwork):
    graph = 14
    input_shapes = ((CROP_WIDTH, CROP_HEIGHT, 3, 1),)
    output_shapes = ((CROP_RESULT,),)

    def __init__(self, detector):
        # The detector installs and routes the VIP hooks for both handles.
        self.machine, self.cpu = detector.machine, detector.cpu
        self.inputs, self.outputs = {}, {}
        self.allocations = detector.allocations
        self.calls = []

    def run_graph(self):
        index = len(self.calls)
        if index >= len(packet.CLASSIFIERS):
            raise ValueError("Unexpected additional slot 14 dispatch")
        descriptor = packet.BASE + packet.CLASSIFIERS[index]
        source = self.machine.words(descriptor + 0x14, 2)
        output = self.machine.words(descriptor + 0x214, 2)
        if (self.inputs != {0: source} or self.outputs != {0: output} or
                source[1] != 3 * CROP_PIXELS or output[1] != CROP_RESULT):
            raise ValueError("Unexpected slot 14 bindings")
        image = bytes(self.cpu.mem_read(*source))
        (result,), overlaps = sema.sema_host.run_stock(
            self.machine.exe, self.graph, self.graph_bytes, (image,), (source[1],), (output[1],))
        if len(result) != CROP_RESULT:
            raise ValueError("Missing native crop classifier output")
        self.cpu.mem_write(output[0], result)
        self.calls.append(dict(input_sha256=sha256(image).hexdigest(), address=hex(output[0]),
                               sha256=sha256(result).hexdigest(), sram_overlap_warnings=overlaps))


class DetectorNetwork(sema.AdamNetwork):
    graph = 18
    input_shapes = ((416, 288, 3, 1),)
    output_shapes = tuple((52, 36, size // (52 * 36), 1) for size in packet.DETECTOR_OUTPUT_SIZES)

    def __init__(self, machine):
        super().__init__(machine)
        self.crop = None
        machine.network = self

    def load_crop(self, graph):
        self.crop = CropNetwork(self)
        self.crop.load(graph)

    def vip_service(self, cpu, address, size, data):
        if self.crop is not None:
            handle = cpu.reg_read(UC_ARM_REG_R0)
            if address == vip.VIP_ALLOCATE and handle == 0x48:
                # Adam retains slot 18's buffer objects while binding crops.
                start = vip.BUFFER_OBJECTS[0]
                count = len(vip.BUFFER_OBJECTS) + 2 * len(packet.CLASSIFIERS)
                buffer = next(pointer for pointer in range(start, start + count * handle, handle)
                              if pointer not in self.allocations)
                self.allocations.add(buffer)
                cpu.mem_write(buffer, bytes(handle))
                self.machine.put(cpu.reg_read(UC_ARM_REG_R1), buffer)
                cpu.reg_write(UC_ARM_REG_R0, 0)
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
                return
            if address == vip.VIP_CREATE and handle == self.crop.graph_address:
                out = cpu.reg_read(UC_ARM_REG_R3)
                self.crop.vip_service(cpu, address, size, data)
                self.machine.put(out, CROP_HANDLE)
                return
            if handle == CROP_HANDLE:
                cpu.reg_write(UC_ARM_REG_R0, vip.NETWORK_HANDLE)
                self.crop.vip_service(cpu, address, size, data)
                return
        super().vip_service(cpu, address, size, data)

    def run_graph(self):
        if (self.inputs != {0: (self.machine.rgb, 416 * 288 * 3)} or
                [op["irq"] for op in self.machine.stages] != [141, 140]):
            raise ValueError("Unexpected detector frame or image stages")
        for i, size in enumerate(packet.DETECTOR_OUTPUT_SIZES):
            binding = self.machine.words(packet.BASE + packet.DETECTOR + 0x214 + 8 * i, 2)
            if self.outputs[i] != binding or binding[1] != size:
                raise ValueError(f"Unexpected detector output binding {i}")

        image = bytes(self.cpu.mem_read(*self.inputs[0]))
        self.input_sha256 = sha256(image).hexdigest()
        tensors, self.overlaps = sema.sema_host.run_stock(
            self.machine.exe, self.graph, self.graph_bytes, (image,),
            (416 * 288 * 3,), packet.DETECTOR_OUTPUT_SIZES)
        self.tensors = tensors
        for i, tensor in enumerate(tensors):
            self.cpu.mem_write(self.outputs[i][0], tensor)


def jnp_start(machine, network):
    """Check which tensor bytes are present when Adam starts the JNP engine."""
    pitch = machine.word(JNP + 0xdc)
    grid = machine.word(JNP + 0x20)
    width, height = (grid & 127) + 1, (grid >> 8 & 127) + 1
    planes = 1 + (machine.word(JNP + 0x3c) >> 24 & 31)
    source = machine.word(JNP + 0xc8)
    secondary = machine.word(JNP + 0xd4)
    scratch = machine.word(JNP_OUTPUT)
    mode = machine.word(JNP + 0x1c)
    routes = bytes(machine.cpu.mem_read(JNP + 0x48, planes))
    # The three buffers are adjacent in device memory in this order.
    primary = b"".join(network.tensors[i] for i in (2, 11, 1))
    if ((width, height, pitch, planes, mode) != (52, 36, 1872, 20, 0x131000) or
            source != network.outputs[2][0] or secondary != network.outputs[5][0] or
            machine.word(JNP + 0xd8) != secondary + pitch or
            scratch != 0x0ffccc80 or tuple(route & 0x3f for route in routes) != tuple(range(planes)) or
            machine.cpu.mem_read(source, planes * pitch) != primary or
            machine.cpu.mem_read(secondary, 36 * pitch) != network.tensors[5]):
        raise ValueError("JNP inputs differ from the graph 18 tensors")
    thresholds = list(machine.cpu.mem_read(JNP + 0x28, 4))
    return dict(size=[width, height], planes=planes, pitch=pitch, source=hex(source),
                secondary=hex(secondary), scratch=hex(scratch), mode=hex(mode),
                source_sha256=sha256(primary).hexdigest(),
                secondary_sha256=sha256(network.tensors[5]).hexdigest(),
                threshold_bytes=thresholds, plane_thresholds=[thresholds[route >> 6] for route in routes],
                plane_maxima=[max(primary[i:i + pitch]) for i in range(0, len(primary), pitch)])


def collect_results(machine, network, result_path):
    if machine.interrupts[JNP_IRQ] != 1 or len(network.crop.calls) != len(packet.CLASSIFIERS):
        raise ValueError("Missing native detector IRQ or classifier operation")
    peak_output = machine.word(packet.BASE + 0x54c)
    counts = machine.jnp["counts"]
    if machine.cpu.mem_read(peak_output + 4, len(counts)) != bytes(counts):
        raise ValueError("Native JNP result differs from the device counts")
    offset = 0
    for index, count in enumerate(counts):
        if count:
            words = machine.words(peak_output + 0x1c + index * 0x80, count)
            if list(words) != machine.peak_words[offset:offset + count]:
                raise ValueError("Native JNP result differs from the modeled scratch")
        offset += count

    detector, classifier = machine.words(packet.BASE + 0x59c + 0x20, 2)
    if (detector, classifier) != (0x10553600, 0x10553f00):
        raise ValueError("Unexpected detector result addresses")
    sections = ((detector, DETECTOR_RESULT_BYTES), (classifier, 0x10 + len(packet.CLASSIFIERS) * CROP_RESULT))
    outputs = [bytes(machine.cpu.mem_read(address, size)) for address, size in sections]
    if result_path is not None:
        with os.fdopen(os.open(result_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(b"".join(outputs))
    reports = [dict(address=hex(address), bytes=size, sha256=sha256(output).hexdigest())
               for (address, size), output in zip(sections, outputs, strict=True)]
    return reports, outputs[0][:DETECTOR_READ_BYTES] + outputs[1]


def replay(trace, data, *, feed, exe, finish=False, result_path=None, reply=None):
    if (result_path is not None or reply is not None) and not finish:
        raise ValueError("A detector result requires continuation past the JNP wait")
    sema.observe.require_adam_command(trace)
    capture = packet.verify_capture(trace, data)
    frame = sema.sema_frame.find_frame(feed, capture["frame_sha256"])
    graph, digest = sema.stock_graph(trace, 18)
    crop_graph, crop_digest = sema.stock_graph(trace, 14)
    machine = DetectorMachine(data, exe, int(capture["source"], 16))
    machine.cpu.mem_write(machine.source, frame)
    network = DetectorNetwork(machine)
    network.load(graph)
    if finish:
        network.load_crop(crop_graph)
    try:
        ack = machine.submit(packet.COMMAND)
    except AtJnpStart:
        jnp = jnp_start(machine, network)
        ack = None
        if machine.edges or list(machine.words(sema.adam.COMMAND, 4)) != packet.COMMAND:
            raise ValueError("Unexpected Adam completion before the JNP wait")
    else:
        if not finish:
            raise RuntimeError("Expected a JNP wait before the detector list could finish")
        jnp = machine.jnp
    outputs = [dict(address=hex(network.outputs[i][0]), bytes=len(tensor),
                    sha256=sha256(tensor).hexdigest()) for i, tensor in enumerate(network.tensors)]
    report = dict(**capture, graph_sha256=digest.hex(), crop_graph_sha256=crop_digest.hex(),
                  stages=machine.stages, input_sha256=network.input_sha256, outputs=outputs,
                  executed_graphs=[18], sram_overlap_warnings=network.overlaps, jnp=jnp,
                  stopped_at="jnp_start", ack=ack)
    if ack is not None:
        results, readback = collect_results(machine, network, result_path)
        if reply is not None:
            sema.write_reply(reply, b"DETECT01", bytes.fromhex(capture["list_sha256"]), digest,
                             packet.COMMAND, ack, bytes.fromhex(capture["frame_sha256"]), readback)
        report.update(stopped_at="hif_completion", gpio_levels=machine.edges, results=results,
                      executed_graphs=[18] + [14] * len(network.crop.calls), classifiers=network.crop.calls,
                      readback_bytes=len(readback), readback_sha256=sha256(readback).hexdigest(),
                      approximation="3x3 peak neighborhoods, cell centers and area-averaged default crops")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("descriptors", type=Path)
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--finish", action="store_true", help="Model JNP and run native crop/classifier operations")
    parser.add_argument("--result", type=Path, help="New private file for the two CPU result buffers")
    parser.add_argument("--reply", type=Path, help="New private DETECT01 file for the exact CP readback spans")
    args = parser.parse_args()
    if (args.result or args.reply) and not args.finish:
        parser.error("--result and --reply require --finish")
    scratch = sema.adam.ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        result = replay(json.loads(args.report.read_text()), args.descriptors.read_bytes(),
                        feed=args.feed, exe=sema.sema_host.build_simulator(work),
                        finish=args.finish, result_path=args.result, reply=args.reply)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
