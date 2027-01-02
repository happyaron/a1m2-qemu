/* One replay per command for the first frame. The SHA-256 values identify
 * stock slot spans in prepare.py. Each record carries a native completion. */
typedef struct CpAdamJob {
    const char *magic, *name, *sha;
    uint32_t slot_offset, slot_size;
    uint32_t list, bytes, command_size, source_offset, result, result_size;
} CpAdamJob;

static const CpAdamJob cp_adam_jobs[] = {
    { "SEMA0001", "sema", "b83620bfbf0e695768043cc59be3aa4fcee034445e45e8925b681a1ae12fa1f6",
      4058320, 2546112, CP_ADAM_SEMA_LIST, CP_ADAM_SEMA_LIST_SIZE, 0x550, 0xa4, 0x10518840, 0x900 },
    { "SCENE001", "scene", "b9eb3cde08eeaa6319dbcdc1926639deab4994e5ef33e8a1ce9d5a0402aa396c",
      1786160, 2272128, CP_ADAM_SCENE_LIST, CP_ADAM_SCENE_LIST_SIZE, 0x4d0, 0x78, 0x104dfcd0, 64 },
};

typedef struct CpAdamReplay {
    uint8_t magic[8], list_sha[32], graph_sha[32], command[16], ack[16];
    uint8_t frame_sha[32], result_sha[32], result[];
} CpAdamReplay;

static GPtrArray *cp_adam_replays;

static const CpAdamReplay *cp_adam_current(void)
{
    return g_ptr_array_index(cp_adam_replays, cp_adam.sema_record);
}

static void cp_adam_sema_load(const char *path)
{
    gchar *data;
    gsize len;

    if (!g_file_get_contents(path, &data, &len, NULL) || !len) {
        error_report("adam-sema: empty or missing reply fixture %s", path);
        exit(1);
    }
    cp_adam_replays = g_ptr_array_new();
    while (len) {
        size_t n = 0;

        for (size_t i = 0; i < ARRAY_SIZE(cp_adam_jobs); i++) {
            if (len >= sizeof(CpAdamReplay) && !memcmp(data, cp_adam_jobs[i].magic, 8)) {
                n = sizeof(CpAdamReplay) + cp_adam_jobs[i].result_size;
                break;
            }
        }
        if (!n || len < n) {
            error_report("adam-sema: invalid reply fixture %s", path);
            exit(1);
        }
        g_ptr_array_add(cp_adam_replays, data);
        data += n;
        len -= n;
    }
}

