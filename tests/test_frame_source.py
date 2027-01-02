import contextlib
import hashlib
import io
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from vm.frame_source import FRAME_BYTES, main, pattern_frames, video_frames, write_frames

HASHES = [
    "f2b616fca0c85b4a775abb2cb3f4ad62fef702abfa8957848f234dc4e608284c",
    "a7ad9aa24ebf5092f3778a4ef77060c3045dc73081adf669ca0c913fc0ba6326",
]


class FrameSourceTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp"
        scratch.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "frames.rgb"

    def test_default_cli_format_hashes_and_permissions(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            main([str(self.output)])
        data = self.output.read_bytes()
        self.assertEqual(len(data), 2 * FRAME_BYTES)
        self.assertEqual([hashlib.sha256(data[i:i + FRAME_BYTES]).hexdigest()
                          for i in range(0, len(data), FRAME_BYTES)], HASHES)
        self.assertEqual(stdout.getvalue(), "".join(
            f"frame {i}: sha256 {digest}\n" for i, digest in enumerate(HASHES, 1)))
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)

    def test_square_moves_between_frames(self):
        first, second = pattern_frames()
        offset = (180 * 640 + 90) * 3
        self.assertEqual(first[offset:offset + 3], bytes((255, 64, 32)))
        self.assertNotEqual(first[offset:offset + 3], second[offset:offset + 3])
        self.assertEqual(first[:3], second[:3])

    def test_existing_output_is_preserved(self):
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            write_frames(self.output, pattern_frames())
        self.assertEqual(self.output.read_bytes(), b"existing")

    def test_empty_or_failed_conversion_removes_partial_output(self):
        def failed_frames():
            yield bytes(FRAME_BYTES)
            raise RuntimeError("conversion failed")
        for frames, error in ((iter(()), ValueError), (failed_frames(), RuntimeError)):
            with self.subTest(error=error), self.assertRaises(error):
                write_frames(self.output, frames)
            self.assertFalse(self.output.exists())

    def test_video_count_is_required_and_positive(self):
        for options in (("--video", "local.mp4"),
                        ("--video", "local.mp4", "--frames", "0"),
                        ("--frames", "2")):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main([str(self.output), *options])
            self.assertFalse(self.output.exists())

    @patch("vm.frame_source.subprocess.Popen")
    def test_video_uses_one_bounded_ffmpeg_process(self, popen):
        proc = popen.return_value.__enter__.return_value
        proc.stdout = io.BytesIO(bytes(FRAME_BYTES * 2))
        proc.wait.return_value = 0
        self.assertEqual(list(video_frames(Path("local.mp4"), 2)),
                         [bytes(FRAME_BYTES), bytes(FRAME_BYTES)])
        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("-frames:v") + 1], "2")
        self.assertEqual(command[command.index("-pix_fmt") + 1], "rgb24")

    @patch("vm.frame_source.subprocess.Popen")
    def test_truncated_video_is_rejected(self, popen):
        proc = popen.return_value.__enter__.return_value
        proc.stdout = io.BytesIO(b"incomplete")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            list(video_frames(Path("local.mp4"), 1))


if __name__ == "__main__":
    unittest.main()
