/* One replay per matching command. The SHA-256 values identify
 * stock slot spans in prepare.py. Each record carries a native completion. */
typedef struct CpAdamJob {
    const char *magic, *name, *sha;
    uint32_t slot_offset, slot_size;
    uint32_t list, bytes, command_size, source_offset, result, result_size;
} CpAdamJob;

enum { JOB_SEMA, JOB_SCENE, JOB_XED, JOB_MIXED = JOB_XED + 8, JOB_EMPTY = JOB_MIXED + 8 };
/* The CP read length includes 0xa0 bytes of header and 0x180 per crop. */
#define XED_JOB(n) { "BIRDXED" #n, "xed", \
    "42f735d7b31471fe811e6cfbf2e49104be59d1e0a3f17879175cab4dfd619ea4", \
    9179216, 1808960, 0x10752600, 0x180, 0x180, 0x64, 0x0fff0000, 0xa0 + 0x180 * (n) }
/* XED followed by one XHD entry. The digest covers graph 7 then graph 8. */
#define MIXED_JOB(n) { "BIRDMIX" #n, "mixed", \
    "20adca5f8d073fa13adeecc22c6379e4b85ed63bb4c2420258a8c8043c3e0388", \
    9179216, 1808960, 0x10752600, 0x180, 0x180, 0x64, 0x0fff0000, 0x300 + 0x180 * (n) }
static const CpAdamJob cp_adam_jobs[] = {
    [JOB_SEMA] = { "SEMA0001", "sema", "b83620bfbf0e695768043cc59be3aa4fcee034445e45e8925b681a1ae12fa1f6",
      4058320, 2546112, CP_ADAM_SEMA_LIST, CP_ADAM_SEMA_LIST_SIZE, 0x550, 0xa4, 0x10518840, 0x900 },
    [JOB_SCENE] = { "SCENE001", "scene", "b9eb3cde08eeaa6319dbcdc1926639deab4994e5ef33e8a1ce9d5a0402aa396c",
      1786160, 2272128, CP_ADAM_SCENE_LIST, CP_ADAM_SCENE_LIST_SIZE, 0x4d0, 0x78, 0x104dfcd0, 64 },
    XED_JOB(1), XED_JOB(2), XED_JOB(3), XED_JOB(4),
    XED_JOB(5), XED_JOB(6), XED_JOB(7), XED_JOB(8),
    MIXED_JOB(1), MIXED_JOB(2), MIXED_JOB(3), MIXED_JOB(4),
    MIXED_JOB(5), MIXED_JOB(6), MIXED_JOB(7), MIXED_JOB(8),
};
#undef MIXED_JOB
#undef XED_JOB

typedef struct CpAdamReplay {
    uint8_t magic[8], list_sha[32], graph_sha[32], command[16], ack[16];
    uint8_t frame_sha[32], result_sha[32], result[];
} CpAdamReplay;

static GPtrArray *cp_adam_replays;
static CpAdamReplay cp_adam_empty;

