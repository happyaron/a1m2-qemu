/* Experimental CamCore register timing for the ILCE-1M2 frame source.
 * The CP drives these ports. The model supplies interrupts and busy-bit
 * lifetimes only. It does not synthesize firmware callbacks or image DMA. */

#define PIG_START BIT(26)
#define PIG_END   BIT(27)
#define PIG_BITS  (PIG_START | PIG_END)
#define PIG_STATUS (0x68 / 4)
#define PIG_MASK   (0x70 / 4)
#define CAM_HEAD   (0x410 / 4)

typedef struct {
    hwaddr base, port;
    CpRegs *regs, *aif;
} CamLayer;

/* Three levels per camera. The ISR at 0x26fe18/58 scans all three. */
static CamLayer cp_layers[] = {
    { 0xf3410000, 0xf3411000 }, { 0xf3820000, 0xf3822000 },
    { 0xf3830000, 0xf3832000 }, { 0xf3510000, 0xf3511000 },
    { 0xf3920000, 0xf3922000 }, { 0xf3930000, 0xf3932000 },
};
/* Auxiliary AIF channels started by the CP alongside the camera heads.
 * Only consume observed port controls, never infer PIG events from them. */
static struct {
    hwaddr base;
    unsigned offsets[5];
    CpRegs *regs;
} cp_cam_aux[] = {
    { 0xf3858000, { 0x200, 0x280, 0x300, 0x380 } }, /* CAMTDL2 */
    { 0xf3580000, { 0x200, 0x280 } },               /* FOPD read */
    { 0xf3582000, { 0x200, 0x300, 0x400 } },        /* FOPD write */
    { 0xf35a1000, { 0x200 } },                      /* PRC0 */
};
static qemu_irq cp_cam_irq[2];
static QEMUTimer *cp_cam_end;
static unsigned cp_cam_active;

static void cp_camcore_bind(CpRegs *s)
{
    for (unsigned i = 0; i < ARRAY_SIZE(cp_layers); i++) {
        CamLayer *layer = &cp_layers[i];

        if (s->base == layer->port) {
            layer->aif = s;
        } else if (s->base == layer->base) {
            layer->regs = s;
        }
    }
    /* The board aliases CAMTDL2 to its AIF page when both are enabled. */
    hwaddr base = s->base == 0xf3a58000 ? 0xf3858000 : s->base;
    for (unsigned i = 0; i < ARRAY_SIZE(cp_cam_aux); i++) {
        if (base == cp_cam_aux[i].base) {
            cp_cam_aux[i].regs = s;
        }
    }
}

static void cp_camcore_update(unsigned camera)
{
    uint32_t pending = 0;

    for (unsigned i = 0; i < 3; i++) {
        uint32_t *r = cp_layers[3 * camera + i].regs->r;

        pending |= r[PIG_STATUS] & r[PIG_MASK];
    }
    qemu_set_irq(cp_cam_irq[camera], (pending & PIG_BITS) != 0);
}

static bool cp_camcore_write(CpRegs *s, hwaddr word, uint32_t v, uint32_t bits)
{
    if (!cp_cam_end || (word != 0x68 && word != 0x6c && word != 0x70 && word != 0x810)) {
        return false;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(cp_layers); i++) {
        if (s == cp_layers[i].regs) {
            /* 0x26c48a starts an initialization pass with +0x808[0]
             * set and waits for both GO and BUSY to drop before boot. */
            if (word == 0x810) {
                if (s->r[0x808 / 4] & 1) {
                    s->r[word / 4] = v & ~(BIT(16) | BIT(0));
                    return true;
                }
                return false;
            }
            if (word == 0x68 || word == 0x6c) {
                s->r[word / 4] &= ~bits;
            } else {
                s->r[PIG_MASK] = v;
            }
            cp_camcore_update(i / 3);
            return true;
        }
    }
    return false;
}

