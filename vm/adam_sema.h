/* One replay of the first post-wake segmentation command. */
#define CP_ADAM_SEMA_MASK 0x10518840
#define CP_ADAM_SEMA_MASK_SIZE 0x900

/* Each record binds one complete captured list and its specific source
 * buffer. Concatenate records to support both rotating Adam buffers. */
typedef struct CpAdamSemaFixture {
    uint8_t magic[8], list_sha[32], graph_sha[32], command[16], ack[16];
    uint8_t frame_sha[32], result_sha[32], result[CP_ADAM_SEMA_MASK_SIZE];
} CpAdamSemaFixture;

static const CpAdamSemaFixture *cp_adam_sema;
static size_t cp_adam_sema_count;

static void cp_adam_sema_load(const char *path)
{
    gchar *data;
    gsize len;

    if (!g_file_get_contents(path, &data, &len, NULL) ||
        !len || len % sizeof(CpAdamSemaFixture)) {
        error_report("adam-sema: invalid reply fixture %s", path);
        exit(1);
    }
    cp_adam_sema = (const CpAdamSemaFixture *)data;
    cp_adam_sema_count = len / sizeof(*cp_adam_sema);
}

static bool cp_adam_sema_launch(void)
{
    g_autofree char *digest = NULL;
    const uint8_t *list = cp_adam_io_at(CP_ADAM_SEMA_LIST, CP_ADAM_SEMA_LIST_SIZE);
    uint32_t source = cp_adam_io.sema_source;
    const uint8_t *frame = cp_adam_io_at(source, CP_ADAM_SEMA_FRAME_SIZE);
    uint8_t frame_sha[32], list_sha[32];

    if (!cp_adam_sema || cp_adam.sema_phase != SEMA_FIRST) {
        return false;
    }
    cp_adam.sema_phase = SEMA_USED;
    digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256, cp_adam_nb + 4058320, 2546112);
    if (cp_adam.reply_pending || cp_adam.reply_ready || cp_adam.read_base ||
        !cp_adam.done_level || !adam_ssi.receipt_ready || !cp_adam_io.captured ||
        !frame || source != ldl_le_p(list + 0xa4) ||
        ldl_le_p(cp_adam_fe) || ldl_le_p(cp_adam_fe + 4) != CP_ADAM_SEMA_LIST ||
        ldl_le_p(cp_adam_fe + 8) != 0x550 || ldl_le_p(cp_adam_fe + 12) ||
        strcmp(digest, "b83620bfbf0e695768043cc59be3aa4fcee034445e45e8925b681a1ae12fa1f6")) {
        fprintf(stderr, "adam-sema: incompatible launch or graph\n");
        return false;
    }

    cp_adam_sha256(frame, CP_ADAM_SEMA_FRAME_SIZE, frame_sha);
    cp_adam_sha256(list, CP_ADAM_SEMA_LIST_SIZE, list_sha);
    for (size_t i = 0; i < cp_adam_sema_count; i++) {
        const CpAdamSemaFixture *r = &cp_adam_sema[i];

        if (!memcmp(r->magic, "SEMA0001", 8) &&
            !memcmp(r->command, cp_adam_fe, 16) && !memcmp(r->ack, r->command, 12) &&
            ldl_le_p(r->ack + 12) == 1 && cp_adam_matches(cp_adam_nb + 4058320, 2546112, r->graph_sha) &&
            !memcmp(r->list_sha, list_sha, 32) && !memcmp(r->frame_sha, frame_sha, 32) &&
            cp_adam_matches(r->result, sizeof(r->result), r->result_sha)) {
            g_autofree char *frame_hex =
                g_compute_checksum_for_data(G_CHECKSUM_SHA256, frame, CP_ADAM_SEMA_FRAME_SIZE);
            g_autofree char *result_hex =
                g_compute_checksum_for_data(G_CHECKSUM_SHA256, r->result, sizeof(r->result));

            cp_adam.sema_record = i;
            cp_adam.sema_phase = SEMA_PENDING;
            fprintf(stderr, "adam-sema: matched frame=%s result=%s\n", frame_hex, result_hex);
            return true;
        }
    }
    fprintf(stderr, "adam-sema: no matching replay for %08x\n", source);
    return false;
}

static unsigned cp_adam_reply_size(uint32_t addr)
{
    if (cp_adam.sema_phase == SEMA_ACK && addr == CP_ADAM_FE_BASE) {
        return 16;
    }
    if (cp_adam.sema_phase == SEMA_RESULT && addr == CP_ADAM_SEMA_MASK) {
        return CP_ADAM_SEMA_MASK_SIZE;
    }
    if (cp_adam.reply_ready &&
        ((addr == CP_ADAM_FE_BASE && cp_adam.phase != ADAM_WAKE) ||
         (addr == CP_ADAM_RESULT && cp_adam.phase == ADAM_LOAD) ||
         (addr == CP_ADAM_FE_BASE + 0x50 && cp_adam.phase == ADAM_WAKE &&
          cp_adam.sema_phase == SEMA_FIRST))) {
        return 16;
    }
    return 0;
}