static const CpAdamReplay *cp_adam_current(void)
{
    if (cp_adam.step == JOB_EMPTY) {
        return &cp_adam_empty;
    }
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

/* Optional synchronous host simulation. All arguments are local launcher
 * paths. The guest contributes only fixed-length data buffers. Keep the
 * command and result beside the trace for reproducibility. */
static bool cp_adam_run_xed(const uint8_t *list, const uint8_t *params, const uint8_t *frame)
{
    g_autofree char *dir = g_build_filename(g_getenv("ILCE_VM_ADAM_TRANSFERS"), "xed-XXXXXX", NULL);
    g_autofree char *request = NULL;
    g_autofree char *reply = NULL;
    g_autofree char *data = NULL;
    g_autoptr(GByteArray) payload = g_byte_array_new();
    GError *error = NULL;
    gsize len;
    int status;
    char *args[] = { "python3", "-B", (char *)g_getenv("ILCE_VM_XED_WORKER"), "--request", dir, NULL };

    if (!g_mkdtemp(dir)) {
        error_report("adam-worker: could not create private capture");
        return false;
    }
    request = g_build_filename(dir, "request.bin", NULL);
    reply = g_build_filename(dir, "result.reply", NULL);
    g_byte_array_append(payload, list, 0x180);
    g_byte_array_append(payload, params, cp_adam_io.parameter_size);
    g_byte_array_append(payload, frame, CP_ADAM_SEMA_FRAME_SIZE);
    fprintf(stderr, "adam-worker: processing %s\n", dir);
    if (!g_file_set_contents(request, (char *)payload->data, payload->len, &error) ||
        !g_spawn_sync(NULL, args, NULL, G_SPAWN_SEARCH_PATH, NULL, NULL, NULL, NULL, &status, &error) ||
        !g_spawn_check_wait_status(status, &error) ||
        !g_file_get_contents(reply, &data, &len, &error)) {
        error_report("adam-worker: %s", error->message);
        g_error_free(error);
        return false;
    }
    if (len != sizeof(CpAdamReplay) + cp_adam_jobs[cp_adam.step].result_size) {
        return false;
    }
    g_ptr_array_add(cp_adam_replays, g_steal_pointer(&data));
    return true;
}

static bool cp_adam_match_job(const CpAdamJob *job, const uint8_t *frame,
                              const uint8_t *frame_sha, const uint8_t *list_sha,
                              const uint8_t *graph_sha, size_t first)
{
    for (size_t i = first; i < cp_adam_replays->len; i++) {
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
    return false;
}

static bool cp_adam_sema_launch(void)
{
    const CpAdamJob *job;
    const uint8_t *list, *frame, *params;
    uint32_t address = ldl_le_p(cp_adam_fe + 4);
    uint32_t source = cp_adam_io.sema_source;
    uint8_t frame_sha[32], list_sha[32], graph_sha[32];
    char digest[65];

    if (!cp_adam_replays || cp_adam.sema_phase != SEMA_FIRST) {
        return false;
    }
    cp_adam.sema_phase = SEMA_USED;
    if (cp_adam.reply_pending || cp_adam.reply_ready || cp_adam.read_base ||
        !adam_ssi.receipt_ready || ldl_le_p(cp_adam_fe) || ldl_le_p(cp_adam_fe + 12)) {
        return false;
    }
    /* CP copies the twelve zero bytes at 0xd007c0 when it has no work.
     * The native HIF worker cleans the mailbox and toggles completion
     * without a graph run or result DMA. */
    if (cp_adam.step == JOB_SEMA && cp_adam.scene_down && cp_adam_io.empty_written &&
        address == CP_ADAM_EMPTY_LIST && ldl_le_p(cp_adam_fe + 8) == 12 &&
        !memcmp(cp_adam_io.empty, (uint8_t[12]){ 0 }, 12)) {
        memcpy(cp_adam_empty.ack, cp_adam_fe, 12);
        stl_le_p(cp_adam_empty.ack + 12, 1);
        cp_adam.step = JOB_EMPTY;
        cp_adam.sema_phase = SEMA_PENDING;
        return true;
    }
    /* A fresh wake starts with segmentation or a keypoint request.
     * The CP may queue the next scene upload before reading this result. */
    if (cp_adam.step == JOB_SEMA && cp_adam.scene_down &&
        cp_adam_io.eye_list && address == cp_adam_io.eye_list) {
        const uint8_t *header = cp_adam_io_at(address, 4);
        uint32_t entries = ldl_le_p(header);

        bool mixed = cp_adam_io.parameter_size == 0x2b60;
        uint32_t eyes = mixed ? entries - 3 : entries;

        if (eyes < 3 || eyes > 17 || !(eyes & 1)) {
            return false;
        }
        cp_adam.step = (mixed ? JOB_MIXED : JOB_XED) + (eyes - 3) / 2;
    }
    job = &cp_adam_jobs[cp_adam.step];
    list = cp_adam_io_at(address, job->bytes);
    params = list;
    if (cp_adam.step >= JOB_XED) {
        params = cp_adam_io_at(cp_adam_io.eye_params, cp_adam_io.parameter_size);
        if (!params || ldl_le_p(list + 8) != cp_adam_io.eye_params) {
            return false;
        }
    } else if (address != job->list ||
               !(cp_adam.step == JOB_SCENE ? cp_adam_io.scene_captured : cp_adam_io.captured)) {
        return false;
    }
    frame = cp_adam_io_at(source, CP_ADAM_SEMA_FRAME_SIZE);
    if (!frame || source != ldl_le_p(params + job->source_offset) ||
        ldl_le_p(cp_adam_fe + 8) != job->command_size) {
        fprintf(stderr, "adam-%s: incompatible launch\n", job->name);
        return false;
    }

    if (cp_adam.step >= JOB_MIXED) {
        g_autoptr(GChecksum) pair = g_checksum_new(G_CHECKSUM_SHA256);
        gsize n = sizeof(graph_sha);

        g_checksum_update(pair, cp_adam_nb + job->slot_offset, job->slot_size);
        g_checksum_update(pair, cp_adam_nb + 10988208, 3978368);
        g_checksum_get_digest(pair, graph_sha, &n);
    } else {
        cp_adam_sha256(cp_adam_nb + job->slot_offset, job->slot_size, graph_sha);
    }
    for (size_t i = 0; i < 32; i++) {
        snprintf(digest + i * 2, 3, "%02x", graph_sha[i]);
    }
    if (strcmp(digest, job->sha)) {
        fprintf(stderr, "adam-%s: wrong stock graph\n", job->name);
        return false;
    }
    cp_adam_sha256(frame, CP_ADAM_SEMA_FRAME_SIZE, frame_sha);
    if (cp_adam.step >= JOB_XED) {
        /* Bind both discontiguous writes, including padding and crop coordinates. */
        g_autoptr(GChecksum) sum = g_checksum_new(G_CHECKSUM_SHA256);
        gsize n = sizeof(list_sha);

        g_checksum_update(sum, list, job->bytes);
        g_checksum_update(sum, params, cp_adam_io.parameter_size);
        g_checksum_get_digest(sum, list_sha, &n);
    } else {
        cp_adam_sha256(list, job->bytes, list_sha);
    }
    if (cp_adam_match_job(job, frame, frame_sha, list_sha, graph_sha, 0)) {
        return true;
    }
    if (cp_adam.step >= JOB_XED && g_getenv("ILCE_VM_XED_WORKER")) {
        size_t next = cp_adam_replays->len;

        /* Recheck every field against the actual launch, as for a saved reply. */
        if (cp_adam_run_xed(list, params, frame) &&
            cp_adam_match_job(job, frame, frame_sha, list_sha, graph_sha, next)) {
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
    if (cp_adam.sema_phase == SEMA_RESULT || cp_adam.sema_phase == SEMA_BODY) {
        const CpAdamJob *job = &cp_adam_jobs[cp_adam.step];
        uint32_t first = job->result_size - (cp_adam.step >= JOB_MIXED ? 0x260 : 0);

        if (cp_adam.sema_phase == SEMA_BODY) {
            return addr == job->result + first ? 0x260 : 0;
        }
        return addr == job->result ? first : 0;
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

static const uint8_t *cp_adam_result_data(void)
{
    size_t offset = cp_adam.sema_phase == SEMA_BODY ?
                    cp_adam_jobs[cp_adam.step].result_size - 0x260 : 0;

    return cp_adam_current()->result + offset;
}

/* The scene worker can ask for the mailbox over SSI instead of OSPI. */
static bool cp_adam_ssi_source(uint32_t addr, uint32_t bytes, uint8_t *dest)
{
    if (!bytes || cp_adam_reply_size(addr) != bytes ||
        (cp_adam.sema_phase != SEMA_ACK && cp_adam.sema_phase != SEMA_RESULT &&
         cp_adam.sema_phase != SEMA_BODY)) {
        return false;
    }
    memcpy(dest, cp_adam.sema_phase == SEMA_ACK ?
                 cp_adam_current()->ack : cp_adam_result_data(), bytes);
    return true;
}

static void cp_adam_job_read(void)
{
    if (cp_adam.sema_phase == SEMA_ACK) {
        cp_adam.reply_ready = false;
        cp_adam.sema_phase = cp_adam.step == JOB_EMPTY ? SEMA_FINISHED : SEMA_RESULT;
        return;
    }
    if (cp_adam.step >= JOB_MIXED && cp_adam.sema_phase == SEMA_RESULT) {
        cp_adam.sema_phase = SEMA_BODY;
        return;
    }
    const CpAdamJob *job = &cp_adam_jobs[cp_adam.step];
    g_autofree char *sha = g_compute_checksum_for_data(G_CHECKSUM_SHA256,
                                                      cp_adam_current()->result, job->result_size);

    fprintf(stderr, "adam-%s: read bytes=%u sha256=%s\n", job->name, job->result_size, sha);
    cp_adam.sema_phase = cp_adam.step == JOB_SCENE ? SEMA_FINISHED : SEMA_FIRST;
    cp_adam.step = JOB_SCENE;
}
