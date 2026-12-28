#include "vision.h"

#include <math.h>
#include <string.h>

enum {
    BODY_SIDE = 320,
    BODY_GRID = 40,
    BODY_CELLS = BODY_GRID * BODY_GRID,
    EYE_SIDE = 128,
    EYE_GRID = 32,
    EYE_CELLS = EYE_GRID * EYE_GRID,
    CLASS_COUNT = 5,
    DELTA_COUNT = 4,
    ANCHOR_COUNT = 4,
    CANDIDATE_COUNT = ANCHOR_COUNT * BODY_CELLS,
    CODE_COUNT = 256
};

/* Provisional anchors, in stable proposal order. */
static const struct {
    int id;
    float x, y;
} anchors[ANCHOR_COUNT] = {
    {0, 2.28f, 5.88f},
    {1, 2.63f, 4.28f},
    {2, 3.20f, 3.37f},
    {5, 4.12f, 3.89f}
};

static const float class_scale = .046875f;
static const float regression_scale = .08275999873876572f;
static const int regression_zero_point = 129;

struct letterbox {
    int raster[2], offset[2];
};

struct box {
    float x0, y0, x1, y1;
};

static struct letterbox letterbox(int width, int height, int side)
{
    int longest = width > height ? width : height;
    int dimensions[] = {width, height};
    struct letterbox geom;
    for (int axis = 0; axis < 2; axis++) {
        float scaled = (float)side * (float)dimensions[axis] / (float)longest;
        int lower = (int)scaled;
        float fraction = scaled - (float)lower;
        /* Python's round uses ties to even. */
        int rounded = lower + (fraction > .5f || (fraction == .5f && lower % 2));
        geom.raster[axis] = rounded > 0 ? rounded : 1;
        geom.offset[axis] = (side - geom.raster[axis]) / 2;
    }
    return geom;
}

static float bird_score(const uint8_t *cls, int index, const float *exp_diff)
{
    int anchor = anchors[index / BODY_CELLS].id;
    const uint8_t *codes = cls + anchor * CLASS_COUNT * BODY_CELLS + index % BODY_CELLS;
    int bird = codes[BODY_CELLS];
    float sum = 0.0f;
    for (int i = 0; i < CLASS_COUNT; i++) {
        int diff = bird - codes[i * BODY_CELLS];
        /* A class ranked above bird puts its probability below the cutoff. */
        if (diff < 0)
            return 0.0f;
        sum += exp_diff[diff];
    }
    return 1.0f / sum;
}

static struct box decode_box(const uint8_t *reg, int index, const float *exp_delta)
{
    int anchor = index / BODY_CELLS;
    int cell = index % BODY_CELLS;
    const uint8_t *codes = reg + anchors[anchor].id * DELTA_COUNT * BODY_CELLS + cell;
    float x = (cell % BODY_GRID + .5f) * (BODY_SIDE / BODY_GRID)
            + anchors[anchor].x * ((codes[0] - regression_zero_point) * regression_scale);
    float y = (cell / BODY_GRID + .5f) * (BODY_SIDE / BODY_GRID)
            + anchors[anchor].y * ((codes[BODY_CELLS] - regression_zero_point) * regression_scale);
    float w = 5.0f * anchors[anchor].x * exp_delta[codes[2 * BODY_CELLS]];
    float h = 5.0f * anchors[anchor].y * exp_delta[codes[3 * BODY_CELLS]];
    return (struct box){x - w, y - h, x + w, y + h};
}

static int overlaps(struct box a, struct box b)
{
    float x0 = a.x0 > b.x0 ? a.x0 : b.x0;
    float y0 = a.y0 > b.y0 ? a.y0 : b.y0;
    float x1 = a.x1 < b.x1 ? a.x1 : b.x1;
    float y1 = a.y1 < b.y1 ? a.y1 : b.y1;
    if (x1 <= x0 || y1 <= y0)
        return 0;
    float intersection = (x1 - x0) * (y1 - y0);
    float combined = (a.x1 - a.x0) * (a.y1 - a.y0) +
                     (b.x1 - b.x0) * (b.y1 - b.y0) - intersection;
    return intersection / combined >= .35f;
}

static int clip_pixel(float edge, int size)
{
    if (edge <= 0)
        return 0;
    if (edge >= (float)size)
        return size;
    return (int)edge;
}

