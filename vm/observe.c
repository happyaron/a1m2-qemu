/* Read-only execution counters for the two CPUs in the ILCE-1M2 test VM.
 * QEMU 11.1 plugin API. No guest writes, function replacements or call injection. */
#include <glib.h>
#include <qemu-plugin.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;
enum { CODE = 24, MAX_CPU = 4 };
struct point {
    const char *side;
    const char *event;
    uint32_t address;
    uint8_t code[CODE];
    int payload_reg, words;
    bool store;
    int hits;
};
static struct point points[] = {
#include "observe-points.h"
};
struct hit {
    struct point *point;
    uint64_t pc;
};
static struct qemu_plugin_register *regs[MAX_CPU][6];
static struct qemu_plugin_register *link_reg[MAX_CPU];
static FILE *logfile;
static bool ap;
static GPtrArray *by_offset[4096];

static void init_cpu(unsigned cpu, void *unused)
{
    g_autoptr(GArray) desc = qemu_plugin_get_registers();
    if (cpu >= MAX_CPU)
        return;
    for (guint i = 0; i < desc->len; i++) {
        qemu_plugin_reg_descriptor d = g_array_index(desc, qemu_plugin_reg_descriptor, i);
        if (!ap && (!strcmp(d.name, "r14") || !strcmp(d.name, "lr")))
            link_reg[cpu] = d.handle;
        if (d.name[0] == (ap ? 'x' : 'r') && d.name[1] >= '0' &&
            d.name[1] <= '5' && d.name[2] == '\0')
            regs[cpu][d.name[1]-'0'] = d.handle;
    }
    fprintf(logfile, "# cpu %u registers %u first %s args %d\n", cpu, desc->len,
            desc->len ? g_array_index(desc, qemu_plugin_reg_descriptor, 0).name : "none",
            !!regs[cpu][0]);
    fflush(logfile);
}

static void log_hit(unsigned cpu, const struct hit *hit, uint64_t addr, uint32_t value)
{
    struct point *p = hit->point;
    g_autoptr(GByteArray) buf = g_byte_array_sized_new(64);
    if (cpu >= MAX_CPU || !qemu_plugin_read_memory_vaddr(hit->pc, buf, CODE) ||
        memcmp(p->code, buf->data, CODE))
        return;
    int n = g_atomic_int_add(&p->hits, 1) + 1;
    /* Preserve an exact final count while bounding repetitive frame events. */
    if (n > 64 && (n & (n-1)))
        return;
    uint64_t r[6] = {0};
    for (int i = 0; i < MAX(4, p->payload_reg + 1); i++) {
        g_byte_array_set_size(buf, 0);
        if (regs[cpu][i] && qemu_plugin_read_register(regs[cpu][i], buf))
            memcpy(&r[i], buf->data, MIN(sizeof(r[i]), buf->len));
        if (!ap)
            r[i] &= UINT32_MAX;
    }
    flockfile(logfile);
    fprintf(logfile, "%" G_GINT64_FORMAT " %u %s %d 0x%" PRIx64,
            g_get_monotonic_time(), cpu, p->event, n, hit->pc);
    for (int i = 0; i < 4; i++)
        fprintf(logfile, " 0x%" PRIx64, r[i]);
    if (p->store)
        fprintf(logfile, " 0x%" PRIx64 " 0x%x", addr, value);
    if (!p->words && p->payload_reg >= 4)
        fprintf(logfile, " 0x%" PRIx64, r[p->payload_reg]);
    int words = p->words;
    if (!ap && p->address == 0x89d8e6 && r[2] <= 8) {
        words = r[2] * 50;
    }
    if (words && r[p->payload_reg] &&
        qemu_plugin_read_memory_vaddr(r[p->payload_reg], buf, 4 * words)) {
        for (int i = 0; i < words; i++) {
            uint32_t value;
            memcpy(&value, buf->data + 4*i, 4);
            fprintf(logfile, " 0x%x", value);
        }
        /* Hash the result in CP memory at its callback. This also covers
         * the segmentation read, queued as type 13 and returned in state 0x24. */
        if (!ap && (p->address == 0x153e30 || p->address == 0x153e8c) && p->words == 10) {
            uint32_t job[10];
            memcpy(job, buf->data, sizeof(job));
            if (job[3] == 2 && job[8] == 0x0fff0000 && job[9] >= 0x220 &&
                job[9] <= 0xca0 && (job[9] - 0xa0) % 0x180 == 0 &&
                qemu_plugin_read_memory_vaddr(r[5] + 40, buf, 12)) {
                uint32_t body[3];
                g_autoptr(GChecksum) sum = g_checksum_new(G_CHECKSUM_SHA256);

                memcpy(body, buf->data, sizeof(body));
                if (body[1] == job[8] + job[9] && body[2] == 0x260 &&
                    qemu_plugin_read_memory_vaddr(job[7], buf, job[9])) {
                    g_checksum_update(sum, buf->data, job[9]);
                    if (qemu_plugin_read_memory_vaddr(body[0], buf, body[2])) {
                        g_checksum_update(sum, buf->data, body[2]);
                        fprintf(logfile, " 0x%x 0x%x 0x%x 0x%s", body[0], body[1],
                                body[2], g_checksum_get_string(sum));
                    }
                }
            }
            if (job[3] == 1 && ((job[8] == 0x10518840 && job[9] == 0x900) ||
                                (job[8] == 0x104dfcd0 && job[9] == 64) ||
                                (job[8] == 0x0fff0000 && (job[9] == 0x260 ||
                                 (job[9] >= 0x220 && job[9] <= 0xca0 &&
                                  (job[9] - 0xa0) % 0x180 == 0)))) &&
                qemu_plugin_read_memory_vaddr(job[7], buf, job[9])) {
                g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256,
                                                                  buf->data, job[9]);
                fprintf(logfile, " 0x%s", sha);
            }
        }
    }
    fputc('\n', logfile);
    fflush(logfile);
    funlockfile(logfile);
}

