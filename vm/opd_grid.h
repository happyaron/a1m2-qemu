#ifndef A1M2_OPD_GRID_H
#define A1M2_OPD_GRID_H

#include <stdbool.h>
#include <stdint.h>

/* Synthetic diagnostic approximation for packed, row-major 640x480 RGB24.
 * The 0x2a-byte parameter block supplies 12 x edges at +0x14 and 10 y
 * edges at +0x20, scaled by each terminal edge to the frame dimensions.
 * Cells have row-major index x + 11*y. Strictly increasing edges are
 * required; invalid geometry returns false without changing records.
 *
 * Each of the 99 little-endian 12-byte brightness records contains a u16
 * synthetic sample count, two reserved zero bytes, a u32 accumulated
 * value, and a u32 secondary metric. Mean integer luma is expanded to
 * 0..65535; accumulated = 2*count*luma16 and secondary = 2*luma16.
 * This makes (accumulated/count)>>1 and secondary>>1 equal luma16.
 * Count is capped at 32768 to keep the accumulated value in uint32_t.
 * These brightness metrics are stand-ins, not a physical sensor model.
 * The caller supplies a complete frame and 99*12 writable output bytes.
 */
static inline bool a1m2_opd_grid(const uint8_t *rgb, const uint8_t *params,
                                 uint8_t *records)
{
    unsigned xs[12], ys[10];
    unsigned cx, cy, edge;

    for (edge = 1; edge < 12; ++edge) {
        if (params[0x14 + edge] <= params[0x14 + edge - 1])
            return false;
    }
    for (edge = 1; edge < 10; ++edge) {
        if (params[0x20 + edge] <= params[0x20 + edge - 1])
            return false;
    }
    for (edge = 0; edge < 12; ++edge)
        xs[edge] = params[0x14 + edge] * 640u / params[0x1f];
    for (edge = 0; edge < 10; ++edge)
        ys[edge] = params[0x20 + edge] * 480u / params[0x29];

    for (cy = 0; cy < 9; ++cy) {
        for (cx = 0; cx < 11; ++cx) {
            uint32_t sum = 0;
            uint32_t pixels = (xs[cx + 1] - xs[cx]) *
                              (ys[cy + 1] - ys[cy]);
            uint32_t count = pixels > 32768u ? 32768u : pixels;
            uint32_t luma16, words[3];
            uint8_t *record = records + (cx + 11 * cy) * 12;
            unsigned y, x, word, byte;

            for (y = ys[cy]; y < ys[cy + 1]; ++y) {
                for (x = xs[cx]; x < xs[cx + 1]; ++x) {
                    const uint8_t *pixel = rgb + (y * 640 + x) * 3;
                    sum += (77u * pixel[0] + 150u * pixel[1] +
                            29u * pixel[2] + 128u) >> 8;
                }
            }

            luma16 = (uint32_t)(((uint64_t)sum * 257u + pixels / 2u) / pixels);
            words[0] = count;
            words[1] = 2u * count * luma16;
            words[2] = 2u * luma16;
            for (word = 0; word < 3; ++word) {
                for (byte = 0; byte < 4; ++byte) {
                    record[word * 4 + byte] =
                        (uint8_t)(words[word] >> (byte * 8));
                }
            }
        }
    }
    return true;
}

#endif
