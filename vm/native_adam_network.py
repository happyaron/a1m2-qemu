"""Supply a host slot 7 graph at α1 II 4.00 Adam's VIP Lite boundary."""

from struct import pack

if __package__:
    from . import native_adam as adam
    from .adam_power import HIF
    from .native_adam_dispatch import ARGUMENTS
else:
    import native_adam as adam
    from adam_power import HIF
    from native_adam_dispatch import ARGUMENTS

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0

VIP_CREATE = 0x0FE325D0
VIP_QUERY_NETWORK = 0x0FE3295C
VIP_PREPARE = 0x0FE32A14
VIP_QUERY_INPUT = 0x0FE32ACC
VIP_QUERY_OUTPUT = 0x0FE32B28
VIP_SET_INPUT = 0x0FE32B84
VIP_SET_OUTPUT = 0x0FE32BE0
VIP_RUN = 0x0FE32C3C
VIP_RUN_RETURN = 0x0FE86110
VIP_ALLOCATE = 0x0FE40198
VIP_FREE = 0x0FE402D4

GRAPH = 7
GRAPH_ADDRESS = adam.NB_BASE + 9_179_216
GRAPH_BYTES = 1_808_960
INPUT_BYTES = 128 * 128 * 3
OUTPUT_BYTES = (3, 3072, 3, 3)
OUTPUT_CAPACITIES = (4, 3072, 4, 4)
INPUT_SHAPES = ((128, 128, 3),)
OUTPUT_SHAPES = ((3,), (32, 32, 3), (3,), (3,))

# Private synthetic VIP handles in the ARM replay's scratch mapping.
NETWORK_HANDLE = adam.MANAGER + 0x800
BUFFER_OBJECTS = tuple(adam.MANAGER + 0x1000 + index * 0x48 for index in range(5))


class AdamEyeNetwork:
    """Use execute(slot, crop) after Adam selects and binds the eye graph."""

    def __init__(self, machine, execute):
        self.machine = machine
        self.cpu = cpu = machine.cpu
        self.execute = execute
        self.inputs = {}
        self.outputs = {}
        self.allocations = set()
        self.graph_calls = []
        self.graph_address = None
        self.graph_bytes = None
        for address in (
            VIP_CREATE, VIP_QUERY_NETWORK, VIP_PREPARE, VIP_QUERY_INPUT, VIP_QUERY_OUTPUT,
            VIP_SET_INPUT, VIP_SET_OUTPUT, VIP_RUN, VIP_ALLOCATE, VIP_FREE,
        ):
            cpu.hook_add(UC_HOOK_CODE, self.vip_service, begin=address, end=address)

    def load(self, graph_bytes, *, address=GRAPH_ADDRESS, scheduler=HIF + 4):
        """Register the captured slot 7 span through the native NPU controller.

        Pass the full span from the CP's dictionary load request, including
        its zero padding for R6. The caller supplies the same graph to the
        host backend used by execute. Initialize the scheduler before load.
        """
        if len(graph_bytes) != GRAPH_BYTES:
            raise ValueError("Expected the full Adam slot 7 transfer span")
        self.graph_address = address
        self.graph_bytes = graph_bytes
        start = address & ~4095
        end = (address + len(graph_bytes) + 4095) & ~4095
        self.cpu.mem_map(start, end - start)
        self.cpu.mem_write(address, graph_bytes)

        machine = self.machine
        controller = machine.word(scheduler + 0x48)
        create = machine.word(machine.word(controller) + 0x40)
        if machine.call(create, controller, GRAPH, address, len(graph_bytes)):
            raise RuntimeError("Adam slot 7 registration failed")

    def vip_service(self, cpu, address, _size, _data):
        r0, r1, r2, r3 = (cpu.reg_read(register) for register in ARGUMENTS)
        if address == VIP_CREATE:
            if (r0, r1, r2) != (self.graph_address, GRAPH_BYTES, 2):
                raise ValueError("Native VIP create arguments differ from the slot 7 transfer")
            if cpu.mem_read(r0, r1) != self.graph_bytes:
                raise ValueError("Native VIP create data differs from the slot 7 transfer")
            self.machine.put(r3, NETWORK_HANDLE)
        elif address == VIP_QUERY_NETWORK and r0 == NETWORK_HANDLE:
            self.machine.put(r2, {1: len(INPUT_SHAPES), 2: len(OUTPUT_SHAPES)}[r1])
        elif address == VIP_PREPARE and r0 == NETWORK_HANDLE:
            pass
        elif address in (VIP_QUERY_INPUT, VIP_QUERY_OUTPUT) and r0 == NETWORK_HANDLE:
            shape = (INPUT_SHAPES if address == VIP_QUERY_INPUT else OUTPUT_SHAPES)[r1]
            # The native buffer constructor needs the shape and byte format.
            # The host supplies the actual quantization for graph execution.
            properties = {0: (2,), 1: (len(shape),), 2: shape, 3: (2,), 5: (0x3F800000,), 6: (0,)}
            values = properties[r2]
            cpu.mem_write(r3, pack(f"<{len(values)}I", *values))
        elif address == VIP_ALLOCATE and r0 == 0x48:
            pointer = next(buffer for buffer in BUFFER_OBJECTS if buffer not in self.allocations)
            self.allocations.add(pointer)
            cpu.mem_write(pointer, bytes(r0))
            self.machine.put(r1, pointer)
        elif address == VIP_FREE:
            self.allocations.remove(r0)
        elif address in (VIP_SET_INPUT, VIP_SET_OUTPUT) and r0 == NETWORK_HANDLE:
            # Read the physical address and capacity from the buffer Adam built.
            bindings = self.inputs if address == VIP_SET_INPUT else self.outputs
            bindings[r1] = self.machine.words(r2 + 12, 2)
        elif address == VIP_RUN and r0 == NETWORK_HANDLE:
            self.run_graph()
        else:
            raise RuntimeError(f"Unexpected arguments at Adam VIP service {address:#x}")
        cpu.reg_write(UC_ARM_REG_R0, 0)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def run_graph(self):
        cpu = self.cpu
        if cpu.reg_read(UC_ARM_REG_LR) != VIP_RUN_RETURN:
            raise RuntimeError("Unexpected caller of Adam vip_run_network")
        source = self.inputs[0]
        destinations = tuple(self.outputs[index] for index in range(len(OUTPUT_BYTES)))
        if source[1] != INPUT_BYTES or tuple(size for _, size in destinations) != OUTPUT_CAPACITIES:
            raise ValueError("Unexpected Adam slot 7 buffer layout")
        results = tuple(self.execute(GRAPH, bytes(cpu.mem_read(*source))))
        if tuple(map(len, results)) != OUTPUT_BYTES:
            raise ValueError("Unexpected Adam slot 7 output sizes")
        for (address, _), result in zip(destinations, results):
            cpu.mem_write(address, result)
        self.graph_calls.append((GRAPH, source, destinations))
        self.inputs.clear()
        self.outputs.clear()
