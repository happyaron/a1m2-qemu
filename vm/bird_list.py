"""Identify the first three-region XED request in a paired Bird-mode trace."""
from hashlib import sha256
from struct import pack, unpack_from

if __package__:
    from . import detector_list, sema_frame
    from .prepare import SLOTS
else:
    import detector_list
    import sema_frame
    from prepare import SLOTS

LIST = 0x10752600
PARAMS = 0x10752900
COMMAND = [0, LIST, 0x180, 0]


def layout(count):
    return ([(0, i * 0xa8) for i in range(count)] +
            [(1, 0x540 + i * 0x414) for i in range(count)] + [(2, 0x25e0)])


def decode(data, params):
    count = (int.from_bytes(data[:4], "little") - 1) // 2
    if not 1 <= count <= 8:
        raise ValueError("Unexpected XED region count")
    ops = layout(count)
    entries = b"".join(pack("<HHI", engine, 2, PARAMS + offset) for engine, offset in ops)
    if (len(data) != COMMAND[2] or len(params) != 0x2640 or
            not data.startswith(pack("<I", len(ops)) + entries)):
        raise ValueError("Unexpected XED request layout")
    source = unpack_from("<I", params, 0x64)[0]
    for i in range(count):
        graph = 0x540 + i * 0x414
        if (hex(source) not in detector_list.FRAME_BANKS or
                unpack_from("<3I", params, 0xa8 * i + 0x5c) != (0x01680280, 640, source) or
                unpack_from("<7I", params, graph) != (7, 0, 0, 1, 4, 0x0ff00000 + i * 0xc000, 0xc000)):
            raise ValueError("Unexpected XED source or graph binding")
    return dict(source=hex(source), list_sha256=sha256(data).hexdigest(),
                parameters_sha256=sha256(params).hexdigest(), graph_ids=[7] * count)


def verify_capture(trace, directory):
    cp = trace["cp"]["samples"]
    if (trace["ap"]["samples"].get("target_convert", [])[:1] != ["0x4"] or
            cp.get("subject_request", [])[:1] != [{"command": "0x41030005", "target": 2}] or
            cp.get("subject_apply", [])[:1] != [2] or cp.get("subject_tuning", [])[:1] != [2] or
            cp.get("subject_profile", [])[:1] != [0x1739540]):
        raise ValueError("Missing AP Bird preference, CP target or active Bird tuning")
    if (cp.get("keypoint_submit", [])[:1] != [COMMAND[:3]] or
            cp.get("eye_descriptors", [])[:1] != [{"graph": 7, "block": hex(PARAMS), "count": 3}]):
        raise ValueError("Missing the CP three-region XED submission")
    writes = trace["adam_writes"]
    index = next((i for i, w in enumerate(writes) if w["address"] == hex(LIST)), None)
    if index is None or index + 1 >= len(writes):
        raise ValueError("Missing XED DMA transfers")
    names = [f"adam-{i + 1:02}-{address:08x}.bin" for i, address in ((index, LIST), (index + 1, PARAMS))]
    data, params = ((directory / name).read_bytes() for name in names)
    info = decode(data, params)
    frame, write = detector_list.second_frame(trace, info["source"])
    jobs = cp["adam_command_queue"]
    upload = next((j for j in jobs if j["type"] == 8 and j["id"] == frame["id"] + 1), None)
    request = next((j for j in jobs if j.get("request") == COMMAND and j["type"] == 4), None)
    if (not upload or not request or upload["callback"] != "0x68adef" or
            not frame["host_us"] < upload["host_us"] < request["host_us"] or
            len(upload.get("copies", [])) != 2 or
            not any(d["id"] == upload["id"] and d["status"] == 0 and d["type"] == 39 and
                    d["target"] == upload["callback"] for d in cp["adam_job_done"])):
        raise ValueError("Missing successful XED upload and queued launch")
    for i, (address, packet) in enumerate(((LIST, data), (PARAMS, params))):
        transfer = writes[index + i]
        copy = upload["copies"][i]
        if (not write["host_us"] < transfer["host_us"] or transfer["host_us"] < upload["host_us"] or
                copy["adam"] != hex(address) or transfer["address"] != hex(address) or
                copy["bytes"] != len(packet) or transfer["bytes"] != len(packet) or
                transfer["sha256"] != sha256(packet).hexdigest()):
            raise ValueError("XED capture differs from the queued DMA transfers")
    detector_list.second_launch(trace, COMMAND, any(s.startswith("matched frame=") for s in trace["xed"]))
    return dict(info, frame_sha256=write["sha256"], files=names)


def require_delivery(trace, execution):
    """Grade transfer only. The keypoint converter can still reject every peak."""
    check_reply(trace["bird"], trace["xed"][:3], execution)


def check_reply(bird, events, execution):
    frame = bird["frame_sha256"]
    result = execution["result_sha256"]
    if (any(execution[key] != bird[key] for key in ("list_sha256", "parameters_sha256", "frame_sha256")) or
            execution["graph_sha256"] != SLOTS[7]["sha256"] or execution["command"] != COMMAND or
            execution["ack"] != [*COMMAND[:3], 1] or execution["gpio_levels"] != [0] or
            events != [f"matched frame={frame} result={result}", "ack=1",
                       f"read bytes=1312 sha256={result}"]):
        raise ValueError("Missing matching three-region XED inference and readback")