static void on_hit(unsigned cpu, void *data)
{
    log_hit(cpu, data, 0, 0);
}

static void on_store(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t addr, void *data)
{
    qemu_plugin_mem_value v = qemu_plugin_mem_get_value(info);
    if (v.type == QEMU_PLUGIN_MEM_VALUE_U32)
        log_hit(cpu, data, addr, v.data.u32);
}

/* Trace camera scheduling, OPD and exposure inputs, including writes inside
 * larger little-endian copies. Keep the first store even if it writes zero.
 * LR helps distinguish callers of a shared copy routine. */
static void ec_input(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t addr, unsigned pc)
{
    static struct {
        uint32_t address;
        const char *event;
        unsigned hits, last_pc, last_lr, last_value;
    } watch[] = {
        {0x1225d5c, "dfs_state_write"},
        {0x1616f02, "cam_step_request_write"}, {0x1616f06, "cam_step_enable_write"},
        {0x19500bc, "idt_sync_write"}, {0x14f70f0, "opd_index_write"},
        /* SyncOpdController tails. Only stores from the CP are visible here. */
        {0x1f3d1d5, "opd_a_sequence_write"}, {0x1f3d1d6, "opd_a_valid_write"},
        {0x1f3d1e4, "opd_a_status_write"}, {0x1f3da3d, "opd_b_sequence_write"},
        {0x1f3da3e, "opd_b_valid_write"}, {0x1f3da4c, "opd_b_status_write"},
        {0x1f149fb, "ec_changed_write"}, {0x1f152ec, "ec_ready_write"},
        {0x1f153c0, "ec_previous_write"}, {0x1f18c24, "ec_alt_write"},
        {0x1f18c25, "ec_alt_valid_write"}, {0x1f18c56, "ec_sequence_write"},
        {0x1f18c57, "ec_valid_write"}, {0x1f1aa1e, "ec_override_write"},
    };
    unsigned size = 1u << qemu_plugin_mem_size_shift(info);
    for (size_t i = 0; i < G_N_ELEMENTS(watch); ++i) {
        uint64_t offset = watch[i].address - addr;
        if (offset >= size)
            continue;
        qemu_plugin_mem_value v = qemu_plugin_mem_get_value(info);
        uint64_t part;
        switch (v.type) {
        case QEMU_PLUGIN_MEM_VALUE_U8: part = v.data.u8; break;
        case QEMU_PLUGIN_MEM_VALUE_U16: part = v.data.u16; break;
        case QEMU_PLUGIN_MEM_VALUE_U32: part = v.data.u32; break;
        case QEMU_PLUGIN_MEM_VALUE_U64: part = v.data.u64; break;
        case QEMU_PLUGIN_MEM_VALUE_U128:
            part = offset < 8 ? v.data.u128.low : v.data.u128.high;
            break;
        default: continue;
        }
        unsigned value = (part >> (8 * (offset & 7))) & 255;
        uint32_t lr = 0;
        if (cpu < MAX_CPU && link_reg[cpu]) {
            g_autoptr(GByteArray) buf = g_byte_array_sized_new(8);
            if (qemu_plugin_read_register(link_reg[cpu], buf))
                memcpy(&lr, buf->data, sizeof(lr));
        }
        flockfile(logfile);
        unsigned n = ++watch[i].hits;
        if (n <= 4 || !(n & (n - 1)) || watch[i].last_pc != pc ||
            watch[i].last_value != value || watch[i].last_lr != lr) {
            watch[i].last_pc = pc;
            watch[i].last_lr = lr;
            watch[i].last_value = value;
            fprintf(logfile, "%" G_GINT64_FORMAT " %u %s %u 0x%x 0x%x 0x%x 0x%x 0x%x\n",
                    g_get_monotonic_time(), cpu, watch[i].event, n, pc, value, pc, lr, size);
            fflush(logfile);
        }
        funlockfile(logfile);
    }
}

