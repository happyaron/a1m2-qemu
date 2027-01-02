"""Experimental pixel model for the first segmentation job.

The native_sema replay programs 640x360 -> 320x180 UYVY (byte pitches
1280/640), then mode 2 into three contiguous 320x180 RGB planes. Converter
registers +0x80..0x90 contain the signed Q11 matrix below. Register +0x94 contains
chroma offsets 128/128. Driver validation identifies +0xac/+0xb0 as
per-channel lower/upper clamps. The replay programs 0 and 255.

Mode 3 programs three contiguous 320x60 destinations, collectively the
57600-byte graph mask input/output. Its +0xa0 flag is 1 (mode 2 uses 0)
and its three +0x9c constant bytes are zero. Interpreting that flag as
constant fill is an inference, supported by the dedicated native routine
forcing that flag and replacing source geometry with destination geometry.
The normal converter constructor clears the flag. No device pixels were
measured to confirm the inferred fill behavior.

UYVY ordering follows prc_device.h's experimental producer. Resize filtering,
chroma phase, Q11 rounding and compact-mask sampling remain assumptions.
No firmware, private descriptors, inference or device completion is included.
"""

WIDTH, HEIGHT = 320, 180
PIXELS = WIDTH * HEIGHT
# Observed signed 14-bit fields, row-major, at CONVERT +0x80..0x90.
RGB_MATRIX_Q11 = ((2048, 0, 3225), (2048, -383, -958), (2048, 3800, 0))


def resize_uyvy(frame: bytes) -> bytes:
    """Model 2:1 reduction with 2x2 box averages and half-up byte rounding.

    Luma is averaged per output pixel. Each output U/V averages two input
    chroma pairs over two rows. The observed resize filter coefficients and
    phase are not decoded, so this is an explicit substitute for that filter.
    """
    if len(frame) != 640 * 360 * 2:
        raise ValueError("Expected exactly 640x360 packed UYVY bytes")
    output = bytearray(PIXELS * 2)
    for y in range(HEIGHT):
        for pair in range(WIDTH // 2):
            source = y * 2560 + pair * 8
            dest = y * 640 + pair * 4
            output[dest] = (frame[source] + frame[source + 4] +
                            frame[source + 1280] + frame[source + 1284] + 2) // 4
            output[dest + 1] = (frame[source + 1] + frame[source + 3] +
                                frame[source + 1281] + frame[source + 1283] + 2) // 4
            output[dest + 2] = (frame[source + 2] + frame[source + 6] +
                                frame[source + 1282] + frame[source + 1286] + 2) // 4
            output[dest + 3] = (frame[source + 5] + frame[source + 7] +
                                frame[source + 1285] + frame[source + 1287] + 2) // 4
    return bytes(output)


def planar_rgb(scaled: bytes, pixels=PIXELS) -> bytes:
    """Apply the observed matrix into contiguous R, G, B byte planes.

    Assume subtractive chroma offsets, round-to-nearest with ties upward,
    then saturate to 0..255. The matrix has unity luma gain and no Y offset.
    Producer black/white Y=16/235 remain RGB=16/235 for neutral chroma.
    """
    if len(scaled) != pixels * 2:
        raise ValueError(f"Expected {pixels} packed UYVY pixels")
    output = bytearray(pixels * 3)
    for pair in range(pixels // 2):
        source = pair * 4
        u, v = scaled[source] - 128, scaled[source + 2] - 128
        for plane, (cy, cu, cv) in enumerate(RGB_MATRIX_Q11):
            chroma = cu * u + cv * v
            for pixel, y in enumerate((scaled[source + 1], scaled[source + 3])):
                value = (cy * y + chroma + 1024) >> 11
                output[plane * pixels + pair * 2 + pixel] = min(255, max(0, value))
    return bytes(output)


def first_mask() -> bytes:
    """Assume mode 3 fills three 320x60 byte planes with its zero constants."""
    return bytes(3 * WIDTH * 60)


def compact_mask(mask: bytes) -> bytes:
    """Model 320x180 -> 64x36 with the center label of each 5x5 block.

    The native compact descriptor supplies these dimensions and repeats its
    single source plane for all channels. Nearest-center sampling is assumed
    to preserve label bytes. Hardware filtering/rounding is not established.
    Return the first compact plane only, in row-major byte order.
    """
    if len(mask) != PIXELS:
        raise ValueError("Expected exactly 320x180 mask bytes")
    return b"".join(mask[(5 * y + 2) * WIDTH + 2:(5 * y + 3) * WIDTH:5]
                    for y in range(36))