static bool cp_adam_sema_launch(void)
{
    const CpAdamJob *job;
    const uint8_t *list, *frame;
    uint32_t source = cp_adam_io.sema_source;
    uint8_t frame_sha[32], list_sha[32], graph_sha[32];
    char digest[65];

    if (!cp_adam_replays || cp_adam.sema_phase != SEMA_FIRST) {
        return false;
    }
    cp_adam.sema_phase = SEMA_USED;
    job = &cp_adam_jobs[cp_adam.step];
    list = cp_adam_io_at(job->list, job->bytes);
    frame = cp_adam_io_at(source, CP_ADAM_SEMA_FRAME_SIZE);
    if (cp_adam.reply_pending || cp_adam.reply_ready || cp_adam.read_base ||
        cp_adam.done_level != (cp_adam.step == 0) || !adam_ssi.receipt_ready ||
        !(cp_adam.step ? cp_adam_io.scene_captured : cp_adam_io.captured) ||
        !frame || source != ldl_le_p(list + job->source_offset) ||
        ldl_le_p(cp_adam_fe) || ldl_le_p(cp_adam_fe + 4) != job->list ||
        ldl_le_p(cp_adam_fe + 8) != job->command_size || ldl_le_p(cp_adam_fe + 12)) {
        fprintf(stderr, "adam-%s: incompatible launch\n", job->name);
        return false;
    }

    cp_adam_sha256(cp_adam_nb + job->slot_offset, job->slot_size, graph_sha);
    for (size_t i = 0; i < 32; i++) {
        snprintf(digest + i * 2, 3, "%02x", graph_sha[i]);
    }
    if (strcmp(digest, job->sha)) {
        fprintf(stderr, "adam-%s: wrong stock graph\n", job->name);
        return false;
    }
    cp_adam_sha256(frame, CP_ADAM_SEMA_FRAME_SIZE, frame_sha);
    cp_adam_sha256(list, job->bytes, list_sha);
    for (size_t i = 0; i < cp_adam_replays->len; i++) {
        const CpAdamReplay *r = g_ptr_array_index(cp_adam_replays, i);

        if (!memcmp(r->magic, job->magic, 8) && !memcmp(r->command, cp_adam_fe, 16) &&
            !memcmp(r->ack, r->command, 12) && ldl_le_p(r->ack + 12) == 1 &&
            !memcmp(r->graph_sha, graph_sha, 32) && !memcmp(r->list_sha, list_sha, 32) &&
            !memcmp(r->frame_sha, frame_sha, 32) &&
            cp_adam_matches(r->result, job->result_size, r->result_sha)) {
            g_autofree char *frame_hex =
                g_compute_checksum_for_data(G_CHECKSUM_SHA256, frame, CP_ADAM_SEMA_FRAME_SIZE);
            g_autofree char *result_hex =
                g_compute_checksum_for_data(G_CHECKSUM_SHA256, r->result, job->result_size);

            cp_adam.sema_record = i;
            cp_adam.sema_phase = SEMA_PENDING;
            fprintf(stderr, "adam-%s: matched frame=%s result=%s\n", job->name, frame_hex, result_hex);
            return true;
        }
    }
    fprintf(stderr, "adam-%s: no matching replay for %08x\n", job->name, source);
    return false;
}

static unsigned cp_adam_reply_size(uint32_t addr)
{
    if (cp_adam.sema_phase == SEMA_ACK && addr == CP_ADAM_FE_BASE) {
        return 16;
    }
    if (cp_adam.sema_phase == SEMA_RESULT && addr == cp_adam_jobs[cp_adam.step].result) {
        return cp_adam_jobs[cp_adam.step].result_size;
    }
    if (cp_adam.reply_ready &&
        ((addr == CP_ADAM_FE_BASE && cp_adam.phase != ADAM_WAKE) ||
         (addr == CP_ADAM_RESULT && cp_adam.phase == ADAM_LOAD) ||
         (addr == CP_ADAM_FE_BASE + 0x50 && cp_adam.phase == ADAM_WAKE &&
          ((!cp_adam.step && cp_adam.sema_phase == SEMA_FIRST) || cp_adam.scene_down)))) {
        return 16;
    }
    return 0;
}

/* The scene worker can ask for the mailbox over SSI instead of OSPI. */
static bool cp_adam_ssi_source(uint32_t addr, uint32_t bytes, uint8_t *dest)
{
    if (!bytes || cp_adam_reply_size(addr) != bytes ||
        (cp_adam.sema_phase != SEMA_ACK && cp_adam.sema_phase != SEMA_RESULT)) {
        return false;
    }
    memcpy(dest, cp_adam.sema_phase == SEMA_ACK ?
                 cp_adam_current()->ack : cp_adam_current()->result, bytes);
    return true;
}

static void cp_adam_job_read(void)
{
    if (cp_adam.sema_phase == SEMA_ACK) {
        cp_adam.reply_ready = false;
        cp_adam.sema_phase = SEMA_RESULT;
        return;
    }
    const CpAdamJob *job = &cp_adam_jobs[cp_adam.step];
    g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256,
                                                      cp_adam_current()->result, job->result_size);

    fprintf(stderr, "adam-%s: read bytes=%u sha256=%s\n", job->name, job->result_size, sha);
    cp_adam.step++;
    cp_adam.sema_phase = cp_adam.step < ARRAY_SIZE(cp_adam_jobs) ? SEMA_FIRST : SEMA_USED;
}
