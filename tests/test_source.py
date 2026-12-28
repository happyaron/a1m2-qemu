import unittest
from tools.check_source import check


class SourceGuardTests(unittest.TestCase):
    def test_expected_source(self):
        self.assertIsNone(check("LICENSE", "100644", b"GNU GENERAL PUBLIC LICENSE\n"))
        self.assertIsNone(check("vm/device.patch", "100644", b"+/* example */\n"))
        self.assertIsNone(check("tools/build.sh", "100755", b"#!/bin/sh\n"))

    def test_private_files_and_links(self):
        for path in ("private/foo.py", "vm/evidence/trace.json", "vm/model.nb", "BODYDATA.DAT",
                     "docs/photo.png", "references/script.py", "vm/inputs/observe-points.h"):
            with self.subTest(path=path):
                self.assertIsNotNone(check(path, "100644", b"text"))
        self.assertIsNotNone(check("vm/check.py", "120000", b"../private/file"))

    def test_renamed_data(self):
        for data in (b"\x7fELF\x00", b"\xff", b"A" * 120, b"0xff," * 35, b"\\x00" * 12,
                     b"/" + b"home/" + b"example/file"):
            with self.subTest(data=data[:6]):
                self.assertIsNotNone(check("vm/tool.py", "100644", data))
