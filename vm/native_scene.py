#!/usr/bin/env python3
"""Replay the captured ILCE-1M2 scene command with its matching Adam frame."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack_from
import tempfile

if __package__:
    from . import native_sema as sema, observe, sema_frame, sema_host
else:
    import native_sema as sema
    import observe
    import sema_frame
    import sema_host

LIST = 0x10496000
COMMAND = [0, LIST, 0x4d0, 0]
SCALED = 0x104964d0
RGB = 0x104bb0d0
RESULT = 0x104dfcd0
SIZE = 224
PIXELS = SIZE * SIZE
SCORES = 13
CAPACITY = 64


def box_weights(source, target):
    """Pixel overlaps in units of 1/target source pixels."""
    for pixel in range(target):
        left, right = pixel * source, (pixel + 1) * source
        yield tuple((sample, min(right, (sample + 1) * target) - max(left, sample * target))
                    for sample in range(left // target, (right + target - 1) // target))


def resize_uyvy(frame, width=SIZE, height=SIZE):
    """Approximate the programmed resize with area averages and half-up rounding."""
    if len(frame) != sema_frame.LEVEL0_BYTES:
        raise ValueError("Expected 640x360 packed UYVY")
    vertical = tuple(box_weights(360, height))

    def plane(width, output_width, step, offset):
        horizontal = tuple(box_weights(width, output_width))
        weight = width * 360
        return bytes(
            (sum(frame[1280 * sy + step * sx + offset] * wy * wx
                 for sy, wy in row for sx, wx in column) + weight // 2) // weight
            for row in vertical for column in horizontal
        )

    packed = bytearray(2 * width * height)
    packed[1::2] = plane(640, width, 2, 1)
    packed[::4] = plane(320, width // 2, 4, 0)
    packed[2::4] = plane(320, width // 2, 4, 2)
    return bytes(packed)


def planar_rgb(packed):
    return sema.pixels.planar_rgb(packed, PIXELS)


class PlanarMachine(sema.SegmentationMachine):
    """One packed YUV resize followed by the same Q11 planar converter."""

    def transfer(self):
        w, h = self.width, self.height
        scaled, rgb = self.scaled, self.rgb
        area = w * h
        limit = (h - 1) << 16 | (w - 1)
        if [op["irq"] for op in self.stages] == [141]:
            registers = tuple(self.word(sema.RESIZE + off)
                              for off in (0x100, 0x110, 0x80, 0x88, 0x9c, 0xa4, 0xb0))
            if registers != (self.source, scaled, 0x01680280, 1280, limit, limit, w * 2):
                raise ValueError("Unexpected planar resize registers")
            frame = self.cpu.mem_read(self.source, sema_frame.LEVEL0_BYTES)
            self.cpu.mem_write(scaled, resize_uyvy(frame, w, h))
            return

        registers = tuple(self.word(sema.CONVERT + off)
                          for off in (0x78, 0x7c, 0x40, 0x44, 0x48, 0x50, 0x58, 0x60, 0x68, 0x70))
        expected = (h << 16 | w, 2, w * 2, w, scaled, 0, 0, rgb, rgb + area, rgb + 2 * area)
        if ([op["irq"] for op in self.stages] != [141, 140] or registers != expected or
                self.words(sema.CONVERT + 0x80, 6) !=
                (0x800, 0x08000c99, 0x3c423e81, 0x0ed80800, 0, 0x00808000) or
                self.words(sema.CONVERT + 0xa0, 5) != (0, 1, 1, 0, 0x00ffffff)):
            raise ValueError("Unexpected planar converter registers")
        self.cpu.mem_write(rgb, sema.pixels.planar_rgb(self.cpu.mem_read(scaled, 2 * area), area))


class SceneMachine(PlanarMachine):
    list_base = LIST
    width = height = SIZE
    scaled, rgb = SCALED, RGB
    completion_level = 1
    operations = 2

    def __init__(self, data, exe, frame):
        source, = unpack_from("<I", data, 0x78)
        super().__init__(data, exe, source)
        self.cpu.mem_write(self.source, frame)


class SceneNetwork(sema.AdamNetwork):
    graph = 4
    input_shapes = ((224, 224, 3, 1),)
    output_shapes = ((13, 1),)

    def run_graph(self):
        if (self.inputs != {0: (RGB, 3 * PIXELS)} or self.outputs != {0: (RESULT, CAPACITY)} or
                [op["irq"] for op in self.machine.stages] != [141, 140]):
            raise ValueError("Unexpected scene graph bindings or preprocessing")
        image = bytes(self.cpu.mem_read(*self.inputs[0]))
        scores = sema_host.simulate_scene(self.machine.exe, self.graph_bytes, image)
        if len(scores) != SCORES:
            raise ValueError("Expected thirteen scene scores")
        self.input_sha256 = sha256(image).hexdigest()
        self.cpu.mem_write(RESULT, scores)


def verify_capture(trace, data, frame, *, new_frame=False):
    observe.require_adam_command(trace)
    list_sha = sha256(data).digest()
    frame_sha = sha256(frame).digest()
    writes = trace["adam_writes"]
    samples = trace["cp"]["samples"]
    if (trace["firmware"]["cpapp-b.bin"] != sema.CP_SHA256 or
            trace["commands"][3:4] != [COMMAND] or samples["adam_spi_cmd"][1:2] != [COMMAND] or
            samples["adam_spi_result"][1:2] != [0] or
            len(data) != COMMAND[2] or not any(
                (w["address"], w["bytes"], w["sha256"]) == (hex(LIST), len(data), list_sha.hex())
                for w in writes[8:])):
        raise ValueError("Scene list or command differs from the captured Adam transfer")
    source = int(trace["adam_frame"]["adam"], 16)
    if (len(frame) != sema_frame.LEVEL0_BYTES or
            unpack_from("<3I", data, 0x78) != (source,) * 3 or
            (writes[0]["address"], writes[0]["bytes"], writes[0]["sha256"]) !=
            (hex(source), len(frame), trace["adam_frame"]["sha256"]) or
            (not new_frame and trace["adam_frame"]["sha256"] != frame_sha.hex())):
        raise ValueError("Scene frame differs from the captured Adam transfer")
    return list_sha, frame_sha


def replay(trace, data, *, frame, exe, reply=None, new_frame=False):
    list_sha, frame_sha = verify_capture(trace, data, frame, new_frame=new_frame)
    graph, graph_sha = sema.stock_graph(trace, 4)
    machine = SceneMachine(data, exe, frame)
    network = SceneNetwork(machine)
    network.load(graph)
    ack = machine.submit(COMMAND)
    result = bytes(machine.cpu.mem_read(RESULT, CAPACITY))
    result_sha = sha256(result).digest()
    if reply is not None:
        sema.write_reply(reply, b"SCENE001", list_sha, graph_sha, COMMAND, ack, frame_sha, result)
    return dict(graph=network.graph, stages=machine.stages, graph_sha256=graph_sha.hex(),
                list_sha256=list_sha.hex(), frame_sha256=frame_sha.hex(),
                input_sha256=network.input_sha256, result_sha256=result_sha.hex(),
                scores=list(result[:SCORES]), output=dict(address=hex(RESULT), bytes=CAPACITY),
                ack=ack, gpio_levels=machine.edges, stopped_at="hif_completion",
                matches_capture=frame_sha.hex() == trace["adam_frame"]["sha256"],
                pixel_processing=True, inference=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("descriptors", type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--feed", type=Path, help="Find the captured frame in an RGB24 feed")
    source.add_argument("--frame", type=Path, help="Run the same list on one new RGB24 frame")
    parser.add_argument("--reply", type=Path, help="New private reply file for the paired VM")
    args = parser.parse_args()
    trace = json.loads(args.report.read_text())
    frame = (sema_frame.recorded_frame(args.feed, trace) if args.feed else
             sema_frame.level0(args.frame.read_bytes()))
    data = args.descriptors.read_bytes()
    scratch = sema.adam.ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        result = replay(trace, data, frame=frame, exe=sema_host.build_simulator(work),
                        reply=args.reply, new_frame=bool(args.frame))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
