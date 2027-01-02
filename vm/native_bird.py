"""Replay captured Bird XED lists with the stock Adam workers."""
from hashlib import sha256
from struct import unpack_from
from types import SimpleNamespace

if __package__:
    from . import bird_host, native_adam_network, native_jnp, native_scene, native_sema, sema_frame
else:
    import bird_host
    import native_adam_network
    import native_jnp
    import native_scene
    import native_sema
    import sema_frame

LIST = 0x10752600
PARAMETERS = 0x10752900
RESULT = 0x0fff0000
LIST_BYTES = 0x180
PARAMETER_BYTES = 0x2640
MAX_REGIONS = 8
JNP_OFFSET = 0x25e0
RESIZE = native_sema.RESIZE
CONVERT = native_sema.CONVERT


def result_size(regions):
    if not 1 <= regions <= MAX_REGIONS:
        raise ValueError("Expected one to eight Bird regions")
    return 0xa0 + regions * 0x180


def _pair(word):
    return word & 0xffff, word >> 16


def _crop(frame, box, w, h):
    """Approximate the captured transform as a clipped, area-averaged UYVY crop."""
    x0, y0, x1, y1 = box
    input_w, input_h = x1 - x0, y1 - y0
    if not (0 <= x0 < 640 and 0 <= y0 < 360 and input_w > 0 and input_h > 0 and
            not ((x0 | x1 | w) & 1)):
        raise ValueError("Expected an even-aligned packed UYVY crop")
    vertical = tuple(native_scene.box_weights(input_h, h))
    packed = bytearray(2 * w * h)

    def plane(source, target, step, offset):
        horizontal = tuple(native_scene.box_weights(source, target))
        weight = source * input_h
        fill = 0 if step == 2 else 128
        return bytes(
            (sum((frame[(y0 + y) * 1280 + x0 * 2 + x * step + offset]
                  if y0 + y < 360 and x0 * 2 + x * step + offset < 1280 else fill) * wy * wx
                 for y, wy in row for x, wx in col) + weight // 2) // weight
            for row in vertical for col in horizontal
        )

    packed[1::2] = plane(input_w, w, 2, 1)
    packed[::4] = plane(input_w // 2, w // 2, 4, 0)
    packed[2::4] = plane(input_w // 2, w // 2, 4, 2)
    return bytes(packed)


class BirdMachine(native_sema.SegmentationMachine):
    list_base = LIST

    def __init__(self, data, parameters, frame):
        if len(data) != LIST_BYTES or len(parameters) != PARAMETER_BYTES:
            raise ValueError("Expected the complete captured Bird command and parameter block")
        count, = unpack_from("<I", data)
        self.regions = (count - 1) // 2
        self.result_size = result_size(self.regions)
        self.operations = 2 * self.regions
        self.crop_offsets = tuple(i * 0xa8 for i in range(self.regions))
        graph_offsets = tuple(0x540 + i * 0x414 for i in range(self.regions))
        schedule = (tuple((0, 2, PARAMETERS + offset) for offset in self.crop_offsets) +
                    tuple((1, 2, PARAMETERS + offset) for offset in graph_offsets) +
                    ((2, 2, PARAMETERS + JNP_OFFSET),))
        if count != len(schedule) or tuple(
                unpack_from("<HHI", data, 4 + 8 * i) for i in range(count)) != schedule:
            raise ValueError("Unexpected captured Bird XED schedule")
        if len(frame) != sema_frame.LEVEL0_BYTES:
            raise ValueError("Expected one captured 640x360 UYVY frame")
        sources = {unpack_from("<I", parameters, offset + 0x64)[0] for offset in self.crop_offsets}
        if len(sources) != 1 or not sources <= {0x13000000, 0x13258000}:
            raise ValueError("Expected all Bird crops to use the captured frame bank")
        self.job = SimpleNamespace(graphs=[parameters[offset:offset + 0x414] for offset in graph_offsets])
        self.peaks = native_jnp.maximum
        self.jnp = None
        self.frame = frame
        self.parameters = parameters
        self.fills = []
        super().__init__(b"", True, sources.pop())
        self.cpu.mem_map(LIST & ~0xfff, 0x3000)
        self.cpu.mem_write(LIST, data)
        self.cpu.mem_write(PARAMETERS, parameters)
        self.cpu.mem_write(self.source, frame)

    def irq(self, number):
        # The clipped crop launches a converter clear before normal conversion.
        # It waits on mask 2, which the shared harness otherwise associates with
        # its earlier initialization timer. Deliver the pending converter IRQ.
        if (number == 52 and self.word(RESIZE + 0xd8) & 8 and
                self.word(CONVERT) & 1 and self.word(CONVERT + 0xa0) & 1):
            destinations = tuple(self.word(CONVERT + offset) for offset in (0x60, 0x68, 0x70))
            offset = self.crop_offsets[len(self.stages) // 2]
            extent, = unpack_from("<I", self.parameters, offset + 0x78)
            width, height = _pair(extent)
            if (self.word(CONVERT + 0x78), self.word(CONVERT + 0x44)) != (extent, width):
                raise ValueError("Unexpected Bird converter padding extent")
            for destination in destinations:
                self.cpu.mem_write(destination, bytes(width * height))
            self.fills.append([hex(p) for p in destinations])
            self.put(CONVERT, 0)
            self.put(CONVERT + 0xc, 1)
            super().irq(140)
            self.put(CONVERT + 0xc, 0)
            return
        return super().irq(number)

    def device_event(self):
        if self.packet is not None and self.words(native_jnp.JNP + 0x14, 2) == (3, 1):
            return native_jnp.EyeMachine.device_event(self)
        if self.word(RESIZE + 0xd8) & 8:
            self.put(RESIZE + 0xd8, self.word(RESIZE + 0xd8) & ~8)
        return super().device_event()

    def transfer(self):
        stage = self.stages[-1]
        index = (len(self.stages) - 1) // 2
        offset = self.crop_offsets[index]
        dims, = unpack_from("<I", self.parameters, offset + 0x70)
        w, h = _pair(dims)
        width, height = _pair(unpack_from("<I", self.parameters, offset + 0x78)[0])
        rgb = unpack_from("<3I", self.parameters, offset + 0x84)
        if stage["irq"] == 141:
            x0, y0 = _pair(unpack_from("<I", self.parameters, offset + 0x98)[0])
            x1, y1 = _pair(unpack_from("<I", self.parameters, offset + 0xa4)[0])
            stage["crop"] = [x0, y0, x1, y1]
            stage["size"] = [w, h]
            stage["transform_words"] = [f"{value:08x}" for value in self.words(RESIZE + 0x1c0, 9)]
            destination = self.word(RESIZE + 0x110)
            pitch = self.word(RESIZE + 0xb0)
            if (self.word(RESIZE + 0x100), self.word(RESIZE + 0x88), self.word(RESIZE + 0x9c)) != (
                    self.source, 640 * 2, (h - 1) << 16 | (w - 1)) or pitch < 2 * w:
                raise ValueError("Unexpected Bird resize source, destination or geometry")
            packed = _crop(self.frame, (x0, y0, x1, y1), w, h)
            for row in range(h):
                start = row * w * 2
                self.cpu.mem_write(destination + row * pitch, packed[start:start + 2 * w])
            return
        destinations = tuple(self.word(CONVERT + field) for field in (0x60, 0x68, 0x70))
        pitch = self.word(CONVERT + 0x44)
        source, source_pitch = self.word(CONVERT + 0x48), self.word(CONVERT + 0x40)
        if ((self.word(CONVERT + 0x78), self.word(CONVERT + 0x7c)) != (dims, 2) or
                source_pitch < 2 * w or pitch != width):
            raise ValueError("Unexpected Bird converter geometry")
        delta = destinations[0] - rgb[0]
        dst_y, dst_x = divmod(delta, pitch)
        # The signed descriptor offset differs from the actual placement in the
        # captures. Use the programmed converter destination to place pixels.
        pad_x, pad_y = unpack_from("<hh", self.parameters, offset + 0x94)
        stage.update(destination_offset=[dst_x, dst_y], descriptor_offset=[pad_x, pad_y],
                     source_pitch=source_pitch, destination_pitch=pitch)
        if (not (0 <= dst_y and dst_y + h <= height) or
                dst_x + w > width or destinations != tuple(base + delta for base in rgb)):
            raise ValueError("Unexpected Bird converter bindings")
        plane_bytes = w * h
        packed = b"".join(self.cpu.mem_read(source + row * source_pitch, 2 * w) for row in range(h))
        planar = native_sema.pixels.planar_rgb(packed, plane_bytes)
        for i, destination in enumerate(destinations):
            for row in range(h):
                start = i * plane_bytes + row * w
                self.cpu.mem_write(destination + row * pitch, planar[start:start + w])


def replay(list_data, parameters, *, graph, frame, execute):
    """Return the native Bird result and a report for each requested slot 7 run."""
    if sha256(graph).hexdigest() != bird_host.SLOTS[7]["sha256"]:
        raise ValueError("Expected the unchanged captured slot 7 graph span")
    machine = BirdMachine(list_data, parameters, frame)
    inputs = []

    def infer(slot, image):
        index = len(inputs)
        if slot != 7 or index >= len(machine.job.graphs):
            raise ValueError("Unexpected Bird graph invocation")
        inputs.append(sha256(image).hexdigest())
        outputs = list(execute(image))
        if tuple(map(len, outputs)) != bird_host.OUTPUT_SIZES[7]:
            raise ValueError("Unexpected Bird graph output sizes")
        for i in bird_host.PLACEHOLDERS[slot]:
            address, _ = network.outputs[i]
            outputs[i] = bytes(machine.cpu.mem_read(address, len(outputs[i])))
        return outputs

    network = native_adam_network.AdamEyeNetwork(machine, infer)
    network.load(graph)
    command = [0, LIST, LIST_BYTES, 0]
    ack = machine.submit(command)
    if len(inputs) != machine.regions or machine.interrupts[native_jnp.JNP_IRQ] != 1:
        raise RuntimeError("The native Bird list did not finish its crops and JNP packing")
    result = bytes(machine.cpu.mem_read(RESULT, machine.result_size))
    return result, dict(
        command=command, ack=ack, gpio_levels=machine.edges,
        frame_sha256=sha256(frame).hexdigest(), list_sha256=sha256(list_data).hexdigest(),
        parameters_sha256=sha256(parameters).hexdigest(), graph_sha256=sha256(graph).hexdigest(),
        result_sha256=sha256(result).hexdigest(), stages=machine.stages,
        jnp=machine.jnp, inputs=inputs, regions=machine.regions, padding_fills=machine.fills,
        output=dict(address=hex(RESULT), bytes=machine.result_size),
        preprocessing="Axis-aligned UYVY area sampling with black edge padding and Q11 conversion",
        peak_model="One strongest cell per plane at or above threshold",
    )