static void cp_camcore_finish(void *opaque)
{
    for (unsigned i = 0; i < ARRAY_SIZE(cp_layers); i++) {
        uint32_t *r = cp_layers[i].regs->r;

        if ((cp_cam_active & BIT(i)) && r[0x24 / 4]) {
            r[PIG_STATUS] |= r[PIG_MASK] & PIG_END;
        }
    }
    cp_cam_active = 0;
    cp_camcore_update(0);
    cp_camcore_update(1);
}

/* Consume only programmed run bits. AIF table 0x122a670, IIF 0x7d86f0
 * and 0x7d8720. Other control bits belong to the port configuration. */
static bool cp_camcore_take(uint32_t *word)
{
    bool running = *word & 1;

    *word &= ~1u;
    return running;
}

static void cp_camcore_frame(void)
{
    static const unsigned iif[] = { 0x810, 0x910, 0xb10, 0xc10, 0xd10, 0xf10 };
    static const unsigned ports[][6] = {
        { 0x400, 0x480 }, { 0x200, 0x380 }, { 0x200, 0x280, 0x300, 0x380, 0x480 },
    };

    for (unsigned i = 0; i < ARRAY_SIZE(iif); i++) {
        cp_camcore_take(&cp_sgc1->r[iif[i] / 4]);
    }
    for (unsigned i = 0; i < ARRAY_SIZE(cp_cam_aux); i++) {
        if (!cp_cam_aux[i].regs || (cp_frame_board->prc && cp_cam_aux[i].base == 0xf35a1000)) {
            continue;
        }
        for (unsigned j = 0; cp_cam_aux[i].offsets[j]; j++) {
            unsigned off = cp_cam_aux[i].offsets[j];
            cp_camcore_take(&cp_cam_aux[i].regs->r[off / 4]);
        }
    }
    for (unsigned i = 0; i < ARRAY_SIZE(cp_layers); i++) {
        CamLayer *layer = &cp_layers[i];
        uint32_t *r = layer->regs->r;
        bool go = i % 3 != 1 && cp_camcore_take(&r[CAM_HEAD]);
        bool transfer = false;

        if (i % 3 == 1) {
            cp_camcore_take(&r[0x610 / 4]);
            cp_camcore_take(&r[0x910 / 4]);
        } else if (i % 3 == 2) {
            cp_camcore_take(&r[0x810 / 4]);
            cp_camcore_take(&r[0xb10 / 4]);
        }
        if (layer->aif) {
            for (unsigned j = 0; ports[i % 3][j]; j++) {
                transfer |= cp_camcore_take(&layer->aif->r[ports[i % 3][j] / 4]);
            }
        }
        if (transfer && (go || i % 3 == 1) && !(r[PIG_STATUS] & PIG_BITS)) {
            cp_cam_active |= BIT(i);
            if (r[0x20 / 4]) {
                r[PIG_STATUS] |= r[PIG_MASK] & PIG_START;
            }
        }
    }
    if (cp_cam_active) {
        cp_camcore_update(0);
        cp_camcore_update(1);
        /* Synthetic separation between start and end in virtual time. */
        timer_mod(cp_cam_end, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 100000);
    }
}

static MemoryRegion *cp_create_regs(MemoryRegion *sysmem, const char *name,
                                    hwaddr base, hwaddr size, bool setclr);

static void cp_camcore_init(MemoryRegion *sysmem, DeviceState *gic, SonyA6700CpState *s)
{
    A6700SnapBlob *blob;

    for (unsigned i = 0; i < ARRAY_SIZE(cp_layers); i++) {
        g_autofree char *name = g_strdup_printf("cp-camcore-%d", i);

        if (i % 3 != 0 || i / 3 >= s->rdcl0_groups) {
            cp_create_regs(sysmem, name, cp_layers[i].base, 0x1000, false);
        }
    }
    cp_cam_irq[0] = qdev_get_gpio_in(gic, 50 - 32);
    cp_cam_irq[1] = qdev_get_gpio_in(gic, 51 - 32);
    cp_cam_end = timer_new_ns(QEMU_CLOCK_VIRTUAL, cp_camcore_finish, NULL);
    blob = a6700_snap_register("cp-camcore", 0, &cp_cam_active, sizeof(cp_cam_active));
    a6700_snap_timer(blob, cp_cam_end);
}
