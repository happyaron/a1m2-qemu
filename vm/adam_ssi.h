/* CP 4.00 legacy Adam SPI, SSI channel 0. Command writes and bounded reply reads.
 * CP 0x163860, 0x16397c, 0x163d2c use P0.7 for three handshakes.
 * Each request is answered by a modeled GPIO4 edge after 20 us. */
static bool cp_adam_ssi_source(uint32_t addr, uint32_t bytes, uint8_t *dest);
static void cp_adam_job_read(void);

static struct {
    uint32_t regs[0x100 / 4];
    uint8_t header[16], payload[16];
    unsigned count;
    enum { SSI_IDLE, SSI_HEADER, SSI_PAYLOAD, SSI_STATUS } phase;
    uint8_t staging[0xca0];
    uint32_t rx_bytes;
    bool rx_armed;
    bool high, staged, receipt_ready;
} adam_ssi;
static qemu_irq adam_ssi_ready, adam_ssi_dma_irq[2];
static QEMUTimer *adam_ssi_timer;
static uint32_t *adam_ssi_dma0;

static void adam_ssi_dma_done(uint32_t *r, unsigned bank)
{
    unsigned channel = bank ? 1 : 3;
    uint32_t bit = BIT(channel);
    uint32_t *ch = r + (0x100 + 0x20 * channel) / 4;

    ch[4] &= ~1u;
    ch[3] &= ~0xfffu;
    r[0] |= bit;
    r[1] |= bit;
    qemu_irq_raise(adam_ssi_dma_irq[bank]);
}

static void adam_ssi_edge(void *opaque)
{
    qemu_irq_pulse(adam_ssi_ready);
}

static void adam_ssi_request(void *opaque, int n, int level)
{
    if (cp_adam.phase != ADAM_WAKE || cp_adam.reply_pending) {
        return;
    }
    if (level) {
        adam_ssi.high = true;
        return;
    }
    if (!adam_ssi.high) {
        return;
    }
    adam_ssi.high = false;
    switch (adam_ssi.phase) {
    case SSI_IDLE:
        cp_adam_io_flush();
        adam_ssi.receipt_ready = false;
        adam_ssi.phase = SSI_HEADER;
        break;
    case SSI_HEADER:
        error_printf("adam-ssi: header %08x %08x %08x %08x bytes=%u\n",
                     ldl_le_p(adam_ssi.header), ldl_le_p(adam_ssi.header + 4),
                     ldl_le_p(adam_ssi.header + 8), ldl_le_p(adam_ssi.header + 12),
                     adam_ssi.count);
        if (adam_ssi.count != 16 || ldl_le_p(adam_ssi.header + 12)) {
            return;
        }
        adam_ssi.rx_bytes = 0;
        if (ldl_le_p(adam_ssi.header) == 0x500) {
            uint32_t nbytes = ldl_le_p(adam_ssi.header + 8);

            if (nbytes > sizeof(adam_ssi.staging) ||
                !cp_adam_ssi_source(ldl_le_p(adam_ssi.header + 4), nbytes, adam_ssi.staging)) {
                return;
            }
            adam_ssi.rx_bytes = nbytes;
        } else if (ldl_le_p(adam_ssi.header) != 0x501 ||
                   ldl_le_p(adam_ssi.header + 4) != CP_ADAM_FE_BASE ||
                   ldl_le_p(adam_ssi.header + 8) != 16) {
            return;
        }
        adam_ssi.phase = SSI_PAYLOAD;
        break;
    case SSI_PAYLOAD:
        if (adam_ssi.rx_bytes) {
            if (adam_ssi.count != adam_ssi.rx_bytes || adam_ssi.staged) {
                return;
            }
            cp_adam_job_read();
            adam_ssi.phase = SSI_STATUS;
            break;
        }
        if (adam_ssi.count != 16) {
            error_printf("adam-ssi: incomplete payload bytes=%u\n", adam_ssi.count);
            return;
        }
        memcpy(cp_adam_fe, adam_ssi.payload, 16);
        cp_adam.command_ready = true;
        cp_adam.reply_ready = false;
        error_printf("adam-stub: command %08x %08x %08x %08x\n",
                     ldl_le_p(cp_adam_fe), ldl_le_p(cp_adam_fe + 4),
                     ldl_le_p(cp_adam_fe + 8), ldl_le_p(cp_adam_fe + 12));
        adam_ssi.phase = SSI_STATUS;
        break;
    case SSI_STATUS:
        return;
    }
    adam_ssi.count = 0;
    error_printf("adam-ssi: request phase=%u\n", adam_ssi.phase);
    timer_mod(adam_ssi_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 20000);
}

static uint64_t adam_ssi_read(void *opaque, hwaddr off, unsigned size)
{
    if (off == 0x28) {
        /* TX not full, TX empty, RX not empty for the transport receipt. */
        return 6 | (adam_ssi.phase == SSI_STATUS ? 8 : 0);
    }
    if (off == 0x60 && adam_ssi.phase == SSI_STATUS) {
        /* The driver at 0x163d8e checks word 3. This is the bus result,
         * independent of the command worker and its P17.0 completion. */
        adam_ssi.count += 2;
        if (adam_ssi.count == 16) {
            adam_ssi.phase = SSI_IDLE;
            adam_ssi.receipt_ready = true;
            error_printf("adam-ssi: receipt bytes=16\n");
        }
        return 0;
    }
    return adam_ssi.regs[off / 4];
}

