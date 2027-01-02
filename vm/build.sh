#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
cd references/a7iv-qemu
if [ ! -f third_party/qemu-11.1.4/VERSION ]; then
    echo "2ec793f6eb71425797906837e05f7539df2ba580810d5bcfcbb06f2dc9b07458  third_party/qemu-11.1.4.tar.xz" | sha256sum -c -
    tar -xf third_party/qemu-11.1.4.tar.xz -C third_party
fi
unset QEMU_SRC
export JOBS="${JOBS:-10}"
export VM_DIR="$PWD/../../vm"
# Keep the upstream machine and patch installation, with a bounded Linux build.
# The session monitor needs Pixman for screendump, even on a headless host.
# Expand these variables in the child shell after applying the upstream script edits.
# shellcheck disable=SC2016
sed -e 's/^ninja -j.* qemu-system-aarch64$/ninja -j"$JOBS" qemu-system-aarch64/' \
    -e '/^mkdir -p "$SRC\/build"/i\
(cd "$SRC" && patch -p1 -f < "$VM_DIR/pcie-copy.patch" && patch -p1 -f < "$VM_DIR/video-plane.patch" && patch -p1 -f < "$VM_DIR/adam-window.patch" && patch -p1 -f < "$VM_DIR/adam-completion.patch" && patch -p1 -f < "$VM_DIR/af-keys.patch" && patch -p1 -f < "$VM_DIR/frame-clock.patch" && patch -p1 -f < "$VM_DIR/front-lens.patch" && patch -p1 -f < "$VM_DIR/frame-feed.patch")\
if ! (cd "$SRC" && patch -R -p1 --dry-run -sf < "$VM_DIR/sensor-bus.patch" >/dev/null); then\
    (cd "$SRC" && patch -p1 -f < "$VM_DIR/sensor-bus.patch")\
fi' \
    -e 's/^\[ -f build.ninja \]/[ -f build.ninja ] \&\& grep -q "^#define CONFIG_PIXMAN" config-host.h/' \
    -e 's/--enable-plugins$/--enable-plugins --enable-pixman --disable-debug-info --disable-download --disable-slirp --extra-cflags="${CPPFLAGS:-}" --extra-ldflags="${LDFLAGS:-}"/' \
    build.sh | sh -s

sh "$VM_DIR/../tools/session-scripts.sh" "$PWD" "$PWD/inputs"
