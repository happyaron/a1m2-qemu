#!/bin/sh
# Build the persistent-session wrappers without changing upstream source.
set -eu
umask 077
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
mkdir -p "$2"
dest=$(CDPATH='' cd -- "$2" && pwd)
cd "$1"
# Keep the upstream scripts intact. The α1 II streams more than 64 frames
# per clock boundary. One 1 MiB transfer needs 257 request/response pairs.
# Fresh settings open Language before shooting. Report a real frame change
# for wait-ready, which shares its output formatter with the key commands.
sed -e 's|^TOOLS_DIR = .*|TOOLS_DIR = HERE / "tools"|' \
    -e 's|TOOLS_DIR / "cosim.py"|HERE / "inputs/1m2-cosim.py"|' \
    -e 's|"scr0132" in s|"scr0099_0001" in s or "scr0132" in s|' \
    -e '/^                    elapsed = round(_now() - start_t, 1)$/a\
                    changed = digest != sess.get("last_shot_hash")' \
    -e '/^                        "ready": True,$/a\
                        "changed": changed,' \
    tools/emu.py > "$dest"/1m2-emu.py
# Append optional image-detector data to the machine's existing CP preloads.
# shellcheck disable=SC2016
sed 's/${BONOBO_PRELOAD}/${BONOBO_PRELOAD}${ILCE_VM_IDT:+;$ILCE_VM_IDT}/' \
    tools/cp_run.sh > "$dest"/1m2-cp.sh
chmod +x "$dest"/1m2-cp.sh
sed -e 's|tools/cp_run.sh|inputs/1m2-cp.sh|g' \
    -e '/from tools.research import a6700_timebase as tbase/a\
        tbase.MAX_BOUNDARY_ROUNDS = 16384\
        tbase.MAX_BARRIER_POLLS = 32768' tools/cosim.py > "$dest"/1m2-cosim.py

cd "$dest"
patch --batch --fuzz=0 -p1 < "$root/vm/session-cleanup.patch"