/* The EC status consumer at 0x528504 reads the first halfword of the
 * exposure-control block. Preserve each change and its originating PC. */
static void ec_store(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t addr, void *data)
{
    /* Include stores up to 16 bytes wide that start below each field. */
    if ((addr >= 0x1f149ec && addr <= 0x1f1aa1e) ||
        (addr >= 0x1225d4d && addr <= 0x1225d5c) ||
        (addr >= 0x1616ef3 && addr <= 0x1616f06) ||
        (addr >= 0x19500ad && addr <= 0x19500bc) ||
        (addr >= 0x14f70e1 && addr <= 0x14f70f0) ||
        (addr >= 0x1f3d1c6 && addr <= 0x1f3da4c)) {
        ec_input(cpu, info, addr, GPOINTER_TO_UINT(data));
        return;
    }
    if (addr != 0x1613d98)
        return;
    static unsigned last = UINT32_MAX;
    static int changes;
    qemu_plugin_mem_value value = qemu_plugin_mem_get_value(info);
    uint16_t state;
    switch (value.type) {
    case QEMU_PLUGIN_MEM_VALUE_U16: state = value.data.u16; break;
    case QEMU_PLUGIN_MEM_VALUE_U32: state = value.data.u32; break;
    case QEMU_PLUGIN_MEM_VALUE_U64: state = value.data.u64; break;
    case QEMU_PLUGIN_MEM_VALUE_U128: state = value.data.u128.low; break;
    default: return;
    }
    flockfile(logfile);
    if (last != state) {
        last = state;
        fprintf(logfile, "%" G_GINT64_FORMAT " %u ec_state_write %d 0x%x 0x%x 0x%x 0x0 0x0\n",
                g_get_monotonic_time(), cpu, ++changes, GPOINTER_TO_UINT(data),
                state, GPOINTER_TO_UINT(data));
        fflush(logfile);
    }
    funlockfile(logfile);
}

static void translate(struct qemu_plugin_tb *tb, void *unused)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint64_t pc = qemu_plugin_insn_vaddr(insn);
        if (!ap && pc >= 0x108000 && pc < 0xd00000)
            qemu_plugin_register_vcpu_mem_cb(insn, ec_store, QEMU_PLUGIN_CB_R_REGS,
                                             QEMU_PLUGIN_MEM_W, GUINT_TO_POINTER((unsigned)pc));
        GPtrArray *group = by_offset[pc & 4095];
        if (!group || (ap && pc >= (UINT64_C(1) << 48)))
            continue;
        for (guint j = 0; j < group->len; j++) {
            struct point *p = g_ptr_array_index(group, j);
            if (!ap && pc != p->address)
                continue;
            uint8_t code[4];
            size_t len = qemu_plugin_insn_data(insn, code, sizeof(code));
            if (!len || memcmp(code, p->code, len))
                continue;
            struct hit *hit = g_new(struct hit, 1);
            *hit = (struct hit){p, pc};
            if (p->store)
                qemu_plugin_register_vcpu_mem_cb(insn, on_store, QEMU_PLUGIN_CB_R_REGS,
                                                 QEMU_PLUGIN_MEM_W, hit);
            else
                qemu_plugin_register_vcpu_insn_exec_cb(insn, on_hit, QEMU_PLUGIN_CB_R_REGS, hit);
        }
    }
}

static void finish(void *unused)
{
    for (size_t i = 0; i < G_N_ELEMENTS(points); i++) {
        if (ap == !strcmp(points[i].side, "ap"))
            fprintf(logfile, "# total %s %d\n", points[i].event, points[i].hits);
    }
    fclose(logfile);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    if (argc != 2 || (strcmp(argv[0], "side=ap") && strcmp(argv[0], "side=cp")) ||
        strncmp(argv[1], "log=", 4))
        return -1;
    ap = !strcmp(argv[0], "side=ap");
    logfile = fopen(argv[1]+4, "wx");
    if (!logfile)
        return -1;
    fprintf(logfile, "# %s host_us cpu event hit pc r0 r1 r2 r3 [payload words]\n", argv[0]);
    for (size_t i = 0; i < G_N_ELEMENTS(points); i++) {
        struct point *p = &points[i];
        if (ap != !strcmp(p->side, "ap"))
            continue;
        fprintf(logfile, "# probe %s 0x%x\n", p->event, p->address);
        GPtrArray **group = &by_offset[p->address & 4095];
        if (!*group)
            *group = g_ptr_array_new();
        g_ptr_array_add(*group, p);
    }
    fflush(logfile);
    qemu_plugin_register_vcpu_init_cb(id, init_cpu, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, translate, NULL);
    qemu_plugin_register_atexit_cb(id, finish, NULL);
    return 0;
}
