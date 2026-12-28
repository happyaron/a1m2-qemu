from struct import pack, unpack_from
import unittest

from vm import native_adam as adam
from vm.prepare import SLOTS, graph
from vm.adam_params import parameters
from vm.adam_power import HIF, PowerMachine
from vm.native_adam_dispatch import HIF_CONSTRUCTOR
from vm.native_adam_network import (
    AdamEyeNetwork, INPUT_BYTES, NETWORK_HANDLE, OUTPUT_BYTES, VIP_RUN, VIP_RUN_RETURN,
)
from vm.native_eye_job import BLOCK, EyeJob
from vm.native_jnp import EyeMachine, JNP_IRQ, LIST

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0


def stock_graph():
    nab = adam.DEV / "nflasha15_unpacked" / adam.NAB.lstrip("/")
    if graph(nab, 7)["kind"] != "stock":
        raise ValueError("Expected the stock 4.00 slot 7")
    with nab.open("rb") as f:
        f.seek(SLOTS[7]["start"])
        return f.read(SLOTS[7]["size"])


class AdamEyeNetworkTests(unittest.TestCase):
    def test_second_region_gets_its_own_native_bindings(self):
        regions = [(281, 324, 87, 87, 0), (322, 298, 81, 87, 0)]
        job = EyeJob(regions, (640, 480))
        machine = PowerMachine(parameters())
        cpu = machine.cpu
        for entry in machine.words(0x0FE93140, 15):
            machine.call(entry)
        machine.call(HIF_CONSTRUCTOR, HIF)
        scheduler = HIF + 4
        table = machine.word(scheduler)
        machine.call(machine.word(table + 8), scheduler)
        self.assertEqual(machine.call(machine.word(table + 12), scheduler), 0)
        cpu.mem_map(BLOCK, 0x4000)
        cpu.mem_map(0x0FF00000, 0x100000)
        cpu.mem_write(BLOCK, job.parameters)

        crops = [bytes([index]) * INPUT_BYTES for index in (1, 2)]
        expected_outputs = [
            tuple(bytes([index + output]) * size for output, size in enumerate(OUTPUT_BYTES))
            for index in (1, 2)
        ]

        def execute(slot, crop):
            index = len(network.graph_calls)
            self.assertEqual((slot, crop), (7, crops[index]))
            return expected_outputs[index]

        network = AdamEyeNetwork(machine, execute)
        network.load(stock_graph())
        graph_steps = [step for step in job.schedule if step[:2] == (1, 2)]
        for index, (procedure, operation, offset) in enumerate(graph_steps):
            descriptor = job.graphs[index]
            source, size = unpack_from("<2I", descriptor, 0x14)
            expected = expected_outputs[index]
            destinations = tuple(
                unpack_from("<2I", descriptor, 0x214 + output * 8) for output in range(4)
            )
            cpu.mem_write(source, crops[index])
            for destination, capacity in destinations:
                cpu.mem_write(destination, b"\xa5" * capacity)
            command = pack("<IHHI", 1, procedure, operation, BLOCK + offset)
            cpu.mem_write(adam.REQUEST, command)
            self.assertEqual(machine.call(machine.word(table + 20), scheduler, adam.REQUEST, len(command)), 0)
            self.assertEqual(network.graph_calls[index], (7, (source, size), destinations))
            for (destination, capacity), tensor in zip(destinations, expected):
                self.assertEqual(cpu.mem_read(destination, capacity), tensor.ljust(capacity, b"\xa5"))

        self.assertEqual(len(network.graph_calls), 2)

    def test_vip_run_failure_stops_the_native_list_and_reports_hif_error(self):
        job = EyeJob([(281, 324, 87, 87, 0), (322, 298, 81, 87, 0)], (640, 480))
        test = self
        launches = []
        statuses = []

        class FailingNetwork(AdamEyeNetwork):
            def vip_service(self, arm, address, size, data):
                if address != VIP_RUN:
                    return super().vip_service(arm, address, size, data)
                test.assertEqual(arm.reg_read(UC_ARM_REG_R0), NETWORK_HANDLE)
                test.assertEqual(arm.reg_read(UC_ARM_REG_LR), VIP_RUN_RETURN)
                launches.append(self.inputs[0])
                arm.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                arm.reg_write(UC_ARM_REG_PC, VIP_RUN_RETURN)

        def unexpected_host_execution(_slot, _crop):
            self.fail("The failed VIP operation invoked the host backend")

        machine = EyeMachine(job)
        cpu = machine.cpu
        network = FailingNetwork(machine, unexpected_host_execution)
        network.load(stock_graph())
        inputs = []
        outputs = []
        for index, descriptor in enumerate(job.graphs):
            source, size = unpack_from("<2I", descriptor, 0x14)
            inputs.append((source, size))
            cpu.mem_write(source, bytes([index + 1]) * size)
            for output in range(4):
                destination, capacity = unpack_from("<2I", descriptor, 0x214 + 8 * output)
                prefilled = b"\xa5" * capacity
                outputs.append((destination, prefilled))
                cpu.mem_write(destination, prefilled)

        def record(arm, address, _size, _data):
            statuses.append((address, arm.reg_read(UC_ARM_REG_R0)))

        # VIP return, NPU result, controller return, then procedure status.
        addresses = (VIP_RUN_RETURN, 0x0FE85EB4, 0x0FE21278, 0x0FE213CC)
        for address in addresses:
            cpu.hook_add(UC_HOOK_CODE, record, begin=address, end=address)

        schedule = tuple(step for step in job.schedule if step[0] in (1, 2))
        with self.assertRaisesRegex(RuntimeError, "status 4, ack 5, JNP IRQs 0"):
            machine.dispatch(schedule)

        self.assertEqual(machine.mailbox, (0, LIST, 28, 5))
        self.assertEqual(machine.cache[-1], [adam.COMMAND, 16, 1, 2])
        self.assertEqual(machine.edges, [1])
        self.assertEqual(machine.interrupts[JNP_IRQ], 0)
        self.assertIsNone(machine.jnp)
        self.assertEqual(launches, inputs[:1])
        self.assertEqual(statuses, list(zip(addresses, (0xFFFFFFFF, 14, 14, 4))))
        for destination, prefilled in outputs:
            self.assertEqual(cpu.mem_read(destination, len(prefilled)), prefilled)
