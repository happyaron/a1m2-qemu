"""Replay one captured Adam list containing XED followed by XHD."""
from hashlib import sha256
from struct import unpack_from
from types import SimpleNamespace

if __package__:
    from . import bird_host, native_adam_network as vip, native_bird as eye, native_body as body
    from . import native_jnp, native_sema, sema_frame
else:
    import bird_host
    import native_adam_network as vip
    import native_bird as eye
    import native_body as body
    import native_jnp
    import native_sema
    import sema_frame

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0

PARAMETER_BYTES = eye.PARAMETER_BYTES + body.PARAMETER_BYTES
BODY_OFFSET = eye.PARAMETER_BYTES


class MixedMachine(eye.BirdMachine):
    def __init__(self, data, parameters, frame, completion_level):
        if len(data) != eye.LIST_BYTES or len(parameters) != PARAMETER_BYTES:
            raise ValueError("Expected the complete mixed XED and XHD request")
        count, = unpack_from("<I", data)
        self.regions = (count - 4) // 2
        self.result_size = eye.result_size(self.regions)
        eye_crops = tuple(i * 0xa8 for i in range(self.regions))
        eye_graphs = tuple(0x540 + i * 0x414 for i in range(self.regions))
        offsets = (tuple((0, 2, offset) for offset in eye_crops) +
                   tuple((1, 2, offset) for offset in eye_graphs) +
                   ((2, 2, eye.JNP_OFFSET), (0, 2, BODY_OFFSET),
                    (1, 2, BODY_OFFSET + 0xa8), (0x10, 3, BODY_OFFSET + 0x4bc)))
        schedule = tuple((operation, kind, eye.PARAMETERS + offset) for operation, kind, offset in offsets)
        if count != len(schedule) or tuple(unpack_from("<HHI", data, 4 + 8 * i)
                                           for i in range(count)) != schedule:
            raise ValueError("Unexpected mixed XED and XHD schedule")
        self.crop_offsets = (*eye_crops, BODY_OFFSET)
        self.graph_offsets = (*eye_graphs, BODY_OFFSET + 0xa8)
        sources = {unpack_from("<I", parameters, offset + 0x64)[0] for offset in self.crop_offsets}
        if len(sources) != 1 or not sources <= {0x13000000, 0x13258000}:
            raise ValueError("Expected one shared frame bank in the mixed request")
        if len(frame) != sema_frame.LEVEL0_BYTES:
            raise ValueError("Expected one packed 640x360 UYVY frame")
        self.result = eye.RESULT + self.result_size
        if (unpack_from("<I", parameters, eye.JNP_OFFSET + 0x10)[0],
                unpack_from("<I", parameters, BODY_OFFSET + 0x4c4)[0]) != (eye.RESULT + 0x80, self.result):
            raise ValueError("Mixed result bindings do not form the contiguous result span")
        self.scratch, = unpack_from("<I", parameters, BODY_OFFSET + 0x510)
        self.completion_level = completion_level
        self.operations = 2 * len(self.crop_offsets)
        self.job = SimpleNamespace(graphs=[parameters[offset:offset + 0x414] for offset in eye_graphs])
        self.peaks = native_jnp.maximum
        self.jnp = None
        self.dma = []
        self.fills = []
        self.frame = frame
        self.parameters = parameters
        native_sema.SegmentationMachine.__init__(self, b"", True, sources.pop())
        start = eye.LIST & ~0xfff
        end = (eye.PARAMETERS + len(parameters) + 0xfff) & ~0xfff
        self.cpu.mem_map(start, end - start)
        self.cpu.mem_write(eye.LIST, data)
        self.cpu.mem_write(eye.PARAMETERS, parameters)
        self.cpu.mem_write(self.source, frame)
        self.cpu.hook_add(UC_HOOK_CODE, self.copy_postprocess_table,
                          begin=body.POSTPROCESS_DMA, end=body.POSTPROCESS_DMA)

    copy_postprocess_table = body.BodyMachine.copy_postprocess_table


