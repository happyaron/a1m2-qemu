import unittest

from vm.native_jobs import NativeJobs


class NativeJobsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jobs = NativeJobs()

    def test_bird_route_and_proposal_counts(self):
        body = self.jobs.body(bytes(307200))
        self.assertEqual((body.graph, body.output_bindings), (8, 21))
        for count in (0, 1, 8):
            with self.subTest(count=count):
                eye = self.jobs.eye([bytes(49152)] * count)
                report = self.jobs.frame("frame.png", body, eye)
                self.assertEqual(report["xhd"]["graph"], 8)
                if count:
                    self.assertEqual(len(eye.graphs), count)
                    self.assertEqual([graph.graph for graph in eye.graphs], [7] * count)
                    self.assertEqual([graph.output_bindings for graph in eye.graphs], [4] * count)
                else:
                    self.assertIsNone(report["xed"])

    def test_bad_input_binding_sizes(self):
        with self.assertRaisesRegex(ValueError, "body tensor"):
            self.jobs.body(bytes(307199))
        with self.assertRaisesRegex(ValueError, "eye crop"):
            self.jobs.eye([bytes(49151)])


if __name__ == "__main__":
    unittest.main()
