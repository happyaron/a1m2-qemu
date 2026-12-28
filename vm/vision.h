#ifndef VM_VISION_H
#define VM_VISION_H

#include <stdint.h>

struct region {
    int box[4], crop[4]; /* Left, top, exclusive right and bottom. */
    float score;
    int peaks[3][3]; /* Source x, source y, raw heatmap code. Zero code means absent. */
};

/* Slot 8 outputs 1 and 8, in planar NBG order, from a letterboxed frame. */
int propose(const uint8_t *cls, const uint8_t *reg, int width, int height,
            struct region *out, int capacity);

/* Slot 7 output 1, three 32 x 32 planes, from the region's letterboxed crop. */
void locate(const uint8_t *heatmap, struct region *r);

#endif
