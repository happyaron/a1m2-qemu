import unittest
from unittest.mock import patch

from vm import adam_power
from vm.adam_reply import wake_ack
from vm.adam_params import parameters
from vm.native_adam_dispatch import EVENT


class AdamPowerTests(unittest.TestCase):
    def test_native_transition(self):
        result = adam_power.replay()
        self.assertEqual(result["initialized"], [1] * 4)
        self.assertEqual(result["after"], [6] * 4)
        self.assertEqual(result["interrupts"], {52: 10, 94: 1})
        self.assertEqual(result["handler_return"], 0)
        self.assertEqual(result["controller_state"], 2)
        self.assertEqual(result["completion"]["command_words"], [1, 0, 0, 1])

    def test_native_rejection_without_resource_acquisition(self):
        machine = adam_power.PowerMachine(parameters())
        machine.prepare()
        self.assertEqual(machine.call(machine.handler, machine.obj, *machine.words(EVENT + 20, 2),
                                      machine.word(EVENT + 8)), 4)
        self.assertEqual(machine.states(), [1] * 4)
        self.assertEqual(machine.word(0x0FEBD078), 1)

    def test_gpio_wake_uses_the_native_interrupt_and_second_worker(self):
        result = adam_power.replay(wake=True)
        self.assertEqual(result["after"], [6] * 4)
        self.assertEqual(result["interrupts"][32], 1)
        wake = result["wake"]
        self.assertEqual((wake["flag"], wake["selector"], wake["event"], wake["mode"]), (16, 4, 3, 1))
        self.assertEqual(wake["after"], [1] * 4)
        self.assertEqual((wake["controller_state"], wake["handler_return"]), (1, 0))
        self.assertEqual(wake["words"], [0, 0, 1, 0])
        self.assertEqual(wake["cache"], [0x0FE00050, 16, 1, 2])
        self.assertEqual(wake["gpio_levels"], [0, 1])
        self.assertEqual(wake_ack(wake), wake["words"])
        for change in ({"irq": 33}, {"selector": 3}, {"event": 4}, {"mode": 0},
                       {"handler_return": 1}, {"controller_state": 2}, {"after": [6] * 4},
                       {"gpio_levels": [0]}, {"cache": [0x0FE00000, 16, 1, 2]},
                       {"words": [0, 0, 0, 0]}):
            with self.subTest(change), self.assertRaisesRegex(ValueError, "wake completion"):
                wake_ack(wake | change)

    def test_unrecognized_queue_cannot_signal_completion(self):
        machine = adam_power.PowerMachine(parameters())
        with patch.object(adam_power, "INIT_SHA", "0" * 64):
            with self.assertRaisesRegex(RuntimeError, "Unknown VIP command"):
                machine.prepare()
        self.assertEqual(machine.interrupts[94], 0)
