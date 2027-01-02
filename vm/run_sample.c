// Run an externally supplied NBG graph and raw input tensors in the x86 SDK.
#ifdef VSIM_NBG_6414
#include <dlfcn.h>
#include <stdbool.h>
#endif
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

static Buffer bind_tensor(vx_context context, vx_node node, nbg_parser_data meta, unsigned i, unsigned inputs) {
    Buffer b = {.bytes = 1};
    vx_uint32 dims[6];
    vx_tensor_create_params_t spec = {
        .sizes = dims, .data_format = VX_TYPE_UINT8, .quant_format = VX_QUANT_AFFINE_SCALE
    };
    unsigned index = i < inputs ? i : i - inputs;
    // The 6.4.8 runtime lacks the parameter metadata query used by the newer probe.
    nbg_status_e (*query)(nbg_parser_data, unsigned, unsigned, void *, unsigned) =
        i < inputs ? nbg_parser_query_input : nbg_parser_query_output;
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
    if (argc < 3) {
        fprintf(stderr, "usage: run_sample model.nb input.raw [input2.raw ...]\n");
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
    unsigned inputs, outputs;
    CHECK(nbg_parser_query_network(meta, NBG_PARSER_NETWORK_INPUT_COUNT, &inputs, sizeof inputs));
    CHECK(nbg_parser_query_network(meta, NBG_PARSER_NETWORK_OUTPUT_COUNT, &outputs, sizeof outputs));
    if ((unsigned)(argc - 2) != inputs) {
        fprintf(stderr, "Graph requires %u raw input files, got %d\n", inputs, argc - 2);
        return 2;
    }
    vx_context context = vxCreateContext();
    vx_graph graph = vxCreateGraph(context);
    vx_kernel kernel = vxImportKernelFromURL(context, VX_VIVANTE_IMPORT_KERNEL_FROM_FILE, argv[1]);
    CHECK(vxGetStatus((vx_reference)kernel));
    vx_node node = vxCreateGenericNode(graph, kernel);
    CHECK(vxGetStatus((vx_reference)node));
    unsigned total = inputs + outputs;
    Buffer *io = calloc(total, sizeof *io);
    vx_size capacity = 0;
    for (unsigned i = 0; i < total; i++) {
        io[i] = bind_tensor(context, node, meta, i, inputs);
        if (io[i].bytes > capacity) capacity = io[i].bytes;
    }
    uint8_t *buf = malloc(capacity);
    vx_size start[6] = {0};
    for (unsigned i = 0; i < inputs; i++) {
        Buffer b = io[i];
        file = fopen(argv[i + 2], "rb");
        if (!file || fread(buf, 1, b.bytes, file) != b.bytes || fgetc(file) != EOF) return 1;
        fclose(file);
        CHECK(vxCopyTensorPatch(b.tensor, b.rank, start, b.shape, b.stride,
                                buf, VX_WRITE_ONLY, VX_MEMORY_TYPE_HOST));
    }
    CHECK(vxVerifyGraph(graph));
    // A known nonzero pattern distinguishes untouched outputs from computed zeros.
    for (unsigned i = inputs; i < total; i++) {
        Buffer b = io[i];
        memset(buf, 0x5a, b.bytes);
        CHECK(vxCopyTensorPatch(b.tensor, b.rank, start, b.shape, b.stride,
                                buf, VX_WRITE_ONLY, VX_MEMORY_TYPE_HOST));
    }
#ifdef VSIM_NBG_6414
    // The 6.4.14 file importer leaves the simulator in source-graph mode.
    // Select compiled NBG execution for this single-graph process. The SDK
    // has already verified the original graph, including its SRAM demands.
    void *emulator = dlopen("libEmulator.so", RTLD_NOLOAD | RTLD_LAZY);
    bool *nbg = emulator ? dlsym(emulator, "_ZN8_VXState5m_nbgE") : NULL;
    if (!nbg) {
        fprintf(stderr, "Missing 6.4.14 simulator NBG mode\n");
        return 1;
    }
    *nbg = true;
    dlclose(emulator);
#endif
    CHECK(vxProcessGraph(graph));
    for (unsigned i = inputs; i < total; i++) {
        Buffer b = io[i];
        CHECK(vxCopyTensorPatch(b.tensor, b.rank, start, b.shape, b.stride,
                                buf, VX_READ_ONLY, VX_MEMORY_TYPE_HOST));
        char name[32];
        snprintf(name, sizeof name, "output_%02u.raw", i - inputs);
        file = fopen(name, "wbx");
        if (!file || fwrite(buf, 1, b.bytes, file) != b.bytes) return 1;
        fclose(file);
    }
    for (unsigned i = 0; i < total; i++) vxReleaseTensor(&io[i].tensor);
    vxReleaseNode(&node);
    vxReleaseKernel(&kernel);
    vxReleaseGraph(&graph);
    vxReleaseContext(&context);
    CHECK(nbg_parser_destroy(meta));
    free(io);
    free(data);
    free(buf);
    return 0;
}
