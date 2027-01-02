/* Synthetic CAM0 metering for the ILCE-1M2 4.00 CP machine.
 * Included after the SA interrupt model and frame source in sony-a6700-cp.c.
 * Only the paired core commands with the observed CAM0 bank layout are
 * supported. Latency and simultaneous completion are experimental.
 */
#include "opd_grid.h"

#define OPD_PARAMS   (0x098 / 4)
#define OPD_RESULTS  (0x09c / 4)
#define OPD_STATUS   (0x0b8 / 4)
#define OPD_CORES    (BIT(1) | BIT(2))

static CpRegs *cp_sa_apb;
static QEMUTimer *cp_opd_timer;
static struct {
    uint32_t commands;
    uint8_t mask[2];
    uint32_t param_word;
    uint32_t result_word;
    uint64_t sequence;
    uint64_t completed;
    uint8_t records[99 * 12];
} cp_opd;

/* Resolve only complete, directly writable regions in CP RAM. */
static bool cp_frame_ram(hwaddr addr, size_t size, hwaddr *pa)
{
    hwaddr offset, len = size;
    MemoryRegion *mr;

    if (addr >= 0x100000000ULL && addr + size <= 0x140000000ULL) {
        addr -= 0x80000000ULL;
    } else if (!addr || addr + size > 0x40000000) {
        return false;
    }
    RCU_READ_LOCK_GUARD();
    mr = address_space_translate(&address_space_memory, addr, &offset, &len,
                                 true, MEMTXATTRS_UNSPECIFIED);
    if (len < size || !memory_region_is_ram(mr) ||
        !memory_access_is_direct(mr, true, MEMTXATTRS_UNSPECIFIED)) {
        return false;
    }
    *pa = addr;
    return true;
}

static bool cp_opd_ram(uint32_t word, size_t size, hwaddr *pa)
{
    return cp_frame_ram((hwaddr)word << 2, size, pa);
}

static void cp_opd_complete(void *opaque)
{
    uint32_t *apb = cp_sa_apb->r;
    hwaddr output;

    cp_opd.commands = 0;
    if (!(cp_sa->regs->r[0] & 1) || apb[OPD_PARAMS] != cp_opd.param_word ||
        apb[OPD_RESULTS] != cp_opd.result_word ||
        !cp_opd_ram(cp_opd.result_word, sizeof(cp_opd.records), &output) ||
        address_space_write(&address_space_memory, output, MEMTXATTRS_UNSPECIFIED,
                            cp_opd.records, sizeof(cp_opd.records)) != MEMTX_OK) {
        return;
    }
    /* The guest owns the final sequence, validity bytes and EC state.
     * Publish the raw brightness plane before either bank can interrupt. */
    apb[OPD_STATUS] = (apb[OPD_STATUS] & 0xffff0000u) | 0x1000;
    cp_sa->factor[2] |= 1;
    cp_sa->factor[3] |= 1;
    cp_sa_update(cp_sa);
    ++cp_opd.completed;
    if (cp_opd.completed <= 64 || is_power_of_2(cp_opd.completed)) {
        g_autofree char *hash = g_compute_checksum_for_data(
            G_CHECKSUM_SHA256, cp_opd.records, sizeof(cp_opd.records));

        error_printf("cp-opd: completed=%" PRIu64 " sequence=%" PRIu64
                     " output=0x%" HWADDR_PRIx " sha256=%s host_us=%" G_GINT64_FORMAT
                     " masks=%u,%u\n", cp_opd.completed, cp_opd.sequence, output, hash,
                     g_get_monotonic_time(), cp_opd.mask[0], cp_opd.mask[1]);
    }
}

static void cp_opd_command(uint32_t bits)
{
    uint32_t *apb;
    uint8_t geometry[0x2a];
    hwaddr params, output;
    SonyA6700CpState *s = cp_frame_board;

    if (!cp_opd_timer || !(bits & OPD_CORES)) {
        return;
    }
    cp_sa->regs->r[0x0c / 4] &= ~OPD_CORES;
    if (timer_pending(cp_opd_timer)) {
        return;
    }
    /* In polling mode the CP reads +0x10b8 and resubmits without an
     * interrupt acknowledgment. Keep masked factors latched for W1C. */
    for (unsigned i = 0; i < 2; i++) {
        unsigned bank = 2 + i;
        cp_opd.mask[i] = cp_sa->regs->r[(cp_sa_bank[bank] + 8) / 4];
        if (cp_sa->factor[bank] & cp_opd.mask[i]) {
            cp_opd.commands = 0;
            return;
        }
    }
    apb = cp_sa_apb->r;
    if (!(cp_sa->regs->r[0] & 1) || !s->frame_sequence ||
        !(s->frame_events & 1)) {
        cp_opd.commands = 0;
        return;
    }
    if (!cp_opd.commands || cp_opd.param_word != apb[OPD_PARAMS] ||
        cp_opd.result_word != apb[OPD_RESULTS] ||
        cp_opd.sequence != s->frame_sequence) {
        cp_opd.commands = 0;
        cp_opd.param_word = apb[OPD_PARAMS];
        cp_opd.result_word = apb[OPD_RESULTS];
        cp_opd.sequence = s->frame_sequence;
        apb[OPD_STATUS] &= 0xffff0000u;
    }
    cp_opd.commands |= bits & OPD_CORES;
    if (cp_opd.commands != OPD_CORES) {
        return;
    }
    cp_opd.commands = 0;
    if (!cp_opd_ram(cp_opd.param_word, sizeof(geometry), &params) ||
        !cp_opd_ram(cp_opd.result_word, sizeof(cp_opd.records), &output) ||
        output != params + 0x100 ||
        address_space_read(&address_space_memory, params, MEMTXATTRS_UNSPECIFIED,
                           geometry, sizeof(geometry)) != MEMTX_OK ||
        !a1m2_opd_grid(cp_frame_rgb(s), geometry, cp_opd.records)) {
        return;
    }
    timer_mod(cp_opd_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + CP_SA_DELAY_NS);
}

static void cp_opd_init(void)
{
    A6700SnapBlob *blob;

    cp_opd_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cp_opd_complete, NULL);
    blob = a6700_snap_register("cp-frame-opd", 0, &cp_opd, sizeof(cp_opd));
    a6700_snap_timer(blob, cp_opd_timer);
}
