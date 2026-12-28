"""Send recorded RGB frames through a Sony Linux guest and the host Vivante simulator."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import selectors
import struct
import subprocess
import tempfile
import time

import numpy as np
from PIL import Image, ImageOps

from run import EMU, ROOT, command
from rgb_host import build_simulator, simulate_raw

RUNS = EMU / "runs"
SESSION = ROOT / "vm/session.sh"
PAGE = 4096
SIZE = (640, 480)
RGB = 640 * 480 * 3
EYE = 128 * 128 * 3
HEADER = struct.Struct("<4I")
REGION = struct.Struct("<8if9i")
LAST_PEAK = HEADER.size + 8 * REGION.size - 4
START, SLOT8, NEXT, SLOT7, FRAME, TENSOR, LOGITS, CROPS, MAPS, RESULT, STOP, DONE = range(1, 13)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def frames(args):
    if args.image:
        for path in args.image:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                yield path.name, ImageOps.pad(image, SIZE, color=(128, 128, 128))
        return
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", args.video.resolve(),
           "-vf", "scale=640:480:force_original_aspect_ratio=decrease,pad=640:480:(ow-iw)/2:(oh-ih)/2:gray",
           "-frames:v", str(args.frames), "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            while data := proc.stdout.read(RGB):
                yield args.video.name, Image.frombytes("RGB", SIZE, data)
            if proc.wait():
                raise RuntimeError("Video decoding failed")
        finally:
            if proc.poll() is None:
                proc.kill()


def read_console(proc, log, marker, timeout):
    deadline = time.monotonic() + timeout
    uart = bytearray()
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        while time.monotonic() < deadline:
            if not sel.select(.5):
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError(f"QEMU quit before {marker!r}")
            log.write(chunk)
            uart.extend(chunk)
            if marker in uart:
                return
    raise TimeoutError(f"Guest console did not produce {marker!r}")


@contextmanager
def guest(args, inputs, manifest, directory, ap):
    log = directory / "guest.log"
    if args.paired:
        cmd = [SESSION, *(["--custom"] if args.custom else []), "--sensor", "gsh",
               "/setting/vmcam", "--wait", "86400"]
        output = log
        options = dict(stderr=subprocess.STDOUT)
    else:
        cmd = command(inputs, ap, False)
        env = dict(os.environ, TMPDIR=str(ap), ILCE_VM_SENSOR=str(manifest["sensor"]["offset"]))
        output = directory / "qemu.log"
        options = dict(cwd=ap, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    with output.open("wb") as stream:
        options["stdout" if args.paired else "stderr"] = stream
        proc = subprocess.Popen(cmd, **options)
    with proc:
        try:
            if not args.paired:
                with log.open("wb") as uart:
                    read_console(proc, uart, b"/ # ", 90)
                    proc.stdin.write(b"/setting/vmcam\n")
                    proc.stdin.flush()
            yield proc
            if args.paired:
                if proc.wait(timeout=30) or b"VMCAM_OK" not in log.read_bytes():
                    raise RuntimeError(f"Guest replay failed, see {log}")
            else:
                with log.open("ab") as uart:
                    read_console(proc, uart, b"VMCAM_OK", 15)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


class Link:
    def __init__(self, bus):
        self.bus = bus
        self.frame = 0
        self.owner = None

    def send(self, state, data=b""):
        self.bus[PAGE:PAGE+len(data)] = data
        if state == MAPS:
            # The eight records cross a sector boundary. The guest overwrites
            # all eight, including unused zeros, with a final peak in [0,255].
            # Invalidate that word until the second sector reaches the host.
            struct.pack_into("<i", self.bus, LAST_PEAK, -1)
        struct.pack_into("<3I", self.bus, 4, len(data), 0, self.frame)
        struct.pack_into("<I", self.bus, 0, state)
        self.owner = state

    def receive(self, *states):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            state, length, count, frame = HEADER.unpack_from(self.bus)
            if state in states:
                if state == RESULT and count and self.bus[LAST_PEAK + 3]:
                    time.sleep(.01)
                    continue
                if frame != self.frame or length > len(self.bus)-PAGE or count > 8:
                    raise RuntimeError("Unexpected guest response header")
                return state, count, self.bus[PAGE:PAGE+length]
            if state != self.owner or self.proc.poll() is not None:
                raise RuntimeError(f"Replay stopped at message {state}, wanted {states}. Check guest.log")
            time.sleep(.01)
        raise TimeoutError(f"Guest did not respond to message {self.owner}")

    def graph(self, state, expected):
        _, _, data = self.receive(state)
        if len(data) != expected["size"] or digest(data) != expected["sha256"]:
            raise ValueError("Compiled guest graph differs from the prepared reference")
        print(f"Verified {len(data):,} graph bytes from guest    {digest(data)}", flush=True)
        return data

    def regions(self, count):
        for i in range(count):
            values = REGION.unpack_from(self.bus, HEADER.size + REGION.size*i)
            yield dict(box=values[:4], crop=values[4:8], score=values[8],
                       peaks=[values[j:j+3] for j in (9, 12, 15)])


def raster_bytes(image, side):
    width, height = image.size
    ratio = min(side / width, side / height)
    resized = (max(1, round(width * ratio)), max(1, round(height * ratio)))
    raster = Image.new("RGB", (side, side), (128, 128, 128))
    raster.paste(image.resize(resized, Image.Resampling.BILINEAR),
                 ((side - resized[0]) // 2, (side - resized[1]) // 2))
    return np.asarray(raster).transpose(2, 0, 1).tobytes()


def check_raster(image, side, tensor):
    if tensor != raster_bytes(image, side):
        raise ValueError(f"Guest {side}x{side} tensor differs from the source image")


def process(link, exe, graphs, image):
    def execute(graph, raw):
        return simulate_raw(exe, graph, np.frombuffer(raw, np.uint8), timeout=210)

    rgb = image.tobytes()
    link.send(FRAME, rgb)
    _, _, tensor = link.receive(TENSOR)
    check_raster(image, 320, tensor)
    body = execute(graphs[8], tensor)
    if len(body) != 21:
        raise ValueError("Unexpected body graph output binding count")
    if len(body[1]) != 48000 or len(body[8]) != 38400:
        raise ValueError("Unexpected slot 8 output layout")
    link.send(LOGITS, body[1] + body[8])
    state, count, payload = link.receive(CROPS, RESULT)
    crops, eyes = [], []
    if state == CROPS:
        if len(payload) != EYE*count:
            raise ValueError("Unexpected crop length")
        crops = [payload[i*EYE:(i+1)*EYE] for i in range(count)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            eyes = list(pool.map(lambda crop: execute(graphs[7], crop), crops))
        for raw in eyes:
            if len(raw) != 4:
                raise ValueError("Unexpected eye graph output binding count")
            if [len(item) for item in raw] != [3, 3072, 3, 3]:
                raise ValueError("Unexpected slot 7 output layout")
        link.send(MAPS, b"".join(raw[1] for raw in eyes))
        _, count, payload = link.receive(RESULT)
    if len(payload) != RGB or (count == 0 and payload != rgb):
        raise ValueError("Unexpected RGB return from guest")
    regions = list(link.regions(count))
    for region, crop, raw in zip(regions, crops, eyes, strict=True):
        check_raster(image.crop(region["crop"]), 128, crop)
        region.update(input_sha256=digest(crop), heatmap_sha256=digest(raw[1]),
                      outputs_sha256=digest(b"".join(raw)), head0=list(raw[0]), head3=list(raw[3]))
    return payload, dict(input_sha256=digest(rgb), tensor_sha256=digest(tensor),
                         body_heads_sha256=digest(body[1]+body[8]), regions=regions,
                         output_sha256=digest(payload))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--custom", action="store_true", help="Use inputs/1m2 instead of stock inputs")
    parser.add_argument("--paired", action="store_true", help="Use a running --sensor AP/CP session")
    parser.add_argument("--output", type=Path, help="New directory for images and results")
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--image", type=Path, nargs="+", help="One or more photos")
    sources.add_argument("--video", type=Path)
    sources.add_argument("--clear", action="store_true", help="Remove the paired session's replay plane")
    parser.add_argument("--frames", type=int, default=1, help="Maximum video frames to process")
    args = parser.parse_args()
    if args.frames < 1 or (args.clear and not args.paired):
        parser.error("Use a positive frame count and --paired with --clear")
    os.umask(0o077)
    name = "1m2" + ("" if args.custom else "-stock") + ("" if args.paired else "-diag") + "-sensor"
    inputs = EMU / "inputs" / name
    manifest = json.loads((inputs / "inputs.json").read_text())
    RUNS.mkdir(exist_ok=True)
    if args.paired:
        session = RUNS / ".sessions" / ("onecam.json" if args.custom else "onestockcam.json")
        if not session.exists():
            parser.error("Start the matching vm/session.sh --sensor session first")
        info = json.loads(session.read_text())
        if Path(info["inputs_dir"]) != inputs:
            raise ValueError("Paired session uses different inputs")
        ap = Path(info["run_dir"]) / "ap"
        if args.clear:
            (ap / "sensor.rgb").unlink(missing_ok=True)
            return
    if args.output:
        directory = args.output.resolve()
        directory.mkdir(parents=True)
    else:
        directory = Path(tempfile.mkdtemp(prefix="rgb-", dir=RUNS))
    print(f"Results in {directory}", flush=True)
    report = dict(guest=name, vmcam=manifest["sensor"]["vmcam"],
                  inference="host Vivante simulator", overlays="guest vmcam", size=SIZE,
                  detector="compiled slot 8",
                  slot8=manifest["slot8"], slot7=manifest["slot7"], frames=[])
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        exe = build_simulator(work)
        if not args.paired:
            ap = work
        with (ap / "sensor.bus").open("a+b") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            file.truncate(manifest["sensor"]["size"])
            with mmap.mmap(file.fileno(), 0) as bus:
                link = Link(bus)
                link.send(START)
                with guest(args, inputs, manifest, directory, ap) as proc:
                    link.proc = proc
                    try:
                        graphs = {8: link.graph(SLOT8, manifest["slot8"])}
                        link.send(NEXT)
                        graphs[7] = link.graph(SLOT7, manifest["slot7"])
                        for index, (source, image) in enumerate(frames(args), 1):
                            link.frame = index
                            rgb, result = process(link, exe, graphs, image)
                            if args.paired:
                                stage = ap / "sensor.next"
                                stage.write_bytes(rgb)
                                stage.replace(ap / "sensor.rgb")
                            filename = f"frame-{index:04}.png"
                            Image.frombytes("RGB", SIZE, rgb).save(directory / filename)
                            result.update(source=source, file=filename)
                            report["frames"].append(result)
                            (directory / "results.json").write_text(json.dumps(report, indent=2) + "\n")
                            print(f"{filename}   {len(result['regions'])} bird proposals   {source}", flush=True)
                        if not report["frames"]:
                            raise ValueError("No frames decoded")
                    except BaseException:
                        link.send(STOP)
                        raise
                    link.send(STOP)
                    link.receive(DONE)
                bus[:] = bytes(len(bus))


if __name__ == "__main__":
    main()
