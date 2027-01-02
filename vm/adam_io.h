/* ILCE-1M2 CP 4.00. Two frame buffers (0x15deda, 0x15def2) and the
 * contiguous working allocations for IDs 5, 4, 1, 2 (0x154bc8).
 * Only the CP-to-Adam writes are implemented here. */
static struct {
    uint32_t first, bytes, transfers;
    bool captured;
    uint8_t frames[2 * 0x258000];
    uint8_t work[0x10757600 - 0x10496000];
} cp_adam_io;

static uint8_t *cp_adam_io_at(uint32_t addr, size_t size)
{
    uint32_t off = addr - 0x13000000;

    if (off < sizeof(cp_adam_io.frames) && size <= sizeof(cp_adam_io.frames) - off) {
        return cp_adam_io.frames + off;
    }
    off = addr - 0x10496000;
    if (off < sizeof(cp_adam_io.work) && size <= sizeof(cp_adam_io.work) - off) {
        return cp_adam_io.work + off;
    }
    return NULL;
}

static void cp_adam_io_flush(void)
{
    uint32_t addr = cp_adam_io.first, bytes = cp_adam_io.bytes;

    if (!bytes) {
        return;
    }
    cp_adam_io.transfers++;
    if (cp_adam_io.transfers <= 64 || is_power_of_2(cp_adam_io.transfers)) {
        const uint8_t *src = cp_adam_io_at(addr, bytes);
        g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256, src, bytes);

        error_printf("adam-dma: host_us=%" PRId64 " address=0x%x bytes=%u sha256=%s\n",
                     g_get_monotonic_time(), addr, bytes, sha);
    }
    /* The seventh segmentation transfer completes the first CP list.
     * Keep its arguments private beside the optional execution trace. */
    if (!cp_adam_io.captured && addr == 0x104e03e0 && bytes == 0x5c) {
        const char *path = g_getenv("ILCE_VM_ADAM_LIST");
        const uint8_t *list = cp_adam_io_at(0x104dfe00, 0x63c);

        cp_adam_io.captured = true;
        if (path && !g_file_set_contents(path, (const char *)list, 0x63c, NULL)) {
            error_report("adam-dma: cannot save the first segmentation list");
        }
    }
    cp_adam_io.bytes = 0;
}

static bool cp_adam_io_write(uint32_t addr, unsigned size, uint64_t val)
{
    uint8_t *p = cp_adam_io_at(addr, size);

    if (!p || addr != cp_adam_io.first + cp_adam_io.bytes) {
        cp_adam_io_flush();
    }
    if (!p) {
        return false;
    }
    if (!cp_adam_io.bytes) {
        cp_adam_io.first = addr;
    }
    stn_le_p(p, size, val);
    cp_adam_io.bytes += size;
    return true;
}
