"""Run unchanged ILCE-1M2 4.00 compiled networks in the 6.4.14 simulator."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from . import rgb_host
    from .prepare import ROOT, SLOTS
else:
    import rgb_host
    from prepare import ROOT, SLOTS

SDK = Path(os.environ.get("TIM_VX_SEMA_SDK", ROOT / "references/TIM-VX-6.4.14/prebuilt-sdk/x86_64_linux")).resolve()
# This backend uses a version-specific exported simulator variable.
LIBRARIES = {
    "libEmulator.so": "79e30065f0bb22f1ef15f0b727f452bc5ec70c5ae5abcadc5e7df489ddd283e3",
    "libOpenVX.so.1": "aae84066127601a61f114ff98cdaad3635fbd9fc3319685d27c39c35fa36e615",
}
PIXELS = 320 * 180


def build_simulator(directory):
    for name, digest in LIBRARIES.items():
        if sha256((SDK / "lib" / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Expected the 6.4.14 simulator build in NOTICE.md for {name}")
    return rgb_host.compile_runner(directory, SDK, "-DVSIM_NBG_6414")


def simulate(exe, graph, image, prior):
    (mask,), _ = run_stock(exe, 5, graph, (image, prior), (3 * PIXELS, PIXELS), (PIXELS,))
    return mask


def simulate_scene(exe, graph, image):
    (scores,), _ = run_stock(exe, 4, graph, (image,), (224 * 224 * 3,), (13,))
    return scores


def run_stock(exe, slot, graph, inputs, lengths, output_sizes):
    if sha256(graph).hexdigest() != SLOTS[slot]["sha256"]:
        raise ValueError(f"Expected byte-identical stock slot {slot}")
    if tuple(map(len, inputs)) != lengths:
        raise ValueError(f"Incorrect slot {slot} input sizes")
    env = dict(LD_LIBRARY_PATH=str(SDK / "lib"), VIVANTE_SDK_DIR=str(SDK),
               VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
    with tempfile.TemporaryDirectory(dir=exe.parent) as directory:
        work = Path(directory)
        (work / "stock.nb").write_bytes(graph)
        names = []
        for index, tensor in enumerate(inputs):
            names.append(f"input_{index}.raw")
            (work / names[-1]).write_bytes(tensor)
        process = subprocess.run([exe, "stock.nb", *names], cwd=work, env=env,
                                 capture_output=True, timeout=300)
        overlaps = (process.stdout + process.stderr).count(b"Warning: SRAM overlap")
        for line in process.stderr.splitlines():
            if not line.startswith(b"Warning: SRAM overlap"):
                print(line.decode(errors="replace"), file=sys.stderr)
        process.check_returncode()
        if overlaps:
            print(f"Simulator reported {overlaps} SRAM overlap warnings for slot {slot}", file=sys.stderr)
        outputs = []
        for path, size in zip(sorted(work.glob("output_*.raw")), output_sizes, strict=True):
            result = path.read_bytes()
            if len(result) != size or result == b"\x5a" * size:
                raise ValueError(f"Missing or incomplete slot {slot} output {path.name}")
            outputs.append(result)
        return outputs, overlaps
