"""Build and run the optional RGB replay's host OpenVX helper."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TIM_VX = Path(os.environ.get("TIM_VX_SDK", ROOT / "references/TIM-VX/prebuilt-sdk/x86_64_linux")).resolve()
PARSER = TIM_VX.parents[1] / "src/tim/utils/nbg_parser/nbg_parser.c"
SDK = Path(os.environ.get("TIM_VX_RGB_SDK", ROOT / "references/TIM-VX-6.4.8/prebuilt-sdk/x86_64_linux")).resolve()


def build_simulator(directory):
    """Use the external TIM-VX checkout's parser without vendoring it."""
    if not PARSER.is_file() or not (SDK / "include/VX/vx_khr_nn.h").is_file():
        raise FileNotFoundError(
            "RGB replay needs an external TIM-VX checkout and x86-64 SDK. "
            "Set TIM_VX_SDK for the parser checkout and TIM_VX_RGB_SDK for the 6.4.8 runtime.")
    if "6.4.8" not in (SDK / "VERSION").read_text():
        raise ValueError("Use the 6.4.8 runtime for TIM_VX_RGB_SDK. See docs/rgb.md.")
    return compile_runner(directory, SDK)


def compile_runner(directory, sdk, *flags):
    program = Path(directory).resolve() / "run_sample"
    subprocess.run([
        *shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
        *flags, "-I", sdk / "include", "-I", TIM_VX.parents[1] / "include", "-L", sdk / "lib",
        f"-Wl,-rpath-link,{sdk}/lib", ROOT / "vm/run_sample.c", PARSER,
        "-lOpenVX", "-ldl", "-o", program,
    ], check=True)
    return program


def simulate_raw(exe, graph, channels, *, timeout=210):
    env = dict(os.environ, LD_LIBRARY_PATH=str(SDK / "lib"), VIVANTE_SDK_DIR=str(SDK),
               VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
    with tempfile.TemporaryDirectory(dir=exe.parent) as directory:
        work = Path(directory)
        (work / "selected.nb").write_bytes(graph)
        channels.tofile(work / "image.raw")
        subprocess.run([exe, "selected.nb", "image.raw"], cwd=work, env=env,
                       stdout=subprocess.PIPE, check=True, timeout=timeout)
        return [path.read_bytes() for path in sorted(work.glob("output_*.raw"))]
