#!/usr/bin/env python3
"""Check the Git index, including force-added files, before sharing source."""
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ALLOW = re.compile(
    r"\.gitignore|\.gitattributes|LICENSE|README\.md|NOTICE\.md|docs/[\w-]+\.md|"
    r"licenses/GPL-2\.0\.txt|vm/adam\.status|vm/[\w-]+\.(?:c|h|py|sh|patch)|"
    r"tools/[\w-]+\.(?:py|sh)|(?:tests|integration)/test_[\w-]+\.py", re.ASCII
)
SUSPECT = re.compile(
    r"[A-Za-z0-9+/]{100,}|(?:\\x[\da-fA-F]{2}){12,}|(?:\b0x[0-9a-fA-F]{2},\s*){32,}|"
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|/(?:home|Users)/[\w.-]+/|"
    r"\b(?:ghp_|github_pat_|AKIA)[A-Za-z0-9_]{16,}"
)


def check(path, mode, data):
    if mode not in ("100644", "100755") or not ALLOW.fullmatch(path):
        return "unexpected path, symlink or submodule"
    if len(data) > 128 * 1024 or any(c < 32 and c not in (9, 10, 12) for c in data):
        return "oversized file or binary data"
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        return "invalid UTF-8"
    if SUSPECT.search(source):
        return "possible encoded payload, private path or credential"
    return None


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    entries = git("ls-files", "--stage", "-z").split(b"\0")[:-1]
    if not entries:
        sys.exit("The index is empty")
    failed = False
    total = 0
    for entry in entries:
        metadata, name = entry.split(b"\t", 1)
        path = name.decode(errors="replace")
        mode, oid, stage = metadata.decode().split()
        if stage != "0" or mode not in ("100644", "100755"):
            problem = "unmerged or non-regular file"
        else:
            data = git("cat-file", "blob", oid)
            total += len(data)
            problem = check(path, mode, data)
        if problem:
            print(f"{path!r} — {problem}", file=sys.stderr)
            failed = True
    if failed:
        sys.exit(1)
    print(f"Checked {len(entries)} indexed text files ({total:,} bytes)")


if __name__ == "__main__":
    main()
