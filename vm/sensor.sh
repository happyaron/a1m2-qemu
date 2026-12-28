#!/bin/sh
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 -B "$root/vm/sensor.py" "$@"
