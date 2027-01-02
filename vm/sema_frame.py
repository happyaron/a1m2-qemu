"""Reconstruct the experimental PRC level-0 frame recorded by Adam.

This mirrors vm/prc_device.h's RGB24 -> packed UYVY arithmetic exactly,
including its 480-to-360 nearest-center row selection and rounded integer
coefficients. The physical sensor output remains unverified.
"""
from hashlib import sha256
import os
from pathlib import Path

if __package__:
    from .frame_source import FRAME_BYTES
else:
    from frame_source import FRAME_BYTES

WIDTH, HEIGHT = 640, 360
LEVEL0_BYTES = WIDTH * HEIGHT * 2


def level0(rgb: bytes) -> bytes:
    """Convert exactly one packed 640x480 RGB24 frame to 640x360 UYVY."""
    if len(rgb) != FRAME_BYTES:
        raise ValueError("Expected exactly 640x480 packed RGB24 bytes")
    output = bytearray(LEVEL0_BYTES)
    for y in range(HEIGHT):
        sy = (2 * y + 1) * 480 // (2 * HEIGHT)
        for x in range(0, WIDTH, 2):
            source, dest = (sy * WIDTH + x) * 3, (y * WIDTH + x) * 2
            r0, g0, b0, r1, g1, b1 = rgb[source:source + 6]
            red, green, blue = r0 + r1, g0 + g1, b0 + b1
            output[dest] = 128 + ((-38 * red - 74 * green + 112 * blue + 256) >> 9)
            output[dest + 1] = 16 + ((66 * r0 + 129 * g0 + 25 * b0 + 128) >> 8)
            output[dest + 2] = 128 + ((112 * red - 94 * green - 18 * blue + 256) >> 9)
            output[dest + 3] = 16 + ((66 * r1 + 129 * g1 + 25 * b1 + 128) >> 8)
    return bytes(output)


def recorded_frame(feed_path: Path, trace: dict) -> bytes:
    """Return the modeled UYVY feed frame matching the first Adam DMA write.

    The feed contains whole concatenated 640x480 RGB24 records. Matching is
    by the SHA256 of the converted UYVY bytes, so the selected frame can occur anywhere
    in the feed.
    """
    writes = trace.get("adam_writes", [])
    if not writes or writes[0]["bytes"] != LEVEL0_BYTES:
        raise ValueError("Expected a complete level-0 frame as the first Adam write")
    return find_frame(feed_path, writes[0]["sha256"])


def find_frame(feed_path: Path, expected: str) -> bytes:
    """Find a complete RGB frame whose modeled DMA matches the given digest."""
    with feed_path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if not size or size % FRAME_BYTES:
            raise ValueError("Feed must contain whole 640x480 RGB24 frames")
        while rgb := source.read(FRAME_BYTES):
            frame = level0(rgb)
            if sha256(frame).hexdigest() == expected:
                return frame
    raise ValueError("No modeled feed frame matches the Adam write")
