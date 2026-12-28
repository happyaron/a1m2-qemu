// Run an externally supplied slot 7 or 8 graph in the x86 SDK.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <VX/vx_khr_nn.h>
#include <VX/vx_khr_import_kernel.h>
#include <tim/utils/nbg_parser/nbg_parser.h>

#define CHECK(call) do { int status = (call); if (status != 0) { \
    fprintf(stderr, "%s failed with %d\n", #call, status); exit(1); \
} } while (0)

typedef struct {
    vx_tensor tensor;
    vx_size shape[6], stride[6], bytes;
    vx_uint32 rank;
} Buffer;

static Buffer bind_tensor(vx_context context, vx_node node, nbg_parser_data meta, unsigned i) {
    Buffer b = {.bytes = 1};
    vx_uint32 dims[6];
    vx_tensor_create_params_t spec = {
        .sizes = dims, .data_format = VX_TYPE_UINT8, .quant_format = VX_QUANT_AFFINE_SCALE
    };
    unsigned index = i ? i - 1 : 0;
    // The 6.4.8 runtime lacks the parameter metadata query used by the newer probe.
    nbg_status_e (*query)(nbg_parser_data, unsigned, unsigned, void *, unsigned) =
        i ? nbg_parser_query_output : nbg_parser_query_input;
    vx_uint32 format, quant;
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_DATA_FORMAT, &format, sizeof format));
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_QUANT_FORMAT, &quant, sizeof quant));
    if (format != NBG_BUFFER_FORMAT_UINT8 || quant != NBG_BUFFER_QUANTIZE_AFFINE_ASYMMETRIC)
        exit(1);
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_NUM_OF_DIMENSION, &b.rank, sizeof b.rank));
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_DIMENSIONS, dims, sizeof dims));
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_SCALE, &spec.quant_data.affine.scale, sizeof(float)));
    CHECK(query(meta, index, NBG_PARSER_BUFFER_PROP_ZERO_POINT, &spec.quant_data.affine.zeroPoint, sizeof(int)));
    spec.num_of_dims = b.rank;
    for (unsigned j = 0; j < b.rank; j++) {
        b.shape[j] = dims[j];
        b.stride[j] = b.bytes;
        b.bytes *= dims[j];
    }
    b.tensor = vxCreateTensor2(context, &spec, sizeof spec);
    CHECK(vxGetStatus((vx_reference)b.tensor));
    CHECK(vxSetParameterByIndex(node, i, (vx_reference)b.tensor));
    return b;
}

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: run_sample model.nb input.raw\n");
        return 2;
    }
    FILE *file = fopen(argv[1], "rb");
    if (!file || fseek(file, 0, SEEK_END)) return 1;
    long size = ftell(file);
    if (size < 512 || size > UINT32_MAX) return 1;
    rewind(file);
    void *data = malloc(size);
    if (fread(data, 1, size, file) != (size_t)size) return 1;
    fclose(file);
    nbg_parser_data meta;
    CHECK(nbg_parser_init(data, size, &meta));
    unsigned outputs;
    CHECK(nbg_parser_query_network(meta, NBG_PARSER_NETWORK_OUTPUT_COUNT, &outputs, sizeof outputs));
    if (outputs != 1 && outputs != 3 && outputs != 4 && outputs != 21) return 1;
    vx_context context = vxCreateContext();
    vx_graph graph = vxCreateGraph(context);
    vx_kernel kernel = vxImportKernelFromURL(context, VX_VIVANTE_IMPORT_KERNEL_FROM_FILE, argv[1]);
    CHECK(vxGetStatus((vx_reference)kernel));
    vx_node node = vxCreateGenericNode(graph, kernel);
    CHECK(vxGetStatus((vx_reference)node));
    Buffer io[22];
    vx_size capacity = 0;
    for (unsigned i = 0; i <= outputs; i++) {
        io[i] = bind_tensor(context, node, meta, i);
        if (io[i].bytes > capacity) capacity = io[i].bytes;
    }
    file = fopen(argv[2], "rb");
    uint8_t *buf = malloc(capacity);
    if (!file || fread(buf, 1, io[0].bytes, file) != io[0].bytes || fgetc(file) != EOF) return 1;
    fclose(file);
    vx_size start[6] = {0};
    CHECK(vxCopyTensorPatch(io[0].tensor, io[0].rank, start, io[0].shape, io[0].stride,
                            buf, VX_WRITE_ONLY, VX_MEMORY_TYPE_HOST));
    CHECK(vxVerifyGraph(graph));
    // A known nonzero pattern distinguishes untouched outputs from computed zeros.
    for (unsigned i = 1; i <= outputs; i++) {
        Buffer b = io[i];
        memset(buf, 0x5a, b.bytes);
        CHECK(vxCopyTensorPatch(b.tensor, b.rank, start, b.shape, b.stride,
                                buf, VX_WRITE_ONLY, VX_MEMORY_TYPE_HOST));
    }
    CHECK(vxProcessGraph(graph));
    for (unsigned i = 1; i <= outputs; i++) {
        Buffer b = io[i];
        CHECK(vxCopyTensorPatch(b.tensor, b.rank, start, b.shape, b.stride,
                                buf, VX_READ_ONLY, VX_MEMORY_TYPE_HOST));
        char name[32];
        snprintf(name, sizeof name, "output_%02u.raw", i - 1);
        file = fopen(name, "wbx");
        if (!file || fwrite(buf, 1, b.bytes, file) != b.bytes) return 1;
        fclose(file);
    }
    for (unsigned i = 0; i <= outputs; i++) vxReleaseTensor(&io[i].tensor);
    vxReleaseNode(&node);
    vxReleaseKernel(&kernel);
    vxReleaseGraph(&graph);
    vxReleaseContext(&context);
    CHECK(nbg_parser_destroy(meta));
    free(data);
    free(buf);
    return 0;
}
