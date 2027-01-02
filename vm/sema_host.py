"""Run the unchanged ILCE-1M2 4.00 segmentation graph in the 6.4.14 simulator."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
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
    if sha256(graph).hexdigest() != SLOTS[5]["sha256"]:
        raise ValueError("Expected byte-identical stock slot 5")
    if (len(image), len(prior)) != (3 * PIXELS, PIXELS):
        raise ValueError("Expected planar RGB and a 320x180 mask")
    env = dict(LD_LIBRARY_PATH=str(SDK / "lib"), VIVANTE_SDK_DIR=str(SDK),
               VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
    with tempfile.TemporaryDirectory(dir=exe.parent) as directory:
        work = Path(directory)
        (work / "stock.nb").write_bytes(graph)
        (work / "rgb.raw").write_bytes(image)
        (work / "mask.raw").write_bytes(prior)
        subprocess.run([exe, "stock.nb", "rgb.raw", "mask.raw"], cwd=work, env=env,
                       stdout=subprocess.PIPE, check=True, timeout=300)
        result = (work / "output_00.raw").read_bytes()
        if len(result) != PIXELS or result == b"\x5a" * PIXELS:
            raise ValueError("Missing or incomplete segmentation output")
        return result
