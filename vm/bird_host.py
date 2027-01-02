"""Replay the stock bird detector and eye graph on one local RGB24 feed frame."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
from struct import unpack_from
import subprocess
import tempfile

if __package__:
    from . import sema_host
    from .frame_source import FRAME_BYTES, SIZE
    from .prepare import DEV, NAB, ROOT, SLOTS
else:
    import sema_host
    from frame_source import FRAME_BYTES, SIZE
    from prepare import DEV, NAB, ROOT, SLOTS

INPUT_SIDES = {7: 128, 8: 320}
OUTPUT_SIZES = {
    7: (3, 3072, 3, 3),
    8: (6, 48000, 12000, 3000, 750, 270, 30,
        6, 38400, 9600, 2400, 600, 216, 24,
        6, 9600, 2400, 600, 150, 54, 6),
}
PLACEHOLDERS = {7: (2,), 8: (0, 7, 14)}
CAPACITY = 8


class Region(ctypes.Structure):
    _fields_ = [("box", ctypes.c_int * 4), ("crop", ctypes.c_int * 4),
                ("score", ctypes.c_float), ("peaks", (ctypes.c_int * 3) * 3)]


def build_vision(work):
    """Compile the RGB guest's rasterizer and proposal decoder for x86."""
    library = Path(work).resolve() / "vision.so"
    subprocess.run([
        *shlex.split(os.environ.get("CC", "cc")), "-std=c11", "-O2", "-Wall", "-Wextra",
        "-shared", "-fPIC", ROOT / "vm/raster.c", ROOT / "vm/vision.c", "-lm",
        "-o", library,
    ], check=True)
    vision = ctypes.CDLL(str(library))
    vision.raster.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
                             ctypes.POINTER(ctypes.c_int), ctypes.c_int, ctypes.c_void_p)
    vision.raster.restype = None
    vision.propose.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
                              ctypes.POINTER(Region), ctypes.c_int)
    vision.propose.restype = ctypes.c_int
    return vision


def raster(vision, frame, side, crop=(0, 0, *SIZE)):
    if len(frame) != FRAME_BYTES:
        raise ValueError("Expected one packed 640x480 RGB24 frame")
    if not (0 <= crop[0] < crop[2] <= SIZE[0] and 0 <= crop[1] < crop[3] <= SIZE[1]):
        raise ValueError("Crop lies outside the RGB frame")
    planar = ctypes.create_string_buffer(side * side * 3)
    vision.raster(frame, *SIZE, (ctypes.c_int * 4)(*crop), side, planar)
    return planar.raw


def proposals(vision, outputs):
    """Return the RGB guest's provisional crop geometry for stock slot 8 tensors."""
    classes, deltas = outputs[1], outputs[8]
    if (len(classes), len(deltas)) != (OUTPUT_SIZES[8][1], OUTPUT_SIZES[8][8]):
        raise ValueError("Unexpected slot 8 classification and regression sizes")
    regions = (Region * CAPACITY)()
    count = vision.propose(classes, deltas, *SIZE, regions, CAPACITY)
    return [{"box": list(r.box), "crop": list(r.crop), "score": r.score} for r in regions[:count]]


def stock_graph(dictionary, slot):
    with dictionary.open("rb") as source:
        entry = SLOTS[slot]
        source.seek(entry["start"])
        return source.read(entry["size"])


def read_outputs(work, slot):
    sizes = OUTPUT_SIZES[slot]
    files = sorted(work.glob("output_*.raw"))
    if [path.name for path in files] != [f"output_{i:02}.raw" for i in range(len(sizes))]:
        raise ValueError(f"Unexpected slot {slot} output bindings")
    outputs = [path.read_bytes() for path in files]
    for i, (tensor, size) in enumerate(zip(outputs, sizes, strict=True)):
        untouched = tensor == b"\x5a" * size
        if len(tensor) != size or untouched != (i in PLACEHOLDERS[slot]):
            raise ValueError(f"Unexpected slot {slot} output at binding {i}")
    return outputs


