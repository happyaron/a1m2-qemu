"""Approximate the 20-plane JNP peak mode programmed by the stock detector.

Adam programs one routing byte per plane. Its high two bits select a
threshold byte and the low six bits identify the input plane in this job.
The native driver reads 24 five-bit counts at MMIO +0xa8 and uses them to
copy the dense scratch words into separate 32-word CPU result planes.

Peak comparison, 8-neighbor suppression, tie handling and cell centers are
software assumptions. In particular this model leaves secondary-tensor
subcell refinement unmodeled. No hardware-produced peak bytes were captured.
"""

WIDTH, HEIGHT = 52, 36
PITCH = WIDTH * HEIGHT
PLANES = 20
COUNT_BYTES = 24
MAX_PEAKS = 31


def local_maxima(plane, threshold):
    """Select the first cell of each peak plateau, strongest first."""
    seen = bytearray(PITCH)
    peaks = []
    for index, score in enumerate(plane):
        if score < threshold or seen[index]:
            continue
        queue = [index]
        seen[index] = 1
        maximum = True
        for cell in queue:
            y, x = divmod(cell, WIDTH)
            for row in range(max(0, y - 1), min(HEIGHT, y + 2)):
                for neighbor in range(row * WIDTH + max(0, x - 1),
                                      row * WIDTH + min(WIDTH, x + 2)):
                    value = plane[neighbor]
                    if value > score:
                        maximum = False
                    elif value == score and not seen[neighbor]:
                        seen[neighbor] = 1
                        queue.append(neighbor)
        if maximum:
            peaks.append((score, index))
    return sorted(peaks, key=lambda item: (-item[0], item[1]))[:MAX_PEAKS]


def produce(primary, routes, thresholds):
    """Return the packed count register bytes and dense peak words."""
    if (len(primary) != PLANES * PITCH or len(thresholds) != 4 or
            tuple(route & 0x3f for route in routes) != tuple(range(PLANES))):
        raise ValueError("Unexpected detector peak input or route map")
    counts = bytearray(COUNT_BYTES)
    words = []
    for index, route in enumerate(routes):
        plane = primary[index * PITCH:(index + 1) * PITCH]
        peaks = local_maxima(plane, thresholds[route >> 6])
        counts[index] = len(peaks)
        for score, pixel in peaks:
            y, x = divmod(pixel, WIDTH)
            # Native consumer decodes two 13-bit Q6 coordinates and a
            # six-bit score. This approximation uses the cell center.
            words.append((score >> 2) << 26 | (x * 64 + 32) << 13 | (y * 64 + 32))
    return bytes(counts), words
