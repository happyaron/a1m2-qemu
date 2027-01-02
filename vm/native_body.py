"""Run the stock Adam slot 8 scheduler and its XHD CPU postprocessor."""
from hashlib import sha256
from struct import pack, unpack_from

if __package__:
    from . import bird_host, native_adam_network as vip, native_xhd as cp
    from . import native_scene
    from .native_eye_job import BACKUP, TUNING, TUNING_SHA256, tuning
else:
    import bird_host
    import native_adam_network as vip
    import native_scene
    import native_xhd as cp
    from native_eye_job import BACKUP, TUNING, TUNING_SHA256, tuning

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_FPEXC, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0,
)

sema = native_scene.sema
GRAPH = 8
LIST = 0x10752600
PARAMETERS = 0x10752900
PARAMETER_BYTES = 0x520
RESULT = 0x0fff0000
RESULT_BYTES = 0x260
SIDE = 320
RGB = 0x0ff00000
SCALED = 0x0ff80000
SYNTHETIC_SOURCE = 0x13000000
OUTPUT_SIZES = bird_host.OUTPUT_SIZES[GRAPH]
POSTPROCESS_DMA = 0x0fe1dd34


def synthetic_list(image=None, *, backup=BACKUP):
    """Build a one-ROI slot 8 request with the stock CP driver."""
    f = cp.Fixture(cp.CP_IMAGE.read_bytes() if image is None else image)
    selector, driver = f.choose_driver(2)
    if selector != 1:
        raise ValueError("Expected the stock Bird XHD route")
    f.cpu.cpr_write(15, 0, 1, 0, 2, 0, False, 0xf << 20)
    f.cpu.reg_write(UC_ARM_REG_FPEXC, 1 << 30)
    f.cpu.mem_map(0x01739000, 4096)
    f.cpu.mem_write(TUNING, tuning(backup, 0x11, TUNING_SHA256))
    f.run(f.virtual_method(driver, 0x1c), args=(driver, cp.BLOCK))
    pointers = cp.RAM + 0x3000
    f.write_words(cp.REQUEST, 1, pointers)
    f.write_words(pointers, cp.REGION)
    f.cpu.mem_write(cp.REGION + 8, pack("<4Hh", 320, 180, 320, 320, 0))
    f.run(f.virtual_method(driver, 0x0c), args=(driver, cp.REQUEST, RESULT, 0))
    f.cpu.mem_write(cp.FRAME_INFO, pack("<I4H", SYNTHETIC_SOURCE, 640, 360, 640, 0))
    f.run(f.virtual_method(driver, 0x10), args=(driver, cp.FRAME_INFO))
    schedule = f.descriptors(driver, 1)
    if schedule != ((0, 2, 0), (1, 2, 0xa8), (0x10, 3, 0x4bc)):
        raise ValueError("Unexpected stock XHD schedule")
    data = pack("<I", len(schedule))
    data += b"".join(pack("<HHI", engine, op, PARAMETERS + offset)
                     for engine, op, offset in schedule)
    return data, bytes(f.cpu.mem_read(cp.BLOCK, PARAMETER_BYTES))