class MixedNetwork(vip.AdamNetwork):
    """Serve the two registered graphs through distinct VIP handles."""

    buffer_objects = tuple(vip.BUFFER_OBJECTS[0] + index * 0x48 for index in range(27))

    def __init__(self, machine, execute):
        super().__init__(machine)
        self.execute = execute
        self.graph_calls = []
        self.addresses = {}
        self.handles = {}

    def load_graphs(self, graphs):
        models = (vip.AdamEyeNetwork, body.BodyNetwork)
        spans = [(vip.adam.NB_BASE + vip.SLOTS[model.graph]["start"], graphs[model.graph], model)
                 for model in models]
        start = spans[0][0] & ~0xfff
        end = (spans[-1][0] + len(spans[-1][1]) + 0xfff) & ~0xfff
        self.cpu.mem_map(start, end - start)
        controller = self.machine.word(native_jnp.SCHEDULER + 0x48)
        create = self.machine.word(self.machine.word(controller) + 0x40)
        for index, (address, graph, model) in enumerate(spans):
            slot = model.graph
            if len(graph) != vip.SLOTS[slot]["size"] or sha256(graph).hexdigest() != vip.SLOTS[slot]["sha256"]:
                raise ValueError(f"Expected the stock slot {slot} graph span")
            handle = vip.NETWORK_HANDLE + 4 * index
            state = SimpleNamespace(handle=handle, graph=slot, graph_bytes=graph, graph_address=address,
                                    input_shapes=model.input_shapes, output_shapes=model.output_shapes,
                                    inputs={}, outputs={})
            self.addresses[address] = state
            self.handles[handle] = state
            self.cpu.mem_write(address, graph)
            if self.machine.call(create, controller, slot, address, len(graph)):
                raise RuntimeError(f"Adam slot {slot} registration failed")

    def vip_service(self, cpu, address, size, data):
        first, _, _, destination = (cpu.reg_read(reg) for reg in vip.ARGUMENTS)
        if address in (vip.VIP_ALLOCATE, vip.VIP_FREE):
            return super().vip_service(cpu, address, size, data)
        state = self.addresses[first] if address == vip.VIP_CREATE else self.handles[first]
        self.graph = state.graph
        self.graph_address, self.graph_bytes = state.graph_address, state.graph_bytes
        self.input_shapes, self.output_shapes = state.input_shapes, state.output_shapes
        self.inputs, self.outputs = state.inputs, state.outputs
        if address != vip.VIP_CREATE:
            cpu.reg_write(UC_ARM_REG_R0, vip.NETWORK_HANDLE)
        super().vip_service(cpu, address, size, data)
        if address == vip.VIP_CREATE:
            self.machine.put(destination, state.handle)

    def run_graph(self):
        index = len(self.graph_calls)
        parameter = self.machine.graph_offsets[index]
        expected = 7 if index < self.machine.regions else 8
        sizes = bird_host.OUTPUT_SIZES[expected]
        bindings = tuple(unpack_from("<II", self.machine.parameters, parameter + 0x214 + 8 * i)
                         for i in range(len(sizes)))
        source = unpack_from("<II", self.machine.parameters, parameter + 0x14)
        if (self.graph != expected or self.inputs != {0: source} or
                tuple(self.outputs[i] for i in range(len(sizes))) != bindings or
                source[1] != bird_host.INPUT_SIDES[expected] ** 2 * 3 or
                (expected == 8 and self.machine.jnp is None)):
            raise ValueError("Unexpected native mixed graph bindings or execution order")
        image = bytes(self.cpu.mem_read(*source))
        outputs = tuple(self.execute(expected, image))
        if tuple(map(len, outputs)) != sizes:
            raise ValueError(f"Unexpected slot {expected} graph output sizes")
        for index, ((address, capacity), tensor) in enumerate(zip(bindings, outputs, strict=True)):
            if len(tensor) > capacity:
                raise ValueError(f"Slot {expected} tensor exceeds its native binding")
            if index not in bird_host.PLACEHOLDERS[expected]:
                self.cpu.mem_write(address, tensor)
        self.graph_calls.append(dict(slot=expected, input_sha256=sha256(image).hexdigest()))
        self.inputs.clear()
        self.outputs.clear()


def replay(list_data, parameters, *, graphs, frame, execute, completion_level=0):
    """Return the contiguous native result and shared HIF completion report."""
    machine = MixedMachine(list_data, parameters, frame, completion_level)
    network = MixedNetwork(machine, execute)
    network.load_graphs(graphs)
    command = [0, eye.LIST, eye.LIST_BYTES, 0]
    ack = machine.submit(command)
    if (len(network.graph_calls) != machine.regions + 1 or len(machine.dma) != 1 or
            machine.interrupts[native_jnp.JNP_IRQ] != 1):
        raise RuntimeError("The original Adam list did not finish both postprocessors")
    size = machine.result_size + body.RESULT_BYTES
    result = bytes(machine.cpu.mem_read(eye.RESULT, size))
    count, = unpack_from("<I", result, machine.result_size)
    valid_bytes = 4 + 12 * count
    if valid_bytes > body.RESULT_BYTES or [machine.result, valid_bytes, 3, 2] not in machine.cache:
        raise RuntimeError("Missing native XHD result cache clean")
    return result, dict(
        command=command, ack=ack, gpio_levels=machine.edges, regions=machine.regions,
        frame_sha256=sha256(frame).hexdigest(), list_sha256=sha256(list_data).hexdigest(),
        parameters_sha256=sha256(parameters).hexdigest(), result_sha256=sha256(result).hexdigest(),
        graph_ids=[call["slot"] for call in network.graph_calls],
        graph_sha256={slot: sha256(graph).hexdigest() for slot, graph in graphs.items()},
        inputs=network.graph_calls, stages=machine.stages, padding_fills=machine.fills,
        jnp=machine.jnp, postprocess_dma=machine.dma, count=count,
        preprocessing="Axis-aligned UYVY area sampling with black edge padding and Q11 conversion",
        peak_model="One strongest cell per plane at or above threshold",
        output=dict(address=hex(eye.RESULT), bytes=size),
        xed=dict(address=hex(eye.RESULT), bytes=machine.result_size),
        xhd=dict(address=hex(machine.result), bytes=body.RESULT_BYTES, valid_bytes=valid_bytes),
    )
