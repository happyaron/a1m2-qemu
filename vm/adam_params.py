"""Recover the Adam application parameter block from the ILCE-1M2 CP backup."""
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from .prepare import EMU
else:
    from prepare import EMU

BACKUP_ENTRY = "cp/fixtures/Backup-BB.bin"
BACKUP = EMU / "inputs/1m2-stock" / BACKUP_ENTRY
# QEMU hashes the full 0x0fe0a300..0x0fe0a700 buffer at boot 2.
TRANSFER_SHA256 = "fec90a82a2f8500dd03d557c3372cdb071a60931049b47a807ce66adb61decd4"


def parameters(path=BACKUP) -> bytes:
    """Read a CP backup or inputs.json manifest and return the bytes at 0x0fe0a500."""
    path = Path(path)
    if path.suffix == ".json":
        manifest = json.loads(path.read_text())
        data = (path.parent / BACKUP_ENTRY).read_bytes()
        if sha256(data).hexdigest() != manifest[BACKUP_ENTRY]:
            raise ValueError("CP backup differs from the VM input manifest")
    else:
        data = path.read_bytes()

    sys.path.insert(0, str(EMU / "third_party/prism-research"))
    try:
        from tools.research.a6700_cp_backup_overlay import adam_values
        records = adam_values(data)
    finally:
        sys.path.pop(0)

    ids = (0x02F10000, 0x02F10001, 0x02F10010, 0x02F10011, 0x02F10012)
    for resource_id in ids:
        if records[resource_id] is None:
            raise ValueError(f"Missing Adam parameter record {resource_id:#010x} in CP backup")

    app_config, app_power, loader_config, loader_power, loader_table = (
        records[resource_id] for resource_id in ids)
    # CP 0x152b3c and 0x152a88 construct these consecutive blocks.
    # The loader table's BK4 payload starts with a two-byte length.
    loader = loader_config + loader_power + loader_table[2:] + bytes(0xAC) + b"ADAM"
    app = app_config + app_power + bytes(0x1AC) + b"ADAM"
    if len(loader) != 0x200 or len(app) != 0x200 or sha256(loader + app).hexdigest() != TRANSFER_SHA256:
        raise ValueError("Adam parameter blocks differ from the captured 4.00 transfer")
    return app
