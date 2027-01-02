#!/usr/bin/env python3
"""Assemble disposable Sony QEMU inputs from the local ILCE-1M2 4.00 files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EMU = ROOT / "references/a7iv-qemu"
FW = Path(os.environ.get("A1M2_FIRMWARE", ROOT / "private/firmware")).expanduser().resolve()
CUSTOM_USR = Path(os.environ.get("A1M2_USR", ROOT / "private/usr.img")).expanduser().resolve()
DEV = FW / "0700_part_image/dev"
NAB = "/data/ai_dict/default/default.nab"
AP_FILES = ("initrd.img", "vmlinux.bin", "av-cam.bin", "kemco.txt", "cxd90057.dtb")


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# Byte ranges in the ILCE-1M2 4.00 dictionary. No model data is bundled.
SLOTS = {
    4: dict(start=1_786_160, size=2_272_128,
            sha256="b9eb3cde08eeaa6319dbcdc1926639deab4994e5ef33e8a1ce9d5a0402aa396c"),
    5: dict(start=4_058_320, size=2_546_112,
            sha256="b83620bfbf0e695768043cc59be3aa4fcee034445e45e8925b681a1ae12fa1f6"),
    7: dict(start=9_179_216, size=1_808_960,
            sha256="42f735d7b31471fe811e6cfbf2e49104be59d1e0a3f17879175cab4dfd619ea4"),
    8: dict(start=10_988_208, size=3_978_368,
            sha256="28782d52ac73d7a537a2576bd8f9e4e6b5f7ccd23a420093e1a1a14b556d06f9"),
    14: dict(start=27_107_888, size=131_840,
             sha256="d2aaef4a2f9cfdab11e0590e9c4a73c28d8932357269a1d496ff667f055baf71"),
    18: dict(start=36_523_888, size=1_762_048,
             sha256="84a35252118fa92ed7a5e36e7f16d5f8b00f0ab6b901d5ba3d83cbc5a4a10e75"),
}
R6_SIZE = 1_620_288
R6_SHA256 = "6de2dfd907c6228443f2b59255887f3380f4ed81e2101aea629b8e7033b56ff2"
LOADER_SHA256 = "314d372d0d2b9883c3b9dc04b40389edb3100e6d5ef529633cc427c3d0cab72e"


def graph(nab, slot):
    entry = SLOTS[slot]
    with nab.open("rb") as f:
        f.seek(entry["start"])
        data = f.read(entry["size"])
    if len(data) != entry["size"] or not data.startswith(b"VPMN"):
        sys.exit(f"Expected the ILCE-1M2 4.00 slot {slot} graph")
    if hashlib.sha256(data).hexdigest() == entry["sha256"]:
        kind = "stock"
    elif (slot == 7 and hashlib.sha256(data[:R6_SIZE]).hexdigest() == R6_SHA256
          and not any(data[R6_SIZE:])):
        kind = "R6"
        data = data[:R6_SIZE]
    else:
        kind = "custom (full slot)"
    return dict(kind=kind, offset=entry["start"], size=len(data),
                sha256=hashlib.sha256(data).hexdigest())


def power_on(backup, bird):
    """Supply the boot event normally left in the AP RAM settings by the loader."""
    sys.path.insert(0, str(EMU / "third_party/prism-research"))
    from tools.research.a6700_cp_backup_overlay import locate_item
    data = bytearray(backup.read_bytes())
    item = locate_item(data, 0x51, 0x4a)
    if item["type"] != 128:
        sys.exit("Expected the 4.00 boot factor record in the default settings")
    # k_upm_setup_boot_factor in 4.00 upm.ko copies these ten words from
    # record offset 4. Use its initial .data values (0x7c through 0xa3).
    struct.pack_into("<10I", data, item["payload_offset"] + 4, 2, 1, 1, 0, 1, 0, 1, 0, 0, 0)
    if bird:
        # Recognition Target is an ordinary one-byte AP preference. The
        # adjacent 0x3a8 record is the separate memory-recall array.
        target = locate_item(data, 0x2cf, 0x3a7)
        if target["type"] != 1 or data[target["payload_offset"]] != 1:
            sys.exit("Expected the factory Human recognition preference")
        data[target["payload_offset"]] = 4
    return data


def prepare_cp(dev, dest, backup):
    """Supply the two ROM data tables used by the upstream CP runner."""
    cp = dest / "cp"
    fixtures = cp / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    src = dev / "nflasha8_unpacked"
    for name in ("cpapp-b.bin", "MIS.bin", "DmmCfg.bin", "loader_spi.bin"):
        shutil.copyfile(src / name, cp / name)
    shutil.copyfile(dev / "nflasha3_unpacked/bonobo.bin", cp / "bonobo.bin")
    tomco = (src / "tomco.txt").read_bytes()
    (cp / "tomco.console.txt").write_bytes(tomco.replace(b"console_enable=N", b"console_enable=Y"))
    if sha256(cp / "loader_spi.bin") != LOADER_SHA256:
        sys.exit("CP image does not match the upstream ROM fixture")
    rec = bytearray(0x180)
    for index, value in enumerate((0, 0xfe04cf20, 0xfe080000, 0xfe048800)):
        struct.pack_into("<I", rec, index * 0x40, value)
    (fixtures / "rec-table.bin").write_bytes(rec)
    (fixtures / "bksb.bin").write_bytes(struct.pack("<II", 0x42534b42, 0))

    # Map B here takes 0x17e3c8 bytes and won't fit in the A7 IV's 0x150000
    # slot. Use the page alignment documented in sony-a6700-cp.c.
    def span(data):
        if data[12:16] != b"BK4\0":
            sys.exit("Missing BK4 settings map")
        return (sum(struct.unpack_from("<II", data, 24)) + 4095) & ~4095

    data = backup.read_bytes()
    second = data[span(data):]
    (fixtures / "Backup-BB.bin").write_bytes(second.ljust(span(second), b"\xff") + second)
    # The CP probes the serial flash even when launched directly. Model a
    # blank 512 Mbit part so the controller can return its JEDEC ID.
    with (fixtures / "blank.img").open("wb") as nor:
        for _ in range(64):
            nor.write(b"\xff" * (1 << 20))


def diagnostics(stage, image):
    mode = stage / "dmode"
    mode.write_text("0\n")
    subprocess.run(["mmd", "-i", image, "::/mode"], check=True)
    subprocess.run(["mcopy", "-i", image, mode, "::/mode/"], check=True)


def install_sensor(stage, image, base, dev, hashes):
    """Build the guest client. Only the range occupied by frames.bin is shared."""
    vm = ROOT / "vm"
    lib = dev / "nflasha7_unpacked/lib"
    gcc = os.environ.get("AARCH64_CC", "aarch64-none-elf-gcc")
    body, eye = SLOTS[8], hashes["slot7"]
    if eye["kind"] not in ("R6", "stock"):
        sys.exit("Sensor replay requires the known R6 or stock slot 7 layout")
    hashes["slot8"] = graph(stage / "default.nab", 8)
    if hashes["slot8"]["kind"] != "stock":
        sys.exit("Sensor replay requires the stock slot 8 graph")
    client = stage / "vmcam"
    subprocess.run([gcc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding",
                    "-nostdlib", "-Wl,--dynamic-linker=/lib/ld-linux-aarch64.so.1", "-Wl,-e,_start",
                    f"-DBODY_OFFSET={body['start']}", f"-DBODY_SIZE={body['size']}",
                    f"-DEYE_OFFSET={eye['offset']}", f"-DEYE_SIZE={eye['size']}",
                    vm / "vmcam.c", vm / "raster.c", vm / "vision.c", lib / "libm-2.25.so",
                    lib / "libc-2.25.so", lib / "ld-2.25.so", "-o", client], check=True)
    mailbox = stage / "frames.bin"
    # A unique marker per 16 KiB FAT cluster makes fragmentation detectable.
    size = (4 << 20) + 4096
    data = b"".join(struct.pack("<16sI", b"VM RGB replay", i).ljust(16384, b"\0")
                    for i in range(257))[:size]
    mailbox.write_bytes(data)
    subprocess.run(["mcopy", "-i", image, client, mailbox, "::/"], check=True)
    offset = image.read_bytes().index(data)
    hashes["sensor"] = dict(offset=base + offset, size=size, vmcam=sha256(client))


def assemble(fw, usr, dest, diagnostic, sensor, custom, bird):
    dev = fw / "0700_part_image/dev"
    appli = fw / "0800_appli"
    conf = fw / "0300_partconf/partinf.conf"
    sys.path.insert(0, str(EMU / "upstream-a6700"))
    from build_emmc_image import parse_partinf
    layout = parse_partinf(conf)
    defaults = fw / "0110_backup"
    backup = defaults.joinpath(*(defaults / "MainDest.txt").read_text().splitlines())
    with tempfile.TemporaryDirectory(dir=dest) as work:
        stage = Path(work)
        nab = stage / "default.nab"
        subprocess.run(["debugfs", "-R", f"dump {NAB} default.nab", usr],
                       cwd=stage, check=True)
        hashes = {"usr": sha256(usr), "nab": sha256(nab), "slot7": graph(nab, 7),
                  "Backup.bin": sha256(backup),
                  "diagnostic": diagnostic, "custom": custom}
        if not custom and hashes["slot7"]["kind"] != "stock":
            sys.exit("Stock slot 7 digest mismatch. Check your 4.00 files or use --custom.")
        shutil.copyfile(backup, stage / "Backup.bin")
        for n in (3, 5, 7, 8, 15):
            (stage / f"nflasha{n}.bin").symlink_to(usr if n == 15 else dev / f"nflasha{n}")
        for n, label in ((1, "UPDATER"), (2, "SETTING"), (6, "JIRITSU"), (10, "TMP"),
                         (11, "LOG"), (12, "CERT"), (13, "UPDWORK"), (18, "LENS"),
                         (22, "AI"), (30, "LUT")):
            image = stage / f"nflasha{n}.bin"
            size_kib = layout[n - 1][1] // 2
            subprocess.run(["mkfs.fat", "--invariant", "-C", "-s", "32", "-n", label,
                            image, str(size_kib)], stdout=subprocess.DEVNULL, check=True)
            source = appli / label.lower()
            if source.is_dir():
                subprocess.run(["mcopy", "-s", "-i", image, *sorted(source.iterdir()), "::/"],
                               check=True)
            if n == 1:
                # Synthetic updater records using the 4.00 package model and region.
                (stage / "dat2").write_bytes(struct.pack("<I", 0x40030023))
                (stage / "dat3").write_bytes(bytes(4))
                subprocess.run(["mcopy", "-i", image, stage / "dat2", stage / "dat3", "::/"],
                               check=True)
            if n == 2:
                # Sony reads this settings file before it registers the Bluetooth
                # service. A new virtual camera has no remembered devices.
                (stage / "bt_conf.cnf").touch()
                (stage / "updater").mkdir()
                (stage / "updater/dat4").write_bytes(bytes.fromhex("0004"))
                subprocess.run(["mcopy", "-s", "-i", image, stage / "Backup.bin",
                                stage / "bt_conf.cnf", stage / "updater", "::/"], check=True)
                if diagnostic:
                    diagnostics(stage, image)
                if sensor:
                    install_sensor(stage, image, layout[n-1][0]*512, dev, hashes)
        disk = stage / "emmc.img"
        subprocess.run([sys.executable, EMU / "upstream-a6700/build_emmc_image.py",
                        conf, stage, disk, "2048"], check=True, stdout=subprocess.DEVNULL)
        with disk.open("rb") as f, usr.open("rb") as u:
            f.seek(layout[14][0] * 512)
            while chunk := u.read(2**20):
                if f.read(len(chunk)) != chunk:
                    sys.exit("Virtual /usr did not match the requested image")
        for name in AP_FILES:
            src = appli / "setting" if name.endswith((".txt", ".dtb")) else dev / "nflasha3_unpacked"
            shutil.copyfile(src / name, stage / name)
            hashes[name] = sha256(stage / name)
        files = [*AP_FILES, "Backup.bin", "emmc.img"]
        if not diagnostic:
            # Only the AP preload gets the power-on event. Keep the original
            # preset on the settings volume and in the CP fixture.
            hashes["setting/Backup.bin"] = hashes["Backup.bin"]
            (stage / "Backup.bin").write_bytes(power_on(backup, bird))
            if bird:
                hashes["recognition_target"] = "Bird"
            hashes["Backup.bin"] = sha256(stage / "Backup.bin")
            prepare_cp(dev, stage, backup)
            for path in sorted((stage / "cp").rglob("*")):
                if path.is_file():
                    name = str(path.relative_to(stage))
                    hashes[name] = sha256(path)
                    files.append(name)
        (stage / "inputs.json").write_text(json.dumps(hashes, indent=2) + "\n")
        for name in [*files, "inputs.json"]:
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).chmod(0o400)
            (stage / name).replace(dest / name)
    print(f"VM inputs in {dest}\n/usr SHA-256 {hashes['usr']}\nNAB SHA-256 {hashes['nab']}")
    print(f"Slot 7 {hashes['slot7']['kind']} SHA-256 {hashes['slot7']['sha256']}")


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["PATH"] += ":/usr/sbin"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostic", action="store_true", help="Boot the AP firmware shell only")
    parser.add_argument("--sensor", action="store_true", help="Build separate VM inputs for RGB replay")
    parser.add_argument("--custom", action="store_true", help="Use A1M2_USR or private/usr.img")
    parser.add_argument("--bird", action="store_true", help="Select Bird in a separate AP settings preload")
    args = parser.parse_args()
    if args.bird and args.diagnostic:
        parser.error("--bird requires the camera application")
    usr = CUSTOM_USR if args.custom else DEV / "nflasha15"
    if not (FW / "0300_partconf/partinf.conf").is_file():
        parser.error(f"Set A1M2_FIRMWARE to the unpacked 4.00 root (currently {FW})")
    if not usr.is_file():
        parser.error(f"Missing /usr image {usr}")
    if not (EMU / "upstream-a6700/build_emmc_image.py").is_file():
        parser.error("Missing upstream helpers. Run tools/bootstrap.sh first.")
    name = "1m2" if args.custom else "1m2-stock"
    if args.bird:
        name += "-bird"
    dest = EMU / "inputs" / (name + ("-diag" if args.diagnostic else "") + ("-sensor" if args.sensor else ""))
    dest.mkdir(parents=True, exist_ok=True)
    assemble(FW, usr, dest, args.diagnostic, args.sensor, args.custom, args.bird)
