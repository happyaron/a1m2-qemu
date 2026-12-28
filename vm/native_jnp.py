"""Run the α1 II Adam XED scheduler and packer with a modeled JNP peak device."""
from dataclasses import asdict
from hashlib import sha256
from struct import pack, unpack_from

if __package__:
    from .adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from .native_eye_job import BLOCK
    from .native_eye_result import consume_eye_result
    from .native_eye_selection import EyeSelector
else:
    from adam_power import PowerMachine, adam, adam_params, HIF, HIF_CONSTRUCTOR, COMMAND_WORKER
    from native_eye_job import BLOCK
    from native_eye_result import consume_eye_result
    from native_eye_selection import EyeSelector

HIF_TASK = 0x0FE1FD28
SCHEDULER = HIF + 4
LIST = 0x16DFE000
JNP = 0x03003000
JNP_OUTPUT = 0x030023A0
JNP_IRQ = 95


def maximum(plane, threshold):
    """Surrogate only. One strongest cell, center coordinates and high six score bits."""
    code = max(plane)
    if code < threshold:
        return ()
    y, x = divmod(plane.index(code), 32)
    return (((code >> 2) << 26) | ((x * 64 + 32) << 13) | (y * 64 + 32),)


class EyeMachine(PowerMachine):
    def __init__(self, job, peaks=maximum):
        super().__init__(adam_params.parameters())
        self.job = job
        self.peaks = peaks
        self.jnp = None
        self.selector = None
        self.cpu.mem_map(BLOCK, 0x4000)
        self.cpu.mem_map(0x0FF00000, 0x100000)
        self.cpu.mem_map(0x03002000, 0x2000)
        self.cpu.mem_write(BLOCK, job.parameters)
        for entry in self.words(0x0FE93140, 15):
            self.call(entry)
        self.call(HIF_CONSTRUCTOR, HIF)
        self.table = self.word(SCHEDULER)
        # Initializes all four controllers and the native procedure lookup.
        self.call(self.word(self.table + 8), SCHEDULER)

    def device_event(self):
        if self.packet is None:
            return super().device_event()  # VIP initialization before any XED job
        if self.words(JNP + 0x14, 2) != (3, 1):
            raise RuntimeError("No JNP start request")
        planes = 1 + (self.word(JNP + 0x3C) >> 24 & 31)
        source = self.word(JNP + 0xC8)
        pitch = self.word(JNP + 0xDC)
        output = self.word(JNP_OUTPUT)
        if (planes != 3 * len(self.job.graphs) or self.word(JNP + 0x20) != 0x1F1F
                or pitch != 1024 or output != 0x0FF8E000):
            raise RuntimeError("Unexpected XED peak device setup")
        thresholds = list(self.cpu.mem_read(JNP + 0x28, 3))
        counts = bytearray(24)
        words = []
        heatmaps = []
        for region, graph in enumerate(self.job.graphs):
            address, size = unpack_from("<II", graph, 0x21C)
            if (address, size) != (source + region * 3 * pitch, 3 * pitch):
                raise RuntimeError("Graph output and JNP source differ")
            data = bytes(self.cpu.mem_read(address, size))
            heatmaps.append(sha256(data).hexdigest())
            for channel, threshold in enumerate(thresholds):
                plane = data[channel * pitch:(channel + 1) * pitch]
                points = self.peaks(plane, threshold)
                if len(points) > 31:
                    raise ValueError("JNP count exceeds five bits")
                counts[region * 3 + channel] = len(points)
                words.extend(points)
        # Only the peripheral produces the dense scratch words and count registers.
        # Sony's IRQ, driver and 0xfe26460 perform the actual CP result packing.
        self.cpu.mem_write(JNP + 0xA8, bytes(counts))
        if words:
            self.cpu.mem_write(output, pack(f"<{len(words)}I", *words))
        self.jnp = dict(input=source, scratch=output, planes=planes, pitch=pitch,
                        threshold_bytes=thresholds, counts=list(counts[:planes]), heatmaps=heatmaps)
        self.irq(JNP_IRQ)

    def dispatch(self, schedule):
        descriptors = b"".join(pack("<HHI", proc, op, BLOCK + offset)
                               for proc, op, offset in schedule)
        request = pack("<I", len(schedule)) + descriptors
        self.cpu.mem_write(LIST, request)
        self.call(0x0FE1DE34)  # Initialize native GPIO descriptors.
        self.cpu.mem_write(HIF + 0x230, pack("<4I", 1, 2, 3, 1))  # Queue IDs, cyclic handler ID
        self.cpu.mem_write(adam.COMMAND, pack("<4I", 0, LIST, len(request), 0))
        self.queues[1].append(pack("<I", 0))  # HIF general-command selector
        self.run_until_blocked(HIF_TASK)
        completion = self.run_task(COMMAND_WORKER)
        self.status = completion[32]
        self.queues[1].append(completion)
        self.run_until_blocked(HIF_TASK)
        self.mailbox = self.words(adam.COMMAND, 4)
        if self.status or self.mailbox != (0, LIST, len(request), 1) or self.interrupts[JNP_IRQ] != 1:
            raise RuntimeError(f"Adam XED execution failed (status {self.status}, "
                               f"ack {self.mailbox[3]}, JNP IRQs {self.interrupts[JNP_IRQ]})")
        return bytes(self.cpu.mem_read(self.job.result, self.job.result_size))

    def consume(self, data):
        records = consume_eye_result(self.job.fixture, self.job.driver, data)
        if self.selector is None:
            self.selector = EyeSelector(self.job)
        out = []
        for result in records:
            record = asdict(result)
            record["record_sha256"] = sha256(record.pop("record")).hexdigest()
            record["selection"] = asdict(self.selector.select(result.record))
            out.append(record)
        return out
