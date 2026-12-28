from hashlib import sha256
from pathlib import Path
import unittest
from unittest.mock import patch

from vm.adam_params import BACKUP, parameters


class AdamParameterTests(unittest.TestCase):
    def test_application_parameters_from_backup_and_manifest(self):
        app = parameters()
        self.assertEqual(len(app), 0x200)
        self.assertEqual(sha256(app).hexdigest(),
                         "a71f86259faa7e31ba56b076149ce90b31a894d48543227d9a8e3b833b481257")
        self.assertEqual(parameters(str(BACKUP.parents[2] / "inputs.json")), app)

    def test_rejects_changed_parameter_bytes(self):
        data = bytearray(BACKUP.read_bytes())
        offset = data.index(parameters()[:0x40])
        data[offset] ^= 1
        with patch.object(Path, "read_bytes", return_value=bytes(data)):
            with self.assertRaisesRegex(ValueError, "captured 4.00 transfer"):
                parameters(BACKUP)


if __name__ == "__main__":
    unittest.main()
