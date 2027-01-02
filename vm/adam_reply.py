#!/usr/bin/env python3
"""Generate a device reply for the paired VM using the captured Adam request."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import Struct
import tempfile

if __package__:
    from . import adam_power, native_adam
    from .native_adam_dispatch import dispatch
else:
    import adam_power
    import native_adam
    from native_adam_dispatch import dispatch

MAGIC = b"A1ADAM04"
FIXTURE = Struct("<8s32s32s32s4I4I4I32s4I4I4I")
UNWRITTEN = 0xA5A5A5A5


def select_capture(manifest):
    path = os.environ.get("A1M2_CAPTURE")
    if not path:
        raise ValueError("Set A1M2_CAPTURE to the absolute path of your --adam-capture report")
    trace = json.loads(Path(path).read_text())
    if (trace["input"]["nab"] != manifest["nab"] or
            trace["input"]["slot7"] != manifest["slot7"] or
            trace["input"]["custom"] != manifest["custom"] or
            trace["firmware"]["cpapp-b.bin"] != manifest["cp/cpapp-b.bin"]):
        raise ValueError("VM manifest differs from the Adam capture")
    return trace


def wake_ack(wake):
    """Use the actual mailbox the isolated GPIO worker cleaned before its rising edge."""
    if (wake["irq"] != 32 or wake["selector"] != 4 or wake["event"] != 3 or wake["mode"] != 1
            or wake["handler_return"] != 0 or wake["controller_state"] != 1
            or wake["after"] != [1] * 4 or wake["gpio_levels"] != [0, 1]
            or wake["cache"] != [0x0fe00050, 16, 1, 2] or wake["words"] != [0, 0, 1, 0]):
        raise ValueError("Unexpected Adam wake completion")
    return wake["words"]


def encode_reply(trace, result, power):
    raw = native_adam.reconstruct(trace)
    request, = trace["requests"]
    command = trace["commands"][0]
    nab_digest = trace["input"]["nab"]
    request_digest = sha256(raw).hexdigest()
    if (result["adam_sha256"] != native_adam.APP_SHA256 or
            result["nab_sha256"] != nab_digest or result["request_sha256"] != request_digest or
            result["imported"] != [graph["id"] for graph in request["graphs"]]):
        raise ValueError("Adam replay does not match this capture")
    status, detail, tail1, tail2 = result["result_words"]
    if (tail1, tail2) != (UNWRITTEN, UNWRITTEN) or status == UNWRITTEN or detail == UNWRITTEN:
        raise ValueError("Adam replay did not write the expected two-word reply")
    completion = result["completion"]
    ack = completion["command_words"]
    line = completion["gpio"]
    if (ack[:3] != command[:3] or (line["port"], line["pin"], line["toggle"]) != (3, 7, True)
            or completion["cache_calls"] != [[0x0fe00000, 16, 1, 2]]):
        raise ValueError("Unexpected Adam command completion")
    done = power["completion"]
    # Check both workers before giving the device either completion edge.
    if (power["adam_sha256"] != result["adam_sha256"] or power["command_words"] != [1, 0, 0, 0]
            or done["command_words"] != [1, 0, 0, 1] or power["handler_return"] != 0
            or done["handler_return"] != 0 or power["after"] != [6] * 4 or power["controller_state"] != 2
            or done["gpio"]["level"] != 0 or line["level"] != 1):
        raise ValueError("Unexpected Adam PowerDown completion")
    return FIXTURE.pack(MAGIC, bytes.fromhex(result["adam_sha256"]), bytes.fromhex(nab_digest),
                        bytes.fromhex(request_digest), *command, *ack, status, detail, 0, 0,
                        bytes.fromhex(power["parameter_sha256"]), *power["command_words"],
                        *done["command_words"], *wake_ack(power["wake"]))


def generate(manifest, output):
    trace = select_capture(json.loads(manifest.read_text()))
    decoded = dispatch(trace["commands"][0])
    if (decoded["event"], decoded["mode"], decoded["queue_flag"], decoded["handler"],
            decoded["parameter"], decoded["length"]) != (9, 0, 1, native_adam.ENTRY, native_adam.REQUEST, 0x280):
        raise ValueError("Captured command does not dispatch to the Adam network loader")
    with tempfile.TemporaryDirectory(prefix="adam-reply-", dir=output.parent) as work:
        reply = encode_reply(trace, native_adam.replay(trace, Path(work)), adam_power.replay(manifest, wake=True))
    with tempfile.TemporaryDirectory(prefix=".adam-reply-", dir=output.parent) as work:
        stage = Path(work) / output.name
        stage.write_bytes(reply)
        stage.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    generate(args.manifest, args.output)
