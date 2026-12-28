/* Host implementation for the isolated Adam replay's network import call. */
#include <stdio.h>
#include <VX/vx.h>
#include <VX/vx_khr_import_kernel.h>

int main(int argc, char **argv)
{
    if (argc != 2)
        return 2;
    vx_context context = vxCreateContext();
    vx_graph graph = vxCreateGraph(context);
    vx_kernel kernel = vxImportKernelFromURL(context, VX_VIVANTE_IMPORT_KERNEL_FROM_FILE, argv[1]);
    vx_status status = vxGetStatus((vx_reference)kernel);
    if (status == VX_SUCCESS) {
        vx_node node = vxCreateGenericNode(graph, kernel);
        status = vxGetStatus((vx_reference)node);
        if (node)
            vxReleaseNode(&node);
    }
    if (kernel)
        vxReleaseKernel(&kernel);
    vxReleaseGraph(&graph);
    vxReleaseContext(&context);
    if (status != VX_SUCCESS)
        fprintf(stderr, "OpenVX import or node creation failed (%d)\n", status);
    return status != VX_SUCCESS;
}