static void adam_ssi_write(void *opaque, hwaddr off, uint64_t value, unsigned size)
{
    if (off != 0x60) {
        adam_ssi.regs[off / 4] = value;
        return;
    }
    if (adam_ssi.phase == SSI_HEADER && adam_ssi.count < 16) {
        stw_le_p(adam_ssi.header + adam_ssi.count, value);
        adam_ssi.count += 2;
    } else if (adam_ssi.phase == SSI_PAYLOAD && adam_ssi.rx_bytes) {
        /* CmdRead starts RX DMA, then writes one dummy word for clocks. */
        if (adam_ssi.rx_armed && value == 0xff) {
            adam_ssi.rx_armed = false;
            adam_ssi.staged = true;
            adam_ssi.count = adam_ssi.rx_bytes;
            adam_ssi_dma_done(adam_ssi_dma0, 0);
        }
    } else if (adam_ssi.phase == SSI_PAYLOAD && adam_ssi.count + size <= 16) {
        stn_le_p(adam_ssi.payload + adam_ssi.count, size, value);
        adam_ssi.count += size;
    }
}

static const MemoryRegionOps adam_ssi_ops = {
    .read = adam_ssi_read,
    .write = adam_ssi_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 2, .max_access_size = 4 },
};

/* This CP driver programs the channel registers at 0xf1058000,
 * independently of the boot-time PL330 instruction streams. Channel 9
 * copies the command into scratch, then channel 3 transmits it to SSI0.
 * CP 0xc8d836 stores source, destination, and control. 0xc8dad6 starts
 * the copy. Acknowledge its terminal count via 0xc8d8d6. */
static void adam_ssi_dma(uint32_t *regs, hwaddr off, uint32_t value)
{
    unsigned bank = off >> 12;
    uint32_t *r = regs + bank * (0x1000 / 4);
    unsigned channel = bank ? 1 : 3;
    uint32_t bit = BIT(channel), bytes;
    uint32_t *ch = r + (0x100 + 0x20 * channel) / 4;

    off &= 0xfff;
    if (off == 8 && (value & bit)) {
        r[0] &= ~bit;
        r[1] &= ~bit;
        qemu_irq_lower(adam_ssi_dma_irq[bank]);
    }
    if (adam_ssi.phase != SSI_PAYLOAD || off != 0x110 + 0x20 * channel || !(value & 1)) {
        return;
    }
    bytes = (ch[3] & 0xfff) << ((ch[3] >> 18) & 7);
    error_printf("adam-ssi: DMA%u %08x -> %08x control=%08x bytes=%u\n",
                 8 * bank + channel, ch[0], ch[1], ch[3], bytes);
    if (bytes != (adam_ssi.rx_bytes ? adam_ssi.rx_bytes : 16) || ch[2]) {
        return;
    }
    if (adam_ssi.rx_bytes) {
        /* Both CP scene buffers can receive scores on alternating frames.
         * Each XED result follows its 0x2640-byte parameter block. */
        uint32_t destination = ch[1];
        bool valid = (bytes == 16 && destination == 0x0131bdc0) ||
                     (bytes == 64 && (destination == 0x0139a780 || destination == 0x0139a7c0)) ||
                     (bytes == 0x260 && destination == 0x34d8a5e0) ||
                     (bytes >= 0x220 && bytes <= 0xca0 && (bytes - 0xa0) % 0x180 == 0 &&
                      (destination == 0x34d86140 || destination == 0x34d89420));

        if (!bank && ch[0] == 0xf101c060 && ch[1] == 0xf6001800 &&
            !adam_ssi.count && (adam_ssi.regs[0x4c / 4] & 1)) {
            adam_ssi_dma0 = r;
            adam_ssi.rx_armed = true;
            return;
        }
        if (!bank || ch[0] != 0xf6001800 || !valid || !adam_ssi.staged ||
            address_space_write(&address_space_memory, destination, MEMTXATTRS_UNSPECIFIED,
                                adam_ssi.staging, bytes) != MEMTX_OK) {
            return;
        }
        adam_ssi.staged = false;
    } else if (bank && ch[0] == 0x0131bd80 && ch[1] == 0xf6001800) {
        if (address_space_read(&address_space_memory, ch[0], MEMTXATTRS_UNSPECIFIED,
                               adam_ssi.staging, bytes) != MEMTX_OK) {
            return;
        }
        adam_ssi.staged = true;
    } else if (!bank && ch[0] == 0xf6001800 && ch[1] == 0xf101c060 &&
               adam_ssi.staged && !adam_ssi.count && (adam_ssi.regs[0x4c / 4] & 2)) {
        for (unsigned i = 0; i < bytes; i += 2) {
            adam_ssi_write(NULL, 0x60, lduw_le_p(adam_ssi.staging + i), 2);
        }
        adam_ssi.staged = false;
    } else {
        return;
    }
    adam_ssi_dma_done(r, bank);
}

static void adam_ssi_create(MemoryRegion *sysmem, DeviceState *gpio, DeviceState *gic)
{
    MemoryRegion *mr = g_new0(MemoryRegion, 1);
    A6700SnapBlob *b = a6700_snap_register("cp-adam-ssi", 0, &adam_ssi, sizeof(adam_ssi));

    memory_region_init_io(mr, NULL, &adam_ssi_ops, NULL, "cp-adam-ssi", 0x100);
    memory_region_add_subregion_overlap(sysmem, 0xf101c000, mr, 2);
    adam_ssi_dma_irq[0] = qdev_get_gpio_in(gic, 0x17d - 32);
    adam_ssi_dma_irq[1] = qdev_get_gpio_in(gic, 0x183 - 32);
    adam_ssi_ready = qdev_get_gpio_in(gic, 0x124 - 32);
    adam_ssi_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, adam_ssi_edge, NULL);
    a6700_snap_timer(b, adam_ssi_timer);
    qdev_connect_gpio_out_named(gpio, "out", 7,
                                qemu_allocate_irq(adam_ssi_request, NULL, 0));
}
