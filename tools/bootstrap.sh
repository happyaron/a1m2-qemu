#!/bin/sh
# Fetch source dependencies only. Run vm/build.sh separately to build QEMU.
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
A7IV_URL=https://github.com/Max-Sum/a7iv-qemu.git
A7IV_REV=f6f5284cf277fa73834af9d7e7a2889768a7b671
PRISM_URL=https://github.com/AlphaPrism-dev/prism-research.git
PRISM_REV=c9acb6dba70f9a00f52b0cf6ec4bd41a276883f4
QEMU_URL=https://download.qemu.org/qemu-11.1.4.tar.xz
QEMU_SHA256=2ec793f6eb71425797906837e05f7539df2ba580810d5bcfcbb06f2dc9b07458
A7IV=$ROOT/references/a7iv-qemu
PRISM=$A7IV/third_party/prism-research
ARCHIVE=$A7IV/third_party/qemu-11.1.4.tar.xz

case ${1:-} in
    -h|--help)
        printf '%s\n' 'Usage: tools/bootstrap.sh' \
            'Downloads pinned a7iv-qemu, sparse prism-research tools, and QEMU source.' \
            'Requires git, curl, sha256sum, and standard POSIX shell utilities.' \
            'Existing dependencies must match the pins and have no tracked edits.' \
            'Then run sh vm/build.sh with the QEMU build prerequisites installed.'
        exit 0
        ;;
    '') ;;
    *) printf '%s\n' 'Usage: tools/bootstrap.sh' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { printf '%s\n' 'Usage: tools/bootstrap.sh' >&2; exit 2; }

for tool in git curl sha256sum mktemp; do
    command -v "$tool" >/dev/null 2>&1 || {
        printf 'Required tool missing - %s\n' "$tool" >&2
        exit 1
    }
done

mkdir -p "$ROOT/.tmp" "$ROOT/references"
WORK=$(mktemp -d "$ROOT/.tmp/bootstrap.XXXXXXXX")
trap 'rm -rf -- "$WORK"' EXIT
trap 'exit 1' HUP INT TERM

check_repo() {
    repo=$1
    url=$2
    rev=$3
    [ -e "$repo/.git" ] || {
        printf 'Expected a Git checkout at %s\n' "$repo" >&2
        exit 1
    }
    [ "$(git -C "$repo" remote get-url origin)" = "$url" ] || {
        printf 'Origin differs from the pinned source in %s\n' "$repo" >&2
        exit 1
    }
    [ "$(git -C "$repo" rev-parse HEAD)" = "$rev" ] || {
        printf 'Revision differs from pin %s in %s\n' "$rev" "$repo" >&2
        exit 1
    }
    git -C "$repo" diff --quiet HEAD -- || {
        printf 'Tracked edits found in %s\n' "$repo" >&2
        exit 1
    }
}

fetch_repo() {
    destination=$1
    url=$2
    rev=$3
    sparse=$4
    if [ -e "$destination" ]; then
        check_repo "$destination" "$url" "$rev"
        return
    fi
    stage=$WORK/checkout
    git init -q "$stage"
    git -C "$stage" remote add origin "$url"
    if [ -n "$sparse" ]; then
        git -C "$stage" config remote.origin.promisor true
        git -C "$stage" config remote.origin.partialclonefilter blob:none
        git -C "$stage" fetch --depth=1 --filter=blob:none origin "$rev"
        git -C "$stage" sparse-checkout init --cone
        git -C "$stage" sparse-checkout set "$sparse"
    else
        git -C "$stage" fetch --depth=1 origin "$rev"
    fi
    git -C "$stage" checkout -q --detach "$rev"
    check_repo "$stage" "$url" "$rev"
    mv -- "$stage" "$destination"
}

fetch_repo "$A7IV" "$A7IV_URL" "$A7IV_REV" ''
mkdir -p "$A7IV/third_party"
fetch_repo "$PRISM" "$PRISM_URL" "$PRISM_REV" tools/research

if [ ! -f "$ARCHIVE" ]; then
    curl --fail --location --proto '=https' --tlsv1.2 \
        "$QEMU_URL" --output "$WORK/qemu.tar.xz"
    printf '%s  %s\n' "$QEMU_SHA256" "$WORK/qemu.tar.xz" | sha256sum -c -
    mv -- "$WORK/qemu.tar.xz" "$ARCHIVE"
fi
printf '%s  %s\n' "$QEMU_SHA256" "$ARCHIVE" | sha256sum -c -
printf '%s\n' 'Pinned source dependencies are ready. Run sh vm/build.sh next.'
