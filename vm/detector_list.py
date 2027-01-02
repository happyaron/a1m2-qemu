"""Verify the second frame upload and launch of the stock Adam detector list."""
from hashlib import sha256
from struct import unpack_from

BASE = 0x10550c00
COMMAND = [0, BASE, 0x74, 0]
LIST_BYTES = 0x2860
FRAME_BYTES = 640 * 360 * 2
FRAME_BANKS = ("0x13000000", "0x13258000")
DETECTOR = 0x11c
CROPS = 0x61c
CLASSIFIERS = tuple(range(0x7c0, LIST_BYTES, 0x414))
JOBS = ((0, 2, 0x74), (1, 2, DETECTOR), (0x10, 8, 0x530),
        (2, 2, 0x53c), (0x10, 6, 0x59c), (0, 2, CROPS),
        *((1, 2, offset) for offset in CLASSIFIERS))
DETECTOR_OUTPUT_SIZES = (0x83a0, 0x750, 0x83a0, 0x10740, 0xea0, 0x10740,
                         0x750, 0xea0, 0xea0, 0xea0, 0xea0, 0x750)


def _decode(data):
    if len(data) != LIST_BYTES or unpack_from("<I", data) != (len(JOBS),):
        raise ValueError("Expected the complete 14-op Adam detector list")
    for i, (kind, op, offset) in enumerate(JOBS):
        if unpack_from("<HHI", data, 4 + i * 8) != (kind, op, BASE + offset):
            raise ValueError(f"Unexpected detector list entry {i}")

    source, = unpack_from("<I", data, 0x74 + 0x64)
    for offset, geometry, count in ((0x74, 0x012001a0, 1), (CROPS, 0x00400020, 8)):
        if (hex(source) not in FRAME_BANKS or unpack_from("<6I", data, offset + 0x5c) !=
                (0x01680280, 640, source, source, source, geometry) or
                unpack_from("<I", data, offset + 0x80) != (count,)):
            raise ValueError("Detector and crop resize must use the same 640x360 frame bank")
    detector_input, = unpack_from("<I", data, 0x74 + 0x84)
    if (unpack_from("<7I", data, DETECTOR) != (18, 0, 0, 1, 12, detector_input, 0x57c00) or
            unpack_from("<24I", data, DETECTOR + 0x214)[1::2] != DETECTOR_OUTPUT_SIZES):
        raise ValueError("Unexpected detector graph bindings")

    classifier_output, = unpack_from("<I", data, 0x59c + 0x24)
    for i, offset in enumerate(CLASSIFIERS):
        crop, = unpack_from("<I", data, CROPS + 0x84 + i * 0x24)
        if (unpack_from("<7I", data, offset) != (14, 0, 0, 1, 1, crop, 0x1800) or
                unpack_from("<2I", data, offset + 0x214) != (classifier_output + 0x10 + 0x40 * i, 0x40)):
            raise ValueError(f"Unexpected crop classifier bindings at index {i}")
    return hex(source), [18] + [14] * len(CLASSIFIERS)


def _copy_matches(job, write, address, size, done):
    copies = job.get("copies", [])
    return (len(copies) == 1 and copies[0]["adam"] == write["address"] == address and
            copies[0]["bytes"] == write["bytes"] == size and job["host_us"] <= write["host_us"] and
            any(row["id"] == job["id"] and row["type"] == 39 and row["status"] == 0 and
                row["target"] == job["callback"] for row in done))


