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
#ifndef VSIM_NBG_6414
#include <tim/utils/nbg_parser/nbg_parser.h>
#endif

#define CHECK(call) do { int status = (call); if (status != 0) { \
    fprintf(stderr, "%s failed with %d\n", #call, status); exit(1); \
} } while (0)

typedef struct {
    vx_tensor tensor;
    vx_size shape[6], stride[6], bytes;
    vx_uint32 rank;
} Buffer;

static Buffer bind_tensor(vx_context context, vx_node node, void *meta, unsigned i, unsigned inputs) {
    Buffer b = {.bytes = 1};
    vx_uint32 dims[6];
    vx_tensor_create_params_t spec = {
        .sizes = dims, .data_format = VX_TYPE_UINT8, .quant_format = VX_QUANT_AFFINE_SCALE
    };
#ifdef VSIM_NBG_6414
    // The external parser stops at NBG 0x10014. Query the imported kernel
    // directly so 0x10016 (slot 18) uses the SDK's own tensor metadata.
    (void)meta;
    vx_parameter param = vxGetParameterByIndex(node, i);
    vx_meta_format format;
    vx_enum type, quant, direction;
    vx_size rank;
    CHECK(vxQueryParameter(param, VX_PARAMETER_DIRECTION, &direction, sizeof direction));
    CHECK(vxQueryParameter(param, VX_PARAMETER_META_FORMAT, &format, sizeof format));
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_DATA_TYPE, &type, sizeof type));
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_QUANT_FORMAT, &quant, sizeof quant));
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_NUMBER_OF_DIMS, &rank, sizeof rank));
    if (direction != (i < inputs ? VX_INPUT : VX_OUTPUT) || type != VX_TYPE_UINT8 ||
        quant != VX_QUANT_AFFINE_SCALE || !rank || rank > 6)
        exit(1);
    b.rank = rank;
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_DIMS, b.shape, rank * sizeof *b.shape));
    for (unsigned j = 0; j < rank; j++) dims[j] = b.shape[j];
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_SCALE, &spec.quant_data.affine.scale, sizeof(float)));
    CHECK(vxQueryMetaFormatAttribute(format, VX_TENSOR_ZERO_POINT, &spec.quant_data.affine.zeroPoint, sizeof(int)));
    CHECK(vxReleaseParameter(&param));
#else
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
#endif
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
    FILE *file;
#ifdef VSIM_NBG_6414
    void *meta = NULL;
    unsigned inputs = argc - 2, total;
#else
    file = fopen(argv[1], "rb");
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
    unsigned total = inputs + outputs;
#endif
    vx_context context = vxCreateContext();
    vx_graph graph = vxCreateGraph(context);
    vx_kernel kernel = vxImportKernelFromURL(context, VX_VIVANTE_IMPORT_KERNEL_FROM_FILE, argv[1]);
    CHECK(vxGetStatus((vx_reference)kernel));
    vx_node node = vxCreateGenericNode(graph, kernel);
    CHECK(vxGetStatus((vx_reference)node));
#ifdef VSIM_NBG_6414
    CHECK(vxQueryKernel(kernel, VX_KERNEL_PARAMETERS, &total, sizeof total));
    if (total <= inputs) return 1;
#endif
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
#ifndef VSIM_NBG_6414
    CHECK(nbg_parser_destroy(meta));
    free(data);
#endif
    free(io);
    free(buf);
    return 0;
}
