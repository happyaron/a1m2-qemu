#!/usr/bin/env python3
"""Replay the second Adam frame through stock slot 18 up to the JNP start."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile

if __package__:
    from . import detector_list as packet, native_scene, native_sema as sema
    from .native_jnp import JNP, JNP_OUTPUT
else:
    import detector_list as packet
    import native_scene
    import native_sema as sema
    from native_jnp import JNP, JNP_OUTPUT


class AtJnpStart(Exception):
    """The native driver is waiting for peak hardware. Do not supply a result."""


class DetectorMachine(native_scene.PlanarMachine):
    list_base = packet.BASE
    width, height = 416, 288
    scaled, rgb = 0x0ff80000, 0x0ff00000

    def device_event(self):
        if self.words(JNP + 0x14, 2) == (3, 1):
            raise AtJnpStart
        super().device_event()


class DetectorNetwork(sema.AdamNetwork):
    graph = 18
    input_shapes = ((416, 288, 3, 1),)
    output_shapes = tuple((52, 36, size // (52 * 36), 1) for size in packet.DETECTOR_OUTPUT_SIZES)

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
    # The three buffers are adjacent in device memory in this order.
    primary = b"".join(network.tensors[i] for i in (2, 11, 1))
    if ((width, height, pitch, planes) != (52, 36, 1872, 20) or
            source != network.outputs[2][0] or secondary != network.outputs[5][0] or
            machine.word(JNP + 0xd8) != secondary + pitch or
            machine.cpu.mem_read(source, planes * pitch) != primary or
            machine.cpu.mem_read(secondary, 36 * pitch) != network.tensors[5]):
        raise ValueError("JNP inputs differ from the graph 18 tensors")
    return dict(size=[width, height], planes=planes, pitch=pitch, source=hex(source),
                secondary=hex(secondary), scratch=hex(machine.word(JNP_OUTPUT)),
                source_sha256=sha256(primary).hexdigest(), mode=hex(machine.word(JNP + 0x1c)),
                threshold_bytes=list(machine.cpu.mem_read(JNP + 0x28, 4)))


def replay(trace, data, *, feed, exe):
    sema.observe.require_adam_command(trace)
    capture = packet.verify_capture(trace, data)
    frame = sema.sema_frame.find_frame(feed, capture["frame_sha256"])
    graph, digest = sema.stock_graph(trace, 18)
    _, crop_digest = sema.stock_graph(trace, 14)
    machine = DetectorMachine(data, exe, int(capture["source"], 16))
    machine.cpu.mem_write(machine.source, frame)
    network = DetectorNetwork(machine)
    network.load(graph)
    try:
        machine.submit(packet.COMMAND)
    except AtJnpStart:
        jnp = jnp_start(machine, network)
    else:
        raise RuntimeError("Expected a JNP wait before the detector list could finish")
    if machine.edges or list(machine.words(sema.adam.COMMAND, 4)) != packet.COMMAND:
        raise ValueError("Unexpected Adam completion before the JNP wait")
    outputs = [dict(address=hex(network.outputs[i][0]), bytes=len(tensor),
                    sha256=sha256(tensor).hexdigest()) for i, tensor in enumerate(network.tensors)]
    return dict(**capture, graph_sha256=digest.hex(), crop_graph_sha256=crop_digest.hex(),
                stages=machine.stages, input_sha256=network.input_sha256, outputs=outputs,
                executed_graphs=[18], sram_overlap_warnings=network.overlaps, jnp=jnp,
                stopped_at="jnp_start", ack=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("descriptors", type=Path)
    parser.add_argument("--feed", required=True, type=Path)
    args = parser.parse_args()
    scratch = sema.adam.ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        result = replay(json.loads(args.report.read_text()), args.descriptors.read_bytes(),
                        feed=args.feed, exe=sema.sema_host.build_simulator(work))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
