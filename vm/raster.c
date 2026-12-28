#include "raster.h"

enum { PRECISION_BITS = 22, PRECISION = 1 << PRECISION_BITS, MAX_INPUT_SIDE = 640 };

struct filter {
    double scale;
    double support;
    double inverse_support;
    int input_size;
};

static struct filter bilinear(int input_size, int output_size)
{
    double scale = (double)input_size / output_size;
    double support = scale < 1.0 ? 1.0 : scale;
    return (struct filter){scale, support, 1.0 / support, input_size};
}

static int coefficients(struct filter filter, int output, int *first,
                        int weights[MAX_INPUT_SIDE])
{
    double center = (output + 0.5) * filter.scale;
    int start = (int)(center - filter.support + 0.5);
    int end = (int)(center + filter.support + 0.5);
    start = start < 0 ? 0 : start;
    end = end > filter.input_size ? filter.input_size : end;
    *first = start;

    /* Pillow widens the triangle when reducing, then normalizes the taps
     * inside the crop and rounds each tap to 22 fractional bits. */
    double raw[MAX_INPUT_SIDE];
    double total = 0.0;
    for (int i = start; i < end; ++i) {
        double distance = (i - center + 0.5) * filter.inverse_support;
        double magnitude = distance < 0.0 ? -distance : distance;
        raw[i - start] = magnitude < 1.0 ? 1.0 - magnitude : 0.0;
        total += raw[i - start];
    }

    int count = end - start;
    for (int i = 0; i < count; ++i) {
        weights[i] = (int)(raw[i] / total * PRECISION + 0.5);
    }
    return count;
}

static uint8_t sample(const uint8_t *pixels, int stride,
                      const int *weights, int count)
{
    int sum = PRECISION / 2;
    for (int i = 0; i < count; ++i) {
        sum += pixels[i * stride] * weights[i];
    }
    return (uint8_t)(sum >> PRECISION_BITS);
}

static int fitted_dimension(double size)
{
    /* Python round() uses the nearest even integer for a half. */
    int rounded = (int)size;
    double fractional = size - rounded;
    if (fractional > 0.5 || (fractional == 0.5 && rounded % 2)) {
        ++rounded;
    }
    return rounded > 0 ? rounded : 1;
}

void raster(const uint8_t *rgb, int width, int height, const int box[4],
            int side, uint8_t *chw)
{
    (void)height;
    int crop_width = box[2] - box[0];
    int crop_height = box[3] - box[1];
    int longest = crop_width > crop_height ? crop_width : crop_height;
    double ratio = (double)side / longest;
    int resized_width = fitted_dimension(crop_width * ratio);
    int resized_height = fitted_dimension(crop_height * ratio);
    int left = (side - resized_width) / 2;
    int top = (side - resized_height) / 2;

    uint8_t horizontal[3][crop_height * resized_width];
    int weights[MAX_INPUT_SIDE];
    struct filter xfilter = bilinear(crop_width, resized_width);
    struct filter yfilter = bilinear(crop_height, resized_height);
    for (int x = 0; x < resized_width; ++x) {
        int first;
        int count = coefficients(xfilter, x, &first, weights);
        for (int y = 0; y < crop_height; ++y) {
            const uint8_t *pixels = rgb + ((box[1] + y) * width + box[0] + first) * 3;
            for (int c = 0; c < 3; ++c) {
                horizontal[c][y * resized_width + x] = sample(pixels + c, 3, weights, count);
            }
        }
    }

    int plane_size = side * side;
    for (int i = 0; i < 3 * plane_size; ++i) {
        chw[i] = 128;
    }
    for (int y = 0; y < resized_height; ++y) {
        int first;
        int count = coefficients(yfilter, y, &first, weights);
        for (int c = 0; c < 3; ++c) {
            uint8_t *dst = chw + c * plane_size + (top + y) * side + left;
            for (int x = 0; x < resized_width; ++x) {
                dst[x] = sample(&horizontal[c][first * resized_width + x], resized_width,
                                weights, count);
            }
        }
    }
}
