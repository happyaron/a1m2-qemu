#ifndef VM_RASTER_H
#define VM_RASTER_H

#include <stdint.h>

/* Tightly packed RGB, up to 640 by 480. The box is inside the image and uses
 * exclusive right and bottom coordinates. The output has 3 * side * side
 * bytes in RGB plane order. Supported sides are 128 and 320. */
void raster(const uint8_t *rgb, int width, int height, const int box[4],
            int side, uint8_t *chw);

#endif
