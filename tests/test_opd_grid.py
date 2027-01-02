from bisect import bisect_right
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


WIDTH, HEIGHT = 640, 480
UNIFORM_X = list(range(12))
UNIFORM_Y = list(range(10))
NONUNIFORM_X = [0, 1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 66]
NONUNIFORM_Y = [0, 1, 3, 6, 10, 15, 21, 28, 36, 45]


def geometry(xs=UNIFORM_X, ys=UNIFORM_Y):
    params = bytearray(0x2a)
    params[0x14:0x20] = bytes(xs)
    params[0x20:0x2a] = bytes(ys)
    return params


def edges(params):
    return ([value * WIDTH // params[0x1f] for value in params[0x14:0x20]],
            [value * HEIGHT // params[0x29] for value in params[0x20:0x2a]])


def counts(params):
    xs, ys = edges(params)
    return [(xs[x + 1] - xs[x]) * (ys[y + 1] - ys[y])
            for y in range(9) for x in range(11)]


class OpdGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        project = Path(__file__).resolve().parents[1]
        scratch = project / ".tmp"
        scratch.mkdir(exist_ok=True)
        cls.directory = tempfile.TemporaryDirectory(dir=scratch)
        cls.addClassCleanup(cls.directory.cleanup)
        source = Path(cls.directory.name) / "test.c"
        cls.executable = Path(cls.directory.name) / "test"
        source.write_text(r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "opd_grid.h"

int main(void)
{
    static uint8_t input[640 * 480 * 3 + 2];
    static uint8_t original[sizeof(input)];
    uint8_t params[0x2a + 2], saved_params[sizeof(params)];
    uint8_t output[99 * 12 + 2];
    bool valid;
    input[0] = 0x37;
    input[sizeof(input) - 1] = 0x92;
    memset(params, 0x63, sizeof(params));
    assert(fread(params + 1, 1, sizeof(params) - 2, stdin) == sizeof(params) - 2);
    assert(fread(input + 1, 1, sizeof(input) - 2, stdin) == sizeof(input) - 2);
    assert(fgetc(stdin) == EOF);
    memcpy(original, input, sizeof(input));
    memcpy(saved_params, params, sizeof(params));
    memset(output, 0xa5, sizeof(output));
    valid = a1m2_opd_grid(input + 1, params + 1, output + 1);
    assert(memcmp(original, input, sizeof(input)) == 0);
    assert(memcmp(saved_params, params, sizeof(params)) == 0);
    assert(output[0] == 0xa5 && output[sizeof(output) - 1] == 0xa5);
    if (!valid) {
        unsigned i;
        for (i = 0; i < sizeof(output); ++i)
            assert(output[i] == 0xa5);
    }
    assert(fputc(valid, stdout) != EOF);
    assert(fwrite(output + 1, 1, sizeof(output) - 2, stdout) == sizeof(output) - 2);
    return 0;
}
''')
        subprocess.run(["cc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-I", str(project / "vm"), str(source), "-o",
                        str(cls.executable)], check=True, capture_output=True)

    def records(self, frame, params=None, valid=True):
        if params is None:
            params = geometry()
        result = subprocess.run([str(self.executable)], input=params + frame,
                                capture_output=True, check=True)
        self.assertEqual(len(result.stdout), 1 + 99 * 12)
        self.assertEqual(result.stdout[0], valid)
        return list(struct.iter_unpack("<HHII", result.stdout[1:]))

    def check_sums(self, records, sums, params):
        expected = []
        for pixels, total in zip(counts(params), sums):
            count = min(pixels, 32768)
            luma16 = (total * 257 + pixels // 2) // pixels
            expected.append((count, 0, 2 * count * luma16, 2 * luma16))
        self.assertEqual(records, expected)
        for count, reserved, accumulated, secondary in records:
            self.assertEqual((accumulated // count) >> 1, secondary >> 1)

    def test_black_uniform_counts_cover_every_pixel(self):
        params = geometry()
        records = self.records(bytes(WIDTH * HEIGHT * 3), params)
        self.check_sums(records, [0] * 99, params)
        self.assertEqual(sum(record[0] for record in records), WIDTH * HEIGHT)

    def test_white_nonuniform_decodes_to_full_scale(self):
        params = geometry(NONUNIFORM_X, NONUNIFORM_Y)
        records = self.records(bytes([255]) * (WIDTH * HEIGHT * 3), params)
        self.check_sums(records, [count * 255 for count in counts(params)], params)
        self.assertTrue(all((record[2] // record[0]) >> 1 == 65535
                            for record in records))

    def test_large_cell_scales_count_without_overflow(self):
        params = geometry(list(range(11)) + [255], list(range(9)) + [255])
        records = self.records(bytes([255]) * (WIDTH * HEIGHT * 3), params)
        self.check_sums(records, [count * 255 for count in counts(params)], params)
        self.assertEqual(records[-1][0], 32768)
        self.assertEqual(records[-1][2], 4294901760)

    def test_gradient_matches_independent_pixel_reference(self):
        params = geometry(NONUNIFORM_X, NONUNIFORM_Y)
        xs, ys = edges(params)
        frame = bytearray(WIDTH * HEIGHT * 3)
        sums = [0] * 99
        for y in range(HEIGHT):
            for x in range(WIDTH):
                red, green, blue = x % 256, y % 256, (x + 3 * y) % 256
                offset = (y * WIDTH + x) * 3
                frame[offset:offset + 3] = bytes((red, green, blue))
                cell = bisect_right(xs, x) - 1 + 11 * (bisect_right(ys, y) - 1)
                sums[cell] += (77 * red + 150 * green + 29 * blue + 128) // 256
        records = self.records(frame, params)
        self.check_sums(records, sums, params)
        self.assertEqual(records, self.records(frame, params))

    def test_moving_spot_crosses_every_nonuniform_cell_boundary(self):
        params = geometry(NONUNIFORM_X, NONUNIFORM_Y)
        xs, ys = edges(params)
        positions = {(0, 0), (WIDTH - 1, HEIGHT - 1)}
        positions.update((edge + delta, HEIGHT // 2)
                         for edge in xs[1:-1] for delta in (-1, 0))
        positions.update((WIDTH // 2, edge + delta)
                         for edge in ys[1:-1] for delta in (-1, 0))
        for x, y in sorted(positions):
            with self.subTest(x=x, y=y):
                frame = bytearray(WIDTH * HEIGHT * 3)
                offset = (y * WIDTH + x) * 3
                frame[offset:offset + 3] = b"\xff\xff\xff"
                sums = [0] * 99
                cell = bisect_right(xs, x) - 1 + 11 * (bisect_right(ys, y) - 1)
                sums[cell] = 255
                self.check_sums(self.records(frame, params), sums, params)

    def test_invalid_geometry_leaves_output_untouched(self):
        for offset in (0x14, 0x20):
            for index in range(1, 12 if offset == 0x14 else 10):
                for delta in (0, -1):
                    with self.subTest(offset=offset, index=index, delta=delta):
                        params = geometry()
                        params[offset + index] = max(0, params[offset + index - 1] + delta)
                        self.records(bytes(WIDTH * HEIGHT * 3), params, valid=False)
        self.records(bytes(WIDTH * HEIGHT * 3), bytearray(0x2a), valid=False)


if __name__ == "__main__":
    unittest.main()