class BodyMachine(native_scene.PlanarMachine):
    width = height = SIDE
    scaled, rgb = SCALED, RGB
    operations = 2

    def __init__(self, data, parameters, *, planar=None, frame=None, list_base=LIST,
                 result=RESULT, completion_level=0):
        if len(data) != 0x1c or len(parameters) != PARAMETER_BYTES:
            raise ValueError("Expected one complete slot 8 XHD list")
        count, resize, network, post = unpack_from("<IxxxxIxxxxIxxxxI", data)
        self.parameter_base = resize
        if (count, network - resize, post - resize) != (3, 0xa8, 0x4bc) or any(
                unpack_from("<HH", data, off) != kind
                for off, kind in ((4, (0, 2)), (12, (1, 2)), (20, (0x10, 3)))):
            raise ValueError("Unexpected XHD list entries")
        self.list_base = list_base
        self.result = result
        self.completion_level = completion_level
        self.planar = planar
        self.dma = []
        if (planar is None) == (frame is None):
            raise ValueError("Provide one packed frame or one precomputed planar slot 8 input")
        if planar is not None and len(planar) != 3 * SIDE ** 2:
            raise ValueError("Expected one 320x320 planar slot 8 input")
        if frame is not None and len(frame) != native_scene.sema_frame.LEVEL0_BYTES:
            raise ValueError("Expected one 640x360 packed UYVY frame")
        if unpack_from("<I", parameters, 0x4c4)[0] != result:
            raise ValueError("XHD postprocessor destination differs from the requested result")
        source, = unpack_from("<I", parameters, 0x64)
        self.scratch, = unpack_from("<I", parameters, 0x510)
        super().__init__(b"", True, source)
        if frame is not None:
            self.cpu.mem_write(source, frame)
        start = min(list_base, resize) & ~4095
        end = (max(list_base + len(data), resize + len(parameters)) + 4095) & ~4095
        self.cpu.mem_map(start, end - start)
        self.cpu.mem_write(list_base, data)
        self.cpu.mem_write(resize, parameters)
        self.cpu.hook_add(UC_HOOK_CODE, self.copy_postprocess_table,
                          begin=POSTPROCESS_DMA, end=POSTPROCESS_DMA)

    def copy_postprocess_table(self, cpu, _address, _size, _data):
        """Model the one DMA transfer used by the native XHD postprocessor."""
        target, source, size, _ = (cpu.reg_read(reg) for reg in vip.ARGUMENTS)
        link = cpu.reg_read(UC_ARM_REG_LR)
        if (target, source, size, link) != (0x0fe99aa0, self.scratch, 0xc80a, 0x0fe2a874):
            raise ValueError("Unexpected XHD postprocessor DMA request")
        cpu.mem_write(target, bytes(cpu.mem_read(source, size)))
        self.dma.append(dict(source=hex(source), destination=hex(target), bytes=size))
        cpu.reg_write(UC_ARM_REG_R0, 0)
        cpu.reg_write(UC_ARM_REG_PC, link)

    def transfer(self):
        if self.planar is None:
            return super().transfer()
        if self.stages[-1]["irq"] == 140:
            source = self.word(sema.CONVERT + 0x48)
            destinations = tuple(self.word(sema.CONVERT + i) for i in (0x60, 0x68, 0x70))
            if (self.word(sema.CONVERT + 0x78) != (SIDE << 16 | SIDE) or
                    self.word(sema.CONVERT + 0x7c) != 2 or source != self.scaled or
                    destinations != (RGB, RGB + SIDE ** 2, RGB + 2 * SIDE ** 2)):
                raise ValueError("Unexpected planar binding for cached slot 8 input")
            self.cpu.mem_write(RGB, self.planar)


class BodyNetwork(vip.AdamNetwork):
    graph = GRAPH
    input_shapes = ((SIDE, SIDE, 3, 1),)
    output_shapes = tuple((size,) for size in OUTPUT_SIZES)

    def __init__(self, machine, execute):
        super().__init__(machine)
        self.execute = execute
        self.input_sha256 = None

    def run_graph(self):
        graph_params = self.machine.parameter_base + 0xa8
        destinations = tuple(self.outputs[i] for i in range(len(OUTPUT_SIZES)))
        if (self.inputs != {0: self.machine.words(graph_params + 0x14, 2)} or
                self.inputs[0][1] != SIDE ** 2 * 3 or
                [stage["irq"] for stage in self.machine.stages] != [141, 140] or
                destinations != tuple(self.machine.words(graph_params + 0x214 + i * 8, 2)
                                     for i in range(len(OUTPUT_SIZES)))):
            raise ValueError("Unexpected native slot 8 bindings or preprocessing")
        image = bytes(self.cpu.mem_read(*self.inputs[0]))
        self.input_sha256 = sha256(image).hexdigest()
        outputs = tuple(self.execute(image))
        if tuple(map(len, outputs)) != OUTPUT_SIZES:
            raise ValueError("Unexpected slot 8 graph output sizes")
        for i, (address, capacity) in enumerate(destinations):
            if len(outputs[i]) > capacity:
                raise ValueError(f"Slot 8 graph output {i} exceeds its native binding")
            if i not in bird_host.PLACEHOLDERS[GRAPH]:
                self.cpu.mem_write(address, bytes(outputs[i]))


def replay(data, parameters, *, graph, execute, planar=None, frame=None, list_base=LIST, result=RESULT,
           completion_level=0):
    """Supply graph tensors and let the native scheduler publish XHD bytes."""
    if sha256(graph).hexdigest() != bird_host.SLOTS[GRAPH]["sha256"]:
        raise ValueError("Expected the stock slot 8 graph")
    machine = BodyMachine(data, parameters, planar=planar, frame=frame, list_base=list_base,
                          result=result, completion_level=completion_level)
    network = BodyNetwork(machine, execute)
    network.load(graph)
    command = [0, list_base, len(data), 0]
    ack = machine.submit(command)
    if network.input_sha256 is None or len(machine.dma) != 1:
        raise RuntimeError("The native Adam worker did not execute and postprocess slot 8")
    packed = bytes(machine.cpu.mem_read(result, RESULT_BYTES))
    count, = unpack_from("<I", packed)
    valid_bytes = 4 + 12 * count
    if valid_bytes > RESULT_BYTES or [result, valid_bytes, 3, 2] not in machine.cache:
        raise RuntimeError("Missing native XHD result cache clean")
    return packed, dict(
        command=command, ack=ack, gpio_levels=machine.edges, stages=machine.stages,
        input_sha256=network.input_sha256, result_sha256=sha256(packed).hexdigest(),
        postprocess_dma=machine.dma, count=count,
        output=dict(address=hex(result), bytes=RESULT_BYTES, valid_bytes=valid_bytes))
