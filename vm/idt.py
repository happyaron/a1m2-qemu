"""Resolve the α1 II image detector table from the CP settings and firmware."""
from pathlib import Path
import sys

if __package__:
    from .prepare import EMU, FW, sha256
else:
    from prepare import EMU, FW, sha256

IMAGE = FW / "0700_part_image/dev/nflasha3_unpacked/sabin/idt_cam.bin"
DIGEST = "e34ad35212d533b13b58ce8ebb1d65516541c280da8d48ef5add72d5d70b885f"


def preload(inputs, image=IMAGE):
    sys.path.insert(0, str(EMU / "third_party/prism-research"))
    try:
        from tools.research.a6700_cp_backup_overlay import locate_item
        data = (inputs / "cp/fixtures/Backup-BB.bin").read_bytes()
        address = int.from_bytes(locate_item(data, 0xfa, 0x7b)["payload"], "little")
    finally:
        sys.path.pop(0)
    # CP 0x32a1a0 maps the second window of 0xd88ba0 to local RAM.
    if address != 0x8_09139000 or sha256(image) != DIGEST:
        raise ValueError("Expected ILCE-1M2 4.00 IDT image and map B record 0xfa007b")
    return f"{address - 0x8_00000000:#x}={image}"


if __name__ == "__main__":
    print(preload(Path(sys.argv[1])))
