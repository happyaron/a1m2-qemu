/* RGB replay client for the disposable ILCE-1M2 Linux guest.
 * Link against the guest libraries, without depending on a Linux sysroot. */
#include <stdint.h>
#include <string.h>
#include "raster.h"
#include "vision.h"

extern int open(const char *, int, ...);
extern long pread(int, void *, unsigned long, long);
extern long pwrite(int, const void *, unsigned long, long);
extern long write(int, const void *, unsigned long);
extern int usleep(unsigned);
extern void _exit(int) __attribute__((noreturn));

enum { W = 640, H = 480, LIMIT = 8, EYE = 128*128*3, BODY = 320*320*3,
       HEAT = 3*32*32, PAGE = 4096, DIRECT_RDWR = 0200000 | 2 };
/* The producer always commits the first sector after the whole payload.
 * Each message transfers ownership of the buffer to the other process. */
enum { START = 1, SLOT8, NEXT, SLOT7, FRAME, TENSOR, LOGITS, CROPS, MAPS, RESULT, STOP, DONE };
struct header {
    uint32_t state, length, count, frame;
    struct region regions[LIMIT];
};
_Static_assert(sizeof(struct region) == 72, "Unexpected region layout");
static union {
    struct header h;
    uint8_t bytes[PAGE];
} msg __attribute__((aligned(PAGE)));
static uint8_t data[4 << 20] __attribute__((aligned(PAGE)));
static uint8_t pixels[W * H * 3];
static struct region boxes[LIMIT];
static int bus;

static void fail(const char *why)
{
    write(2, why, strlen(why));
    write(2, "\n", 1);
    _exit(1);
}

static int padded(int size)
{
    return (size + 511) & ~511;
}

static void send(int state, int length, int count)
{
    if (length && pwrite(bus, data, padded(length), PAGE) != padded(length))
        fail("VMCAM payload write failed");
    msg.h.length = length;
    msg.h.state = state;
    msg.h.count = count;
    if (pwrite(bus, msg.bytes, PAGE, 0) != PAGE)
        fail("VMCAM header write failed");
}

static int receive(uint32_t state, uint32_t length)
{
    uint32_t previous = msg.h.state;
    for (int i = 0; i < 12000; ++i) {
        if (pread(bus, msg.bytes, PAGE, 0) != PAGE)
            fail("VMCAM header read failed");
        if (msg.h.state == STOP)
            return 0;
        if (msg.h.state == state) {
            if (msg.h.length != length)
                fail("VMCAM wrong message size");
            if (length && pread(bus, data, padded(length), PAGE) != padded(length))
                fail("VMCAM payload read failed");
            return 1;
        }
        if (msg.h.state != previous)
            fail("VMCAM unexpected request");
        usleep(20000);
    }
    fail("VMCAM host response timeout");
    return 0;
}

static void graph(int fd, int offset, int length, int state)
{
    if (pread(fd, data, length, offset) != length)
        fail("VMCAM could not read default.nab");
    send(state, length, 0);
}

static void pixel(int x, int y, const uint8_t color[3])
{
    if (x >= 0 && x < W && y >= 0 && y < H)
        memcpy(pixels + (y * W + x) * 3, color, 3);
}

static void draw(const struct region *r)
{
    const uint8_t green[3] = {59, 255, 120};
    const uint8_t colors[3][3] = {{255, 213, 39}, {48, 216, 255}, {255, 88, 165}};
    const int *b = r->box;
    for (int i = 0; i < 2; ++i) {
        for (int x = b[0]; x < b[2]; ++x) {
            pixel(x, b[1]+i, green);
            pixel(x, b[3]-1-i, green);
        }
        for (int y = b[1]; y < b[3]; ++y) {
            pixel(b[0]+i, y, green);
            pixel(b[2]-1-i, y, green);
        }
    }
    for (int k = 0; k < 3; ++k) {
        const int *p = r->peaks[k];
        if (!p[2])
            continue;
        for (int i = -4; i <= 4; ++i) {
            pixel(p[0]+i, p[1], colors[k]);
            pixel(p[0], p[1]+i, colors[k]);
        }
    }
}

void _start(void)
{
    int nab = open("/usr/data/ai_dict/default/default.nab", 0);
    bus = open("/setting/frames.bin", DIRECT_RDWR);
    if (bus < 0 || nab < 0)
        fail("VMCAM open failed");
    if (receive(START, 0)) {
        graph(nab, BODY_OFFSET, BODY_SIZE, SLOT8);
        if (receive(NEXT, 0)) {
            graph(nab, EYE_OFFSET, EYE_SIZE, SLOT7);
            while (receive(FRAME, sizeof(pixels))) {
                memcpy(pixels, data, sizeof(pixels));
                const int full[] = {0, 0, W, H};
                raster(pixels, W, H, full, 320, data);
                send(TENSOR, BODY, 0);
                if (!receive(LOGITS, 48000+38400))
                    break;
                memset(boxes, 0, sizeof(boxes));
                int count = propose(data, data+48000, W, H, boxes, LIMIT);
                if (count) {
                    for (int i = 0; i < count; ++i)
                        raster(pixels, W, H, boxes[i].crop, 128, data + i*EYE);
                    send(CROPS, count*EYE, count);
                    if (!receive(MAPS, count*HEAT))
                        break;
                    for (int i = 0; i < count; ++i) {
                        locate(data + i*HEAT, &boxes[i]);
                        draw(&boxes[i]);
                    }
                }
                memcpy(msg.h.regions, boxes, sizeof(boxes));
                memcpy(data, pixels, sizeof(pixels));
                send(RESULT, sizeof(pixels), count);
            }
        }
    }
    send(DONE, 0, 0);
    write(1, "VMCAM_OK\n", 9);
    _exit(0);
}
