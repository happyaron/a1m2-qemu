/* ILCE-1M2 CP 4.00. Two frame buffers (0x15deda, 0x15def2) and the
 * contiguous working allocations for IDs 5, 4, 1, 2 (0x154bc8).
 * Only the CP-to-Adam writes are implemented here. */
#define CP_ADAM_EMPTY_LIST 0x0ff00000
#define CP_ADAM_SCENE_LIST 0x10496000
#define CP_ADAM_SCENE_LIST_SIZE 0x4d0
#define CP_ADAM_SEMA_FRAME_SIZE 0x70800
#define CP_ADAM_SEMA_LIST 0x104dfe00
#define CP_ADAM_SEMA_LIST_SIZE 0x63c

static struct {
    uint32_t first, bytes, transfers, sema_source;
    uint32_t eye_list, eye_params, parameter_size;
    uint8_t empty[12];
    bool empty_written, captured, scene_captured, detector_captured;
    uint8_t frames[2 * 0x258000];
    uint8_t work[0x10757600 - 0x10496000];
} cp_adam_io;

static uint8_t *cp_adam_io_at(uint32_t addr, size_t size)
{
    uint32_t off = addr - 0x13000000;

    if (off < sizeof(cp_adam_io.frames) && size <= sizeof(cp_adam_io.frames) - off) {
        return cp_adam_io.frames + off;
    }
    off = addr - CP_ADAM_EMPTY_LIST;
    if (off < sizeof(cp_adam_io.empty) && size <= sizeof(cp_adam_io.empty) - off) {
        return cp_adam_io.empty + off;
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
    if ((addr == 0x13000000 || addr == 0x13258000) && bytes == CP_ADAM_SEMA_FRAME_SIZE) {
        cp_adam_io.sema_source = addr;
        cp_adam_io.empty_written = false;
        cp_adam_io.eye_list = cp_adam_io.eye_params = 0;
    }
    if (addr == CP_ADAM_EMPTY_LIST && bytes == sizeof(cp_adam_io.empty)) {
        cp_adam_io.empty_written = true;
    }
    if ((addr == 0x10752600 || addr == 0x10752780) && bytes == 0x180) {
        cp_adam_io.eye_list = addr;
    }
    if (addr == 0x10752900 && (bytes == 0x2640 || bytes == 0x2b60)) {
        cp_adam_io.eye_params = addr;
        cp_adam_io.parameter_size = bytes;
    }
    if (cp_adam_io.transfers <= 64 || is_power_of_2(cp_adam_io.transfers)) {
        const uint8_t *src = cp_adam_io_at(addr, bytes);
        g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256, src, bytes);

        error_printf("adam-dma: host_us=%" PRId64 " address=0x%x bytes=%u sha256=%s\n",
                     g_get_monotonic_time(), addr, bytes, sha);
        /* Bird search and eye lists have separate parameter transfers.
         * Preserve their order even when the guest reuses an allocation. */
        const char *dir = g_getenv("ILCE_VM_ADAM_TRANSFERS");
        if (dir && cp_adam_io.transfers <= 64 && addr >= 0x10496000 && addr < 0x10757600) {
            g_autofree char *path = g_strdup_printf("%s/adam-%02u-%08x.bin", dir,
                                                    cp_adam_io.transfers, addr);
            if (!g_file_set_contents(path, (const char *)src, bytes, NULL)) {
                error_report("adam-dma: cannot save transfer %u", cp_adam_io.transfers);
            }
        }
    }
    /* The seventh segmentation transfer completes the first CP list.
     * Keep its arguments private beside the optional execution trace. */
    if (!cp_adam_io.captured && addr == 0x104e03e0 && bytes == 0x5c) {
        const char *path = g_getenv("ILCE_VM_ADAM_LIST");
        const uint8_t *list = cp_adam_io_at(CP_ADAM_SEMA_LIST, CP_ADAM_SEMA_LIST_SIZE);

        cp_adam_io.captured = true;
        if (path && !g_file_set_contents(path, (const char *)list, CP_ADAM_SEMA_LIST_SIZE, NULL)) {
            error_report("adam-dma: cannot save the first segmentation list");
        }
    }
    if (!cp_adam_io.scene_captured && addr == CP_ADAM_SCENE_LIST && bytes == CP_ADAM_SCENE_LIST_SIZE) {
        const char *path = g_getenv("ILCE_VM_ADAM_SCENE");

        cp_adam_io.scene_captured = true;
        if (path && !g_file_set_contents(path, (const char *)cp_adam_io_at(addr, bytes), bytes, NULL)) {
            error_report("adam-dma: cannot save the first scene list");
        }
    }
    if (!cp_adam_io.detector_captured && addr == 0x10550c00 && bytes == 0x2860) {
        const char *path = g_getenv("ILCE_VM_ADAM_DETECTOR");

        cp_adam_io.detector_captured = true;
        if (path && !g_file_set_contents(path, (const char *)cp_adam_io_at(addr, bytes), bytes, NULL)) {
            error_report("adam-dma: cannot save the first detector list");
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
