/* Experimental PRC0 for the Movie P capture path. Dimensions, pitch,
 * destinations and the interrupt protocol come from the guest. UYVY,
 * vertical resampling and 100 us latency are test assumptions. */
#define PRC_DONE BIT(1)
#define PRC_STATUS (0x04 / 4)
#define PRC_MASK (0x08 / 4)
#define PRC_GO (0x110 / 4)
#define PRC_DEST (0x128 / 4)
#define PRC_PORT_GO (0x200 / 4)

static CpRegs *cp_prc_regs, *cp_prc_port;
static QEMUTimer *cp_prc_timer;
static qemu_irq cp_prc_irq;
static struct {
    uint64_t sequence, completed;
    uint32_t base;
} cp_prc;

/* Five descriptors written at 0x282e10..0x282fae. The three rotating
 * buffer sets use the same byte offsets. Only the active rows are DMA'd. */
static const struct {
    unsigned offset, pitch;
} prc_levels[] = {
    { 0, 1280 }, { 0x96000, 640 }, { 0xbb800, 384 },
    { 0xc6c00, 256 }, { 0xca800, 128 },
};

static void cp_prc_update(void)
{
    uint32_t *r = cp_prc_regs->r;

    qemu_set_irq(cp_prc_irq, (r[PRC_STATUS] & r[PRC_MASK]) != 0);
}

static bool cp_prc_ready(void)
{
    uint32_t *r = cp_prc_regs->r;

    return (r[0x100 / 4] & r[0x108 / 4] & r[0x124 / 4] & r[PRC_GO] & 1) &&
           (r[0x120 / 4] & 0xff03ff) == 0xa00168 && r[0x13c / 4] == 0x1f &&
           (cp_prc_port->r[PRC_PORT_GO] & 1) && !(r[PRC_STATUS] & PRC_DONE);
}

static void cp_prc_scale(const uint8_t *rgb, uint8_t *dst, unsigned level)
{
    unsigned width = 640 >> level, height = 360 >> level;

    for (unsigned y = 0; y < height; y++) {
        unsigned sy = (2 * y + 1) * 480 / (2 * height);
        uint8_t *out = dst + y * prc_levels[level].pitch;

        for (unsigned x = 0; x < width; x += 2) {
            int red = 0, green = 0, blue = 0;

            for (unsigned i = 0; i < 2; i++) {
                unsigned sx = (2 * (x + i) + 1) * 640 / (2 * width);
                const uint8_t *p = rgb + 3 * (sy * 640 + sx);

                red += p[0];
                green += p[1];
                blue += p[2];
                out[2 * i + 1] = 16 + ((66*p[0] + 129*p[1] + 25*p[2] + 128) >> 8);
            }
            out[0] = 128 + ((-38*red - 74*green + 112*blue + 256) >> 9);
            out[2] = 128 + ((112*red - 94*green - 18*blue + 256) >> 9);
            out += 4;
        }
    }
}

static void cp_prc_complete(void *opaque)
{
    uint32_t *r = cp_prc_regs->r;
    hwaddr dest[ARRAY_SIZE(prc_levels)];
    const uint8_t *rgb;
    g_autofree uint8_t *pixels = NULL;

    if (!cp_prc_ready()) {
        return;
    }
    r[PRC_GO] &= ~1u;
    cp_prc_port->r[PRC_PORT_GO] &= ~1u;
    for (unsigned i = 0; i < ARRAY_SIZE(prc_levels); i++) {
        hwaddr addr = (hwaddr)cp_prc.base + prc_levels[i].offset;
        size_t bytes = prc_levels[i].pitch * (360 >> i);

        if (r[PRC_DEST + i] != addr || !cp_frame_ram(addr, bytes, &dest[i])) {
            return;
        }
    }
    rgb = cp_frame_at(cp_frame_board, cp_prc.sequence);
    pixels = g_malloc(1280 * 360);
    for (unsigned i = 0; i < ARRAY_SIZE(prc_levels); i++) {
        size_t bytes = prc_levels[i].pitch * (360 >> i);

        memset(pixels, 0, bytes);
        cp_prc_scale(rgb, pixels, i);
        if (address_space_write(&address_space_memory, dest[i], MEMTXATTRS_UNSPECIFIED,
                                pixels, bytes) != MEMTX_OK) {
            return;
        }
        if (i == 0 && (cp_prc.completed < 64 || is_power_of_2(cp_prc.completed + 1))) {
            g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256, pixels, bytes);

            error_printf("cp-prc-plane: host_us=%" PRId64 " sequence=%" PRIu64
                         " base=0x%x bytes=%zu sha256=%s\n", g_get_monotonic_time(),
                         cp_prc.sequence, cp_prc.base, bytes, sha);
        }
    }
    cp_prc.completed++;
    if (cp_prc.completed <= 8 || is_power_of_2(cp_prc.completed)) {
        error_printf("cp-prc: completed=%" PRIu64 " sequence=%" PRIu64
                     " base=0x%x\n", cp_prc.completed, cp_prc.sequence, cp_prc.base);
    }
    r[PRC_STATUS] |= PRC_DONE;
    cp_prc_update();
}

static bool cp_prc_write(hwaddr word, uint32_t v, uint32_t bits)
{
    uint32_t *r = cp_prc_regs->r;

    switch (word) {
    case 0x04:
        r[PRC_STATUS] &= ~bits;
        cp_prc_update();
        return true;
    case 0x08:
        r[PRC_MASK] = v & 0xf;
        cp_prc_update();
        return true;
    case 0x110:
        r[PRC_GO] = v;
        if (!(v & 1)) {
            timer_del(cp_prc_timer);
        } else if ((bits & 1) && !timer_pending(cp_prc_timer) && cp_prc_ready() &&
                   cp_frame_board->frame_sequence != cp_prc.sequence) {
            cp_prc.base = r[PRC_DEST];
            cp_prc.sequence = cp_frame_board->frame_sequence;
            timer_mod(cp_prc_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 100000);
        }
        return true;
    default:
        return false;
    }
}

static void cp_prc_init(MemoryRegion *sysmem, DeviceState *gic)
{
    MemoryRegion *mr;
    A6700SnapBlob *blob;

    if (!cp_frame_board || !cp_frame_board->frame_file || !cp_prc_port) {
        error_report("cp-prc needs a frame source and cp-prc-ports");
        exit(1);
    }
    mr = cp_create_regs(sysmem, "cp-prc", 0xf35a0000, 0x1000, false);
    cp_prc_regs = container_of(mr, CpRegs, mr);
    cp_prc_irq = qdev_get_gpio_in(gic, 117 - 32);
    cp_prc_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cp_prc_complete, NULL);
    blob = a6700_snap_register("cp-prc", 0, &cp_prc, sizeof(cp_prc));
    a6700_snap_timer(blob, cp_prc_timer);
}
