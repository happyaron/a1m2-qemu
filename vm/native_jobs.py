"""Use isolated CP descriptor replays to route guest tensors to host graphs."""

from dataclasses import asdict
from hashlib import sha256

if __package__:
    from .native_eye import replay_eye
    from .native_xhd import CP_IMAGE, CP_SHA256, replay_xhd
else:
    from native_eye import replay_eye
    from native_xhd import CP_IMAGE, CP_SHA256, replay_xhd


def requested_graphs(trace, manifest, graphs):
    """Reproduce the spans actually delivered to Adam, checking both full hashes."""
    if (trace["firmware"]["cpapp-b.bin"] != CP_SHA256 or
            trace["input"]["nab"] != manifest["nab"] or not trace["archive_matched"]):
        raise ValueError("CP or archive identity differs from the captured transfer")
    request, = trace["requests"]
    slots = {g["id"]: g for g in request["graphs"]}
    if len(slots) != request["count"] or len(slots) != len(request["graphs"]):
        raise ValueError("Incomplete or duplicate Adam load records")
    selected = {}
    for number, graph in graphs.items():
        record = slots[number]
        offset = manifest[f"slot{number}"]["offset"]
        if record["address"] != 0x17800000 + offset or not len(graph) <= record["size"] <= 0x2800000 - offset:
            raise ValueError(f"Unexpected Adam range for slot {number}")
        # The smaller R6 graph occupies a zero-padded stock slot. Verify the
        # complete span against QEMU's device-side hash before executing it.
        full = graph.ljust(record["size"], b"\0")
        if sha256(full).hexdigest() != record["sha256"]:
            raise ValueError(f"Adam memory differs from guest graph in slot {number}")
        selected[number] = full
    return selected


class NativeJobs:
    def __init__(self):
        self.image = CP_IMAGE.read_bytes()

    def body(self, tensor):
        # The fixture supplies the documented Bird XHD route and one region.
        job = replay_xhd(2, self.image)
        if job.input_count != 1 or job.input_bytes != len(tensor):
            raise ValueError("Guest body tensor does not match the CP input binding")
        return job

    def eye(self, crops):
        if not crops:
            return None
        # The fixture uses the observed XED route with synthetic geometry.
        # Each job corresponds to a crop delivered by the guest.
        job = replay_eye(0, len(crops), self.image)
        for graph, crop in zip(job.graphs, crops, strict=True):
            if graph.input_count != 1 or graph.input_bytes != len(crop):
                raise ValueError("Guest eye crop does not match the CP input binding")
        return job

    @staticmethod
    def report():
        return {
            "cp_sha256": CP_SHA256,
            "control": "isolated ARM replay with fixture route selectors and ROI geometry",
            "pixels": "guest vmcam tensors and crops",
            "frames": [],
        }

    @staticmethod
    def frame(source, body, eye):
        return {
            "source": source,
            "xhd": asdict(body),
            "xed": asdict(eye) if eye else None,
        }
