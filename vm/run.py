#!/usr/bin/env python3
"""Boot the ILCE-1M2 AP in an isolated VM, with optional in-guest checks."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
EMU = ROOT / "references/a7iv-qemu"
QEMU = EMU / "third_party/qemu-11.1.4/build/qemu-system-aarch64"
MACHINE = ("sony-a7m4,crypt-window-wait=on,pcie-link-gen3=on,pcie-rtsta-w1c=on,"
           "gpio-model=on,pcie-ep=on,pciedma=on,dw-i2c=on,dwc3-gadget=on,"
           "dwc3-hwparams=hypothesis-drd,usb-phy-cr=on,sdio-host=on")
NAB = "/usr/data/ai_dict/default/default.nab"


def command(inputs, work, interactive):
    kemco = (inputs / "kemco.txt").read_bytes().replace(
        b"console=ttynull0", b"console=ttyAMA0,460800 earlycon=pl011,0xf1000000")
    (work / "kemco.emu.txt").write_bytes(kemco)
    cmd = [QEMU, "-M", MACHINE, "-smp", "4", "-m", "8G", "-nic", "none", "-no-reboot",
           "-display", "none", "-monitor", "none", "-serial", "mon:stdio" if interactive else "stdio",
           "-accel", "tcg,thread=multi", "-global", "cortex-a35-arm-cpu.x-cnt-no-bql=on",
           "-kernel", inputs / "vmlinux.bin", "-dtb", inputs / "cxd90057.dtb",
           "-drive", f"if=sd,index=0,format=raw,file={inputs}/emmc.img,snapshot=on"]
    for path, addr in ((work / "kemco.emu.txt", 0x400001000), (inputs / "initrd.img", 0x408000000),
                       (inputs / "av-cam.bin", 0x401000000), (inputs / "Backup.bin", 0x404000000)):
        cmd.extend(["-device", f"loader,file={path},addr={addr:#x},force-raw=on"])
    return cmd


def checks(manifest):
    yield "grep ' /usr ' /proc/mounts"
    yield f"/usr/bin/openssl dgst -sha256 {NAB}"
    for key in ("slot7", "slot8") if "sensor" in manifest else ("slot7",):
        slot = manifest[key]
        block = math.gcd(slot["offset"], slot["size"])
        yield (f"busybox dd if={NAB} bs={block} skip={slot['offset']//block} "
               f"count={slot['size']//block} 2>/dev/null | /usr/bin/openssl dgst -sha256")
    if "sensor" in manifest:
        yield "/usr/bin/openssl dgst -sha256 /setting/vmcam"


def verify(output, manifest):
    if not re.search(r"/dev/nflasha15 /usr ext2 ro[, ]", output):
        sys.exit("No read-only /usr mount reported")
    hashes = re.findall(r"= ([0-9a-f]{64})\s", output)
    expected = [manifest["nab"], manifest["slot7"]["sha256"]]
    if "sensor" in manifest:
        expected.extend([manifest["slot8"]["sha256"], manifest["sensor"]["vmcam"]])
    if hashes != expected or "VM_FAIL" in output:
        sys.exit(f"Guest hash failure. Received {hashes}")
    print(f"PASS   /usr mounted read-only, guest NAB SHA-256 {hashes[0]}")
    print(f"PASS   slot 7 {manifest['slot7']['kind']} SHA-256 {hashes[1]}")
    if "sensor" in manifest:
        print(f"PASS   slot 8 SHA-256 {hashes[2]} and guest replay client {hashes[3]}")


def test_guest(proc, log, manifest, timeout):
    deadline = time.monotonic() + timeout
    output = bytearray()
    ready = False
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        while time.monotonic() < deadline:
            if not sel.select(0.5):
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                sys.exit("VM stopped before the test completed")
            log.write(chunk)
            output.extend(chunk)
            if not ready and b"/ # " in output:
                ready = True
                # Split the sentinels so the echoed input cannot end a check.
                commands = ["echo VM'_BEGIN'"]
                commands.extend(f"{line} || echo VM'_FAIL'" for line in checks(manifest))
                commands.append("echo VM'_DONE'")
                proc.stdin.write(("\n".join(commands) + "\n").encode())
                proc.stdin.flush()
            if b"VM_DONE" in output:
                verify(output.decode("latin1").split("VM_BEGIN")[-1], manifest)
                return
    sys.exit("Timed out waiting for guest checks")


def check_session(manifest, args):
    """Read the dictionary in the running camera application session."""
    session = [ROOT / "vm/session.sh"]
    if args.custom:
        session.append("--custom")
    if args.adam:
        session.append("--adam")
    if "sensor" in manifest:
        session.append("--sensor")
    if args.trace:
        session.append("--trace")
    probe = " && ".join([
        *checks(manifest),
        "p=$(busybox pidof im.elf)",
        'grep -q "/usr/lib/libAiDictionary.so" /proc/$p/maps',
        'ps -L -p "$p" -o comm | grep -w AiDicController',
        "echo VM'_PAIRED'",
    ])
    output = subprocess.check_output([*session, "gsh", probe, "--wait", str(args.timeout)], text=True)
    if "VM_PAIRED" not in output:
        sys.exit("No completed dictionary check from im.elf. Check the session log.\n" + output)
    verify(output, manifest)
    print("PASS   im.elf mapped libAiDictionary.so and started AiDicController")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--custom", action="store_true")
    ap.add_argument("--adam", action="store_true", help="Select the paired Adam reply session")
    ap.add_argument("--trace", action="store_true", help="Select the paired session with probes")
    ap.add_argument("--sensor", action="store_true", help="Check the separate RGB replay inputs")
    ap.add_argument("--timeout", type=int, default=180)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--shell", action="store_true", help="Interactive diagnostic UART")
    mode.add_argument("--apps", action="store_true", help="Normal AP startup, without the CP")
    mode.add_argument("--paired", action="store_true", help="Check the existing AP/CP session")
    args = ap.parse_args()
    if (args.adam or args.trace) and not args.paired:
        ap.error("--adam and --trace select existing --paired sessions")
    os.umask(0o077)
    name = "1m2" if args.custom else "1m2-stock"
    if not (args.apps or args.paired):
        name += "-diag"
    if args.sensor:
        name += "-sensor"
    inputs = EMU / "inputs" / name
    if not (inputs / "inputs.json").is_file():
        ap.error(f"Missing {inputs}. Run vm/prepare.py with the matching profile first.")
    manifest = json.loads((inputs / "inputs.json").read_text())
    if not QEMU.is_file():
        ap.error("Missing patched QEMU. Run vm/build.sh first.")
    if args.paired:
        check_session(manifest, args)
        return
    (EMU / "runs").mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=EMU / "runs", prefix=name + "-"))
    print("Run directory", work, flush=True)
    os.environ["TMPDIR"] = str(work)
    with (work / "qemu.log").open("wb") as err:
        cmd = command(inputs, work, args.shell or args.apps)
        if args.shell or args.apps:
            sys.exit(subprocess.call(cmd, cwd=work, stderr=err))
        with (work / "uart0.log").open("wb", buffering=0) as log:
            proc = subprocess.Popen(cmd, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            try:
                test_guest(proc, log, manifest, args.timeout)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    main()
