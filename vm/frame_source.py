"""Create synthetic input or convert local images/video for the emulated sensor.

The output is concatenated 640x480 RGB24 frames with packed red, green and blue
bytes ordered in top-to-bottom rows, with no header, stride padding, timestamps, or audio.
Each frame is exactly 921600 bytes. By default two deterministic synthetic
frames show a colored square moving over a gradient. No firmware is included.
Image conversion uses Pillow. Video conversion uses ffmpeg.
"""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess

SIZE = (640, 480)
FRAME_BYTES = SIZE[0] * SIZE[1] * 3


def pattern_frames():
    for index in range(2):
        frame = bytearray()
        left, top = 80 + index * 64, 160
        for y in range(SIZE[1]):
            for x in range(SIZE[0]):
                if left <= x < left + 96 and top <= y < top + 96:
                    frame.extend((255, 64, 32))
                else:
                    frame.extend((x * 255 // 639, y * 255 // 479, 64))
        yield bytes(frame)


def image_frames(paths):
    from PIL import Image, ImageOps

    for path in paths:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            yield ImageOps.pad(image, SIZE, color=(128, 128, 128)).tobytes()


def video_frames(path, count):
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path.resolve()),
           "-vf", "scale=640:480:force_original_aspect_ratio=decrease,"
           "pad=640:480:(ow-iw)/2:(oh-ih)/2:gray",
           "-frames:v", str(count), "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            for _ in range(count):
                data = proc.stdout.read(FRAME_BYTES)
                if not data:
                    break
                if len(data) != FRAME_BYTES:
                    raise ValueError("Video decoder returned an incomplete RGB24 frame")
                yield data
            if proc.wait():
                raise RuntimeError("Video decoding failed")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def write_frames(path, frames):
    """Exclusively create a private raw file and return its per-frame hashes."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    hashes = []
    try:
        with os.fdopen(fd, "wb") as output:
            for frame in frames:
                output.write(frame)
                hashes.append(hashlib.sha256(frame).hexdigest())
            if not hashes:
                raise ValueError("No frames decoded")
    except BaseException:
        path.unlink()
        raise
    return hashes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New raw RGB24 file (never overwritten)")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--image", type=Path, nargs="+", help="Local image files (Pillow)")
    sources.add_argument("--video", type=Path, help="Local video file (ffmpeg)")
    parser.add_argument("--frames", type=int, help="Maximum video frames; required with --video")
    args = parser.parse_args(argv)
    if args.video is not None:
        if args.frames is None or args.frames < 1:
            parser.error("--video requires a positive --frames count")
        frames = video_frames(args.video, args.frames)
    else:
        if args.frames is not None:
            parser.error("--frames is only valid with --video")
        frames = image_frames(args.image) if args.image else pattern_frames()
    for index, digest in enumerate(write_frames(args.output, frames), 1):
        print(f"frame {index}: sha256 {digest}")


if __name__ == "__main__":
    main()