def execute(exe, slot, graph, planar):
    """Execute an original slot 7 or 8 NBG through the pinned 6.4.14 runner."""
    if sha256(graph).hexdigest() != SLOTS[slot]["sha256"]:
        raise ValueError(f"Expected byte-identical stock slot {slot}")
    if len(planar) != INPUT_SIDES[slot] ** 2 * 3:
        raise ValueError(f"Unexpected slot {slot} planar RGB size")
    sdk = sema_host.SDK
    env = dict(LD_LIBRARY_PATH=str(sdk / "lib"), VIVANTE_SDK_DIR=str(sdk),
               VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
    exe = Path(exe).resolve()
    with tempfile.TemporaryDirectory(dir=exe.parent) as directory:
        work = Path(directory)
        (work / "stock.nb").write_bytes(graph)
        (work / "input.raw").write_bytes(planar)
        process = subprocess.run([exe, "stock.nb", "input.raw"], cwd=work,
                                 env=env, capture_output=True, timeout=300)
        if process.returncode:
            raise RuntimeError(f"Slot {slot} simulator exited with {process.returncode}\n"
                               + (process.stdout + process.stderr).decode(errors="replace"))
        overlaps = (process.stdout + process.stderr).count(b"Warning: SRAM overlap")
        return read_outputs(work, slot), overlaps


def handoff(regions, crops, graph, run_eye):
    """Send the crop geometry and tensors through the existing native XED fixture."""
    if __package__:
        from .native_adam_network import AdamEyeNetwork
        from .native_eye_job import EyeJob
        from .native_jnp import EyeMachine
    else:
        from native_adam_network import AdamEyeNetwork
        from native_eye_job import EyeJob
        from native_jnp import EyeMachine

    geometry = [((x0 + x1) // 2, (y0 + y1) // 2, x1 - x0, y1 - y0, 0)
                for x0, y0, x1, y1 in (region["crop"] for region in regions)]
    job = EyeJob(geometry, SIZE)
    machine = EyeMachine(job)

    def execute_eye(slot, pixels):
        outputs = list(run_eye(slot, pixels))
        # An unwritten simulator binding must preserve the Adam buffer's bytes.
        for i in PLACEHOLDERS[slot]:
            address, _ = network.outputs[i]
            outputs[i] = bytes(machine.cpu.mem_read(address, OUTPUT_SIZES[slot][i]))
        return outputs

    network = AdamEyeNetwork(machine, execute_eye)
    network.load(graph)
    for binding, crop in zip(job.graphs, crops, strict=True):
        address, capacity = unpack_from("<II", binding, 0x14)
        if len(crop) != capacity:
            raise ValueError("Crop bytes do not match the native XED input binding")
        machine.cpu.mem_write(address, crop)
    # The existing XED fixture models the JNP and receives pre-rasterized crops.
    # The Adam scheduler selects the graph, binds it and packs the CP result.
    result = machine.dispatch(job.schedule[len(crops):])
    return dict(network_calls=network.graph_calls, jnp=machine.jnp,
                scheduler_status=machine.status, hif_mailbox=machine.mailbox,
                completion_edges=machine.edges, result_sha256=sha256(result).hexdigest(),
                cp_results=machine.consume(result))


def save_outputs(work, slot, outputs):
    reports = []
    for index, tensor in enumerate(outputs):
        (work / f"output_{index:02}.raw").write_bytes(tensor)
        reports.append(dict(size=len(tensor), sha256=sha256(tensor).hexdigest(),
                            graph_written=index not in PLACEHOLDERS[slot]))
    return reports


def replay(frame, dictionary, work):
    with tempfile.TemporaryDirectory(dir=work) as directory:
        vision = build_vision(directory)
        exe = sema_host.build_simulator(directory)
        image = raster(vision, frame, INPUT_SIDES[8])
        graph = stock_graph(dictionary, 8)
        outputs, overlaps = execute(exe, 8, graph, image)
        body = work / "slot8"
        body.mkdir()
        (body / "input.raw").write_bytes(image)
        regions = proposals(vision, outputs)
        report = dict(frame_size=SIZE, frame_sha256=sha256(frame).hexdigest(),
                      proposal_decoder="RGB guest vision.c",
                      slot8=dict(graph_sha256=sha256(graph).hexdigest(),
                                 input_sha256=sha256(image).hexdigest(),
                                 outputs=save_outputs(body, 8, outputs),
                                 sram_overlap_warnings=overlaps),
                      regions=regions)
        if regions:
            eye_graph = stock_graph(dictionary, 7)
            crops = [raster(vision, frame, INPUT_SIDES[7], region["crop"]) for region in regions]
            eyes = []

            def run_eye(slot, pixels):
                index = len(eyes)
                if slot != 7 or pixels != crops[index]:
                    raise ValueError("Native XED selected an unexpected slot or crop")
                result, warnings = execute(exe, slot, eye_graph, pixels)
                eye = work / f"slot7-{index:02}"
                eye.mkdir()
                (eye / "input.raw").write_bytes(pixels)
                eyes.append(dict(input_sha256=sha256(pixels).hexdigest(),
                                 outputs=save_outputs(eye, slot, result),
                                 sram_overlap_warnings=warnings))
                return result

            native = handoff(regions, crops, eye_graph, run_eye)
            if [entry["outputs"][1]["sha256"] for entry in eyes] != native["jnp"]["heatmaps"]:
                raise ValueError("The JNP did not receive the slot 7 heatmaps")
            report["slot7"] = dict(graph_sha256=sha256(eye_graph).hexdigest(),
                                   crops=eyes, native=native)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frame", type=Path, help="One packed 640x480 RGB24 frame")
    parser.add_argument("output", type=Path, help="New private directory for tensors and report")
    parser.add_argument("--dictionary", type=Path,
                        default=DEV / "nflasha15_unpacked" / NAB.lstrip("/"))
    args = parser.parse_args()
    os.umask(0o077)
    args.output.mkdir(parents=True)
    result = replay(args.frame.read_bytes(), args.dictionary, args.output)
    (args.output / "report.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