def second_frame(trace, source):
    """Verify the next PRC-to-Adam upload and its associated CP callbacks."""
    cp = trace["cp"]
    samples = cp["samples"]
    jobs = samples.get("adam_command_queue", [])
    done = samples.get("adam_job_done", [])
    writes = trace["adam_writes"]
    frame_writes = [row for row in writes if row["bytes"] == FRAME_BYTES and row["address"] in FRAME_BANKS]
    frame_jobs = [row for row in jobs if row["type"] == 8 and row["callback"] == "0x68ae3b"]
    if len(frame_jobs) < 2 or len(frame_writes) < 2:
        raise ValueError("Missing the second Adam frame upload")
    frame_job, frame_write = frame_jobs[1], frame_writes[1]
    if (not _copy_matches(frame_job, frame_write, source, FRAME_BYTES, done) or
            samples.get("frame_job_result", [])[1:2] != [frame_job["id"]] or
            samples.get("frame_job_callback", [])[1:2] != [0]):
        raise ValueError("Missing successful second Adam frame copy")
    # A rotating PRC buffer can be reused between queueing and the transfer.
    plane = next((p for p in reversed(trace["prc_planes"])
                  if p["base"] == frame_job["copies"][0]["cp"] and p["host_us"] <= frame_write["host_us"]), None)
    if (not plane or plane["host_us"] > frame_job["host_us"] or plane["bytes"] != FRAME_BYTES or
            plane["sha256"] != frame_write["sha256"]):
        raise ValueError("Second frame differs from the queued PRC plane")

    return frame_job, frame_write


def second_launch(trace, command, completed):
    """Match the next wake, command, SPI receipt and launch edge."""
    cp = trace["cp"]
    samples = cp["samples"]
    if (trace["commands"][4:5] != [[1, 0, 0, 0]] or
            trace["completion"][10:14] != ["power-down matched", "P17.0 low ack=1",
                                           "P9.11 wake pulse", "P17.0 high wake=1"] or
            samples.get("power_down_result", [])[1:2] != [0] or
            samples.get("wake_queued", [])[1:2] != [0] or
            samples.get("wake_dispatch", [])[1:2] != [14] or
            samples.get("adam_gpio_other", [])[1:2] != [[9, 11]]):
        raise ValueError("Missing the second Adam power-down and wake")

    # Interleaved SSI reads carry the scene acknowledgment and scores.
    # Select the third command write by header, independent of those reads.
    bus = trace["adam_spi"]
    header = "header 00000501 0fe00000 00000010 00000000 bytes=16"
    commands = [i for i, line in enumerate(bus) if line == header]
    if len(commands) < 3:
        raise ValueError("Missing detector command receipt or P0.6 launch")
    spi = bus[commands[2] - 1:commands[2] + 6]
    if (trace["commands"][5:6] != [command] or samples.get("adam_spi_cmd", [])[2:3] != [command] or
            samples.get("adam_spi_result", [])[3:4] != [0] or
            spi[:3] != ["request phase=1", header, "request phase=2"] or
            spi[5:] != ["request phase=3", "receipt bytes=16"] or
            not spi[3].startswith("DMA9 ") or not spi[4].startswith("DMA3 ") or
            any(not line.endswith(" bytes=16") for line in spi[3:5]) or
            samples.get("adam_gpio_event", [])[5:8] != [6, 14, 6] or
            cp["hits"].get("adam_strobe", 0) < 6 or
            not (completed or trace.get("adam_pending", 0))):
        raise ValueError("Missing detector command receipt or P0.6 launch")


def verify_capture(trace, data):
    """Match the list image to both uploads, successful copy callbacks and launch."""
    source, graph_ids = _decode(data)
    list_sha = sha256(data).hexdigest()
    samples = trace["cp"]["samples"]
    jobs = samples.get("adam_command_queue", [])
    done = samples.get("adam_job_done", [])
    writes = trace["adam_writes"]
    frame_job, frame_write = second_frame(trace, source)
    list_job = next((row for row in jobs if row["type"] == 8 and row["callback"] == "0x68adef"
                     and any(copy["adam"] == hex(BASE) for copy in row.get("copies", []))), None)
    request = next((row for row in jobs if row["type"] == 4 and row.get("request") == COMMAND), None)
    if (not list_job or not request or
            not frame_job["host_us"] < list_job["host_us"] < request["host_us"] or
            not any(row["host_us"] > frame_write["host_us"] and row["sha256"] == list_sha and
                    _copy_matches(list_job, row, hex(BASE), LIST_BYTES, done) for row in writes)):
        raise ValueError("Detector list differs from the successful queued DMA copy")

    second_launch(trace, COMMAND, False)
    return dict(source=source, frame_sha256=frame_write["sha256"], list_sha256=list_sha,
                graph_ids=graph_ids)
