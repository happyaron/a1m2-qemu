"""Match a private stock CP segmentation list to the individual OSPI writes."""
from hashlib import sha256
from struct import unpack_from

BASE = 0x104dfe00
COMMAND = [0, BASE, 0x550, 0]
# The CP aligns each allocation separately. The serialized list extends
# beyond the length passed to the command worker, including two spare jobs.
SPANS = ((0, 0x34), (0x40, 0xa8), (0xf0, 0x5c), (0x150, 0x414),
         (0x570, 0x5c), (0x5d0, 0xc), (0x5e0, 0x5c))


def decode(data, writes):
    if len(data) != 0x63c or len(writes) < len(SPANS):
        raise ValueError("Incomplete Adam segmentation list")
    for (offset, n), write in zip(SPANS, writes):
        if (write["address"] != hex(BASE + offset) or write["bytes"] != n or
                write["sha256"] != sha256(data[offset:offset + n]).hexdigest()):
            raise ValueError(f"Adam list differs from DMA at {BASE + offset:#x}")
    count, = unpack_from("<I", data)
    if count != 4:
        raise ValueError(f"Unexpected first segmentation job count {count}")
    jobs = [unpack_from("<HHI", data, 4 + i * 8) for i in range(count)]
    if jobs != [(0, 2, BASE + 0x40), (0, 1, BASE + 0xf0),
                (1, 2, BASE + 0x150), (0, 1, BASE + 0x570)]:
        raise ValueError("Unexpected segmentation procedure order")
    graph, _, _, inputs, outputs = unpack_from("<5I", data, 0x150)
    if (inputs, outputs) != (2, 1):
        raise ValueError("Expected a two-input segmentation graph")

    def binding(offset):
        address, size = unpack_from("<II", data, offset)
        return {"address": hex(address), "bytes": size}

    width, height, pitch, _, source = unpack_from("<4HI", data, 0x40 + 0x5c)
    result_width, result_height = unpack_from("<HH", data, 0x570 + 0x24)
    result, = unpack_from("<I", data, 0x570 + 0x38)
    return {"procedures": [list(job[:2]) for job in jobs],
            "source": hex(source), "size": [width, height], "pitch": pitch,
            "graph": graph, "inputs": [binding(0x164), binding(0x16c)],
            "output": binding(0x364), "result": hex(result),
            "result_size": [result_width, result_height]}
