#!/usr/bin/env python3
"""Replay measured guest crops through the 4.00 eye scheduler, JNP driver and CP reader."""
import argparse
import json
from pathlib import Path
from struct import unpack_from
import tempfile

import numpy as np
from PIL import Image, ImageOps

from native_adam import APP_SHA256, capture_inputs
from native_adam_network import AdamEyeNetwork
from native_eye_job import EyeJob, TUNING_SHA256
from native_eye_selection import POST_TUNING_SHA256
from native_jnp import EyeMachine
from native_xhd import CP_SHA256
from prepare import EMU
from observe import require_power_down
from sensor import build_simulator, digest, raster_bytes, simulate_raw



def run_eye(regions, frame_size, crops, graph, execute):
    job = EyeJob(regions, frame_size)
    machine = EyeMachine(job)
    network = AdamEyeNetwork(machine, execute)
    network.load(graph)
    # Bypass the image processor only. Each input is the exact guest tensor.
    for raw, crop in zip(job.graphs, crops, strict=True):
        address, capacity = unpack_from("<II", raw, 0x14)
        if capacity != len(crop):
            raise ValueError("CP crop binding differs from guest tensor")
        machine.cpu.mem_write(address, crop)
    schedule = job.schedule[len(crops):]
    result = machine.dispatch(schedule)
    if len(network.graph_calls) != len(crops):
        raise ValueError("Adam did not execute one network per crop")
    return dict(selector=job.selector, schedule=schedule, parameters_sha256=digest(job.parameters),
                network_calls=network.graph_calls, jnp=machine.jnp,
                result_bytes=len(result), result_sha256=digest(result),
                scheduler_status=machine.status, hif_mailbox=machine.mailbox,
                completion_edges=machine.edges, jnp_interrupts=machine.interrupts[95],
                cp_results=machine.consume(result))


def verify(trace, guest, photos, work):
    require_power_down(trace)
    if guest["slot7"] != trace["input"]["slot7"]:
        raise ValueError("Capture and diagnostic guest have different slot 7 images")
    _, nab = capture_inputs(trace, work)
    slot, = (r for r in trace["requests"][0]["graphs"] if r["id"] == 7)
    start = guest["slot7"]["offset"]
    graph = nab[start:start + slot["size"]]
    if slot["address"] != 0x17800000 + start or digest(graph) != slot["sha256"]:
        raise ValueError("Slot 7 does not match captured Adam memory")
    exe = build_simulator(work)
    report = dict(kind=guest["slot7"]["kind"], cp_sha256=CP_SHA256, adam_sha256=APP_SHA256,
                  tuning_sha256=TUNING_SHA256, post_tuning_sha256=POST_TUNING_SHA256,
                  graph=slot, frames=[])
    for frame in guest["frames"]:
        with Image.open(photos / Path(frame["source"]).name) as source:
            image = ImageOps.pad(ImageOps.exif_transpose(source).convert("RGB"),
                                 tuple(guest["size"]), color=(128, 128, 128))
        if digest(image.tobytes()) != frame["input_sha256"]:
            raise ValueError("Source frame does not match guest replay")
        regions, crops, outputs = [], [], []
        for item in frame["regions"]:
            x0, y0, x1, y1 = item["crop"]
            crop = raster_bytes(image.crop(item["crop"]), 128)
            if digest(crop) != item["input_sha256"]:
                raise ValueError("Reconstructed crop differs from the guest capture")
            regions.append(((x0 + x1) // 2, (y0 + y1) // 2, x1 - x0, y1 - y0, 0))
            crops.append(crop)

        def execute(slot_number, pixels):
            expected = frame["regions"][len(outputs)]
            if slot_number != slot["id"] or digest(pixels) != expected["input_sha256"]:
                raise ValueError("Adam selected the wrong graph or crop")
            raw = simulate_raw(exe, graph, np.frombuffer(pixels, np.uint8), timeout=210)
            if digest(b"".join(raw)) != expected["outputs_sha256"]:
                raise ValueError("Network output differs from captured guest replay")
            outputs.append(dict(crop_sha256=digest(pixels), outputs_sha256=digest(b"".join(raw)),
                                heatmap_sha256=digest(raw[1]), head0=list(raw[0]), head3=list(raw[3])))
            return raw

        entry = dict(source=frame["source"], guest_crops=len(crops))
        if crops:
            entry["eye"] = run_eye(regions, image.size, crops, graph, execute)
            entry["verified_outputs"] = outputs
            if [v["heatmap_sha256"] for v in outputs] != entry["eye"]["jnp"]["heatmaps"]:
                raise ValueError("JNP received a different heatmap")
        report["frames"].append(entry)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="Matched --require-power-down report")
    parser.add_argument("results", type=Path, help="RGB image replay results.json")
    parser.add_argument("photos", type=Path, help="Directory with the original source photos")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=EMU / "inputs") as scratch:
        result = verify(json.loads(args.report.read_text()), json.loads(args.results.read_text()),
                        args.photos, Path(scratch))
    result.update(input="Guest crop rectangles with zero rotation, reproduced by SHA-256",
                  graph_execution="Host Vivante OpenVX invoked by the Adam ARM scheduler",
                  peak_device="Modeled maximum per plane with cell centers and six high score bits",
                  scope="Isolated firmware replay. No sensor input, continuous AF or lens control.")
    print(json.dumps(result, indent=2))
    if not any(frame["guest_crops"] for frame in result["frames"]):
        parser.error("No guest eye crops to verify")