def require_eye(trace, scan=0):
    """Check the first record of a three-region publication against its own gates."""
    samples = trace["cp"]["samples"]
    published = samples.get("xed_publish", [])
    start = sum(p["count"] for p in published[:scan])
    output = samples.get("xed_output", [])[start:start + 3]
    decisions = samples.get("xed_decision", [])
    if (len(published) <= scan or len(output) != 3 or published[scan]["count"] != 3 or
            published[scan]["records"] != output or not output[0]["valid"] or output[0]["target"] != 2 or
            len(decisions) <= start or decisions[start].get("bird_invalid") != 0):
        raise ValueError(f"Missing a valid Bird record in CP publication {scan + 1}")
    record = output[0]
    gates = decisions[start]
    if "xed_peak_bits" not in gates or "xed_threshold" not in gates:
        raise ValueError("Missing peak flags or threshold for the published eye")
    for i, name in enumerate(("left", "right")):
        point = record[name]
        minimum = gates.get(f"bird_{name}_min")
        if (gates["xed_peak_bits"][i] and minimum is not None and
                point["visibility"] >= minimum and point["score"] >= gates["xed_threshold"] and
                0 <= point["x"] < 640 and 0 <= point["y"] < 360):
            return dict(eye=name, **point)
    raise ValueError("No in-frame Bird eye passed the observed CP thresholds")


def require_shift(trace, first, second, feed):
    """Verify an exact horizontal translation between the first two XED scans."""
    writes = trace["adam_writes"]
    scans = [i for i, w in enumerate(writes) if w["address"] == hex(LIST)]
    done = [job for job in trace["cp"]["samples"]["adam_job_done"]
            if job["target"] == "0x68ae15" and job.get("copies") and
            job["copies"][0]["adam"] == "0xfff0000"]
    if len(scans) < 2 or len(done) < 2 or scans[1] + 1 >= len(writes):
        raise ValueError("Need two XED transfers and callbacks")
    images = []
    eyes = []
    for n, execution in enumerate((first, second)):
        i = scans[n]
        frame, data, params = writes[i - 1:i + 2]
        job = done[n]
        if (frame["address"] != execution["source"] or frame["bytes"] != detector_list.FRAME_BYTES or
                params["address"] != hex(PARAMS) or params["bytes"] != 0x2640 or
                job["status"] != 0 or len(job["copies"]) != 1 or job["copies"][0]["bytes"] != 0x520 or
                job.get("result_sha256") != execution["result_sha256"]):
            raise ValueError("Missing matching Bird upload or completion")
        check_reply(dict(frame_sha256=frame["sha256"], list_sha256=data["sha256"],
                         parameters_sha256=params["sha256"]), trace["xed"][n * 3:n * 3 + 3], execution)
        images.append(sema_frame.find_frame(feed, frame["sha256"]))
        eyes.append(require_eye(trace, n))
    return measure_shift(eyes, images)


def measure_shift(eyes, images):
    a, b = eyes
    dx = b["x"] - a["x"]
    if (a["eye"] != b["eye"] or a["y"] != b["y"] or not dx or dx % 2 or
            images[0] == images[1]):
        raise ValueError("Expected distinct frames and an even horizontal eye displacement")
    # Compare complete shared UYVY pairs, excluding only the newly exposed strip.
    left, right = images if dx > 0 else reversed(images)
    skip = 2 * int(abs(dx))
    if any(left[i:i + 1280 - skip] != right[i + skip:i + 1280] for i in range(0, len(left), 1280)):
        raise ValueError("Published eye displacement differs from the input translation")
    return dict(dx=dx, eyes=eyes, frames=[sha256(image).hexdigest() for image in images])


def require_mixed(trace, execution):
    """Match one combined HIF command to both completed CP destination buffers."""
    regions = execution["regions"]
    eye_bytes = 0xa0 + regions * 0x180
    size = eye_bytes + 0x260
    frame = execution["frame_sha256"]
    result = execution["result_sha256"]
    events = trace["mixed"]
    signatures = [f"matched frame={frame} result={result}", "ack=1",
                  f"read bytes={size} sha256={result}"]
    if (not 1 <= regions <= 8 or execution["graph_ids"] != [7] * regions + [8] or
            execution["graph_sha256"] != {str(s): SLOTS[s]["sha256"] for s in (7, 8)} or
            execution["command"] != COMMAND or execution["ack"] != [*COMMAND[:3], 1] or
            not any(events[i:i + 3] == signatures for i in range(len(events)))):
        raise ValueError("Missing the combined XED and XHD command or reply")
    writes = trace["adam_writes"]
    if not any(
            write["bytes"] == detector_list.FRAME_BYTES and write["sha256"] == frame and
            data["address"] == hex(LIST) and data["sha256"] == execution["list_sha256"] and
            params["address"] == hex(PARAMS) and params["sha256"] == execution["parameters_sha256"]
            for write, data, params in zip(writes, writes[1:], writes[2:])):
        raise ValueError("Mixed job differs from the uploaded frame, list or parameters")
    for job in trace["cp"]["samples"].get("adam_job_done", []):
        copies = job.get("copies", [])
        if (job["status"] == 0 and job["target"] == "0x68ae15" and
                job.get("result_sha256") == result and
                [(copy["adam"], copy["bytes"]) for copy in copies] ==
                [(hex(0x0fff0000), eye_bytes), (hex(0x0fff0000 + eye_bytes), 0x260)]):
            return dict(graph_ids=execution["graph_ids"], result_sha256=result,
                        destinations=[copy["cp"] for copy in copies], count=execution["count"])
    raise ValueError("Missing the matching eye and body buffers at the CP callback")