static int project_box(struct box box, const struct letterbox *geom,
                       int width, int height, float score, struct region *region)
{
    float x0 = (box.x0 - geom->offset[0]) * width / geom->raster[0];
    float x1 = (box.x1 - geom->offset[0]) * width / geom->raster[0];
    float y0 = (box.y0 - geom->offset[1]) * height / geom->raster[1];
    float y1 = (box.y1 - geom->offset[1]) * height / geom->raster[1];
    float center_x = (x0 + x1) * .5f, center_y = (y0 + y1) * .5f;
    if (center_x < 0 || center_x >= width || center_y < 0 || center_y >= height)
        return 0;

    float width_margin = (x1 - x0) * .1f;
    float height_margin = (y1 - y0) * .1f;
    region->box[0] = clip_pixel(floorf(x0), width);
    region->box[1] = clip_pixel(floorf(y0), height);
    region->box[2] = clip_pixel(ceilf(x1), width);
    region->box[3] = clip_pixel(ceilf(y1), height);
    region->crop[0] = clip_pixel(floorf(x0 - width_margin), width);
    region->crop[1] = clip_pixel(floorf(y0 - height_margin), height);
    region->crop[2] = clip_pixel(ceilf(x1 + width_margin), width);
    region->crop[3] = clip_pixel(ceilf(y1 + height_margin), height);
    region->score = score;
    memset(region->peaks, 0, sizeof(region->peaks));
    return 1;
}

int propose(const uint8_t *cls, const uint8_t *reg, int width, int height,
            struct region *out, int capacity)
{
    struct letterbox geom = letterbox(width, height, BODY_SIDE);
    float exp_diff[CODE_COUNT], exp_delta[CODE_COUNT];
    for (int i = 0; i < CODE_COUNT; i++) {
        /* The class zero point cancels when subtracting the maximum logit. */
        exp_diff[i] = expf(-i * class_scale);
        exp_delta[i] = expf(.2f * ((i - regression_zero_point) * regression_scale));
    }

    /* Store eligible indices as bits so the guest needs no heap or large stack. */
    uint8_t active[CANDIDATE_COUNT / 8] = {0};
    for (int i = 0; i < CANDIDATE_COUNT; i++) {
        if (bird_score(cls, i, exp_diff) >= .85f)
            active[i / 8] |= 1 << (i % 8);
    }

    int count = 0;
    while (count < capacity) {
        int best = -1;
        float score = 0.0f;
        for (int i = 0; i < CANDIDATE_COUNT; i++) {
            if (active[i / 8] & (1 << (i % 8))) {
                float value = bird_score(cls, i, exp_diff);
                if (value > score) {
                    best = i;
                    score = value;
                }
            }
        }
        if (best < 0)
            break;

        struct box picked = decode_box(reg, best, exp_delta);
        active[best / 8] &= ~(1 << (best % 8));
        for (int i = 0; i < CANDIDATE_COUNT; i++) {
            if ((active[i / 8] & (1 << (i % 8))) &&
                overlaps(picked, decode_box(reg, i, exp_delta)))
                active[i / 8] &= ~(1 << (i % 8));
        }
        /* Apply NMS in the model raster before discarding centers in padding. */
        count += project_box(picked, &geom, width, height, score, &out[count]);
    }
    return count;
}

void locate(const uint8_t *heatmap, struct region *r)
{
    int width = r->crop[2] - r->crop[0], height = r->crop[3] - r->crop[1];
    struct letterbox geom = letterbox(width, height, EYE_SIDE);
    memset(r->peaks, 0, sizeof(r->peaks));
    for (int channel = 0; channel < 3; channel++) {
        const uint8_t *plane = heatmap + channel * EYE_CELLS;
        int peak = 0;
        for (int i = 1; i < EYE_CELLS; i++) {
            if (plane[i] > plane[peak])
                peak = i;
        }
        int x = (peak % EYE_GRID) * (EYE_SIDE / EYE_GRID) + 2 - geom.offset[0];
        int y = (peak / EYE_GRID) * (EYE_SIDE / EYE_GRID) + 2 - geom.offset[1];
        if (plane[peak] && x >= 0 && x < geom.raster[0] && y >= 0 && y < geom.raster[1]) {
            r->peaks[channel][0] = r->crop[0] + (int)floorf((float)x * width / geom.raster[0]);
            r->peaks[channel][1] = r->crop[1] + (int)floorf((float)y * height / geom.raster[1]);
            r->peaks[channel][2] = plane[peak];
        }
    }
}
