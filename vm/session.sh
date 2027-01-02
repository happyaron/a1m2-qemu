#!/bin/sh
# Persistent paired AP/CP emulator. Socket paths and logs are local to this host.
set -eu
umask 077
caller=$PWD
cd "$(dirname "$0")/.."
if [ ! -f references/a7iv-qemu/inputs/1m2-emu.py ]; then
    echo "Run tools/bootstrap.sh and vm/build.sh first." >&2
    exit 1
fi
cd references/a7iv-qemu
mkdir -p runs
export TMPDIR="$PWD/runs"
unset PERSIST PERSIST_CARDS SD1_IMG SD2_IMG CFX_IMG KEMCO_SED QBIN NOICOUNT
export AP_QEMU_EXTRA="-nic none -m 8G" CP_QEMU_EXTRA="-nic none" CP_BACKUP=Backup-BB.bin
name=onestock
inputs="$PWD/inputs/1m2-stock"
if [ "${1:-}" = "--custom" ]; then
    shift
    name=one
    inputs="$PWD/inputs/1m2"
fi
if [ "${1:-}" = "--bird" ]; then
    shift
    name="${name}bird"
    inputs="$inputs-bird"
fi
unset ILCE_VM_SENSOR ILCE_VM_ADAM_REPLY ILCE_VM_ADAM_LIST ILCE_VM_ADAM_SCENE ILCE_VM_ADAM_DETECTOR ILCE_VM_SEMA_REPLY ILCE_VM_IDT
unset ILCE_VM_ADAM_TRANSFERS ILCE_VM_XED_WORKER
peer=cp-ospi-nor=on
reply=no
if [ "${1:-}" = "--adam" ] || [ "${1:-}" = "--adam-capture" ]; then
    if [ "$1" = "--adam" ]; then
        reply=yes
        name="${name}adam"
    else
        name="${name}capture"
    fi
    shift
    peer="cp-ospi-model=on,cp-dma330=on,adam-stub=on,adam-stub-status=$PWD/../../vm/adam.status"
fi
if [ "${1:-}" = "--sensor" ]; then
    shift
    name="${name}cam"
    inputs="$inputs-sensor"
    ILCE_VM_SENSOR="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sensor"]["offset"])' "$inputs/inputs.json")"
    export ILCE_VM_SENSOR
fi
if [ "${1:-}" = "--trace" ]; then
    shift
    name="${name}trace"
    if [ "${1:-}" = start ]; then
        plugin="$PWD/inputs/1m2-observe.so"
        if [ ! -f "$plugin" ]; then
            echo "Build the observation plugin with python3 -B vm/observe.py build" >&2
            exit 1
        fi
        trace_dir=$(mktemp -d "$PWD/runs/recognition-XXXXXXXX")
        cp "$inputs/inputs.json" "$trace_dir/inputs.json"
        if [ "$reply" = yes ]; then
            export ILCE_VM_ADAM_TRANSFERS="$trace_dir"
            export ILCE_VM_ADAM_SCENE="$trace_dir/next-list.bin"
            export ILCE_VM_ADAM_DETECTOR="$trace_dir/detector-list.bin"
            export ILCE_VM_ADAM_LIST="$trace_dir/adam-list.bin"
        fi
        echo "Trace directory $trace_dir"
        AP_QEMU_EXTRA="$AP_QEMU_EXTRA -plugin $plugin,side=ap,log=$trace_dir/ap.log"
        CP_QEMU_EXTRA="$CP_QEMU_EXTRA -plugin $plugin,side=cp,log=$trace_dir/cp.log"
    fi
fi
action="${1:-status}"
if [ "$#" -gt 0 ]; then shift; fi
case "$action" in
    start)
        if [ "$reply" = yes ]; then
            export ILCE_VM_ADAM_REPLY="$PWD/runs/$name-reply.bin"
            python3 -B ../../vm/adam_reply.py "$inputs/inputs.json" "$ILCE_VM_ADAM_REPLY"
        fi
        cp_opts="cp-ospi-flash=on,$peer,cp-ospi-flash-image=$inputs/cp/fixtures/blank.img"
        if [ "${1:-}" = "--frame-events" ]; then
            cp_opts="$cp_opts,cp-frame-events=$2"
            shift 2
        fi
        if [ "${1:-}" = "--front-lens-off" ]; then
            cp_opts="$cp_opts,cp-front-lens-off=on"
            shift
        fi
        if [ "${1:-}" = "--idt" ]; then
            ILCE_VM_IDT=$(python3 -B ../../vm/idt.py "$inputs")
            export ILCE_VM_IDT
            shift
        fi
        if [ "${1:-}" = "--idt-sa" ]; then
            cp_opts="$cp_opts,cp-idt-sa=on"
            shift
        fi
        if [ "${1:-}" = "--dfs-clock" ]; then
            cp_opts="$cp_opts,cp-dfs-clock=on"
            shift
        fi
        if [ "${1:-}" = "--camcore" ]; then
            cp_opts="$cp_opts,cp-camcore=on"
            shift
        fi
        prc=no
        if [ "${1:-}" = "--prc" ]; then
            prc=yes
            cp_opts="$cp_opts,cp-prc=on"
            shift
        fi
        if [ "${1:-}" = "--sema-reply" ]; then
            if [ "$reply" != yes ] || [ "$prc" != yes ] || [ "$#" -lt 2 ]; then
                echo "--sema-reply PATH requires --adam and --prc" >&2
                exit 1
            fi
            case "$2" in
                /*) ILCE_VM_SEMA_REPLY=$2 ;;
                *) ILCE_VM_SEMA_REPLY=$caller/$2 ;;
            esac
            export ILCE_VM_SEMA_REPLY
            shift 2
        fi
        if [ "${1:-}" = "--bird-worker" ]; then
            if [ -z "${ILCE_VM_ADAM_TRANSFERS:-}" ] || [ -z "${ILCE_VM_SEMA_REPLY:-}" ]; then
                echo "--bird-worker requires --adam --trace and --sema-reply" >&2
                exit 1
            fi
            export ILCE_VM_XED_WORKER="$PWD/../../vm/bird_replay.py"
            shift
        fi
        if [ "${1:-}" = "--feed" ]; then
            case "$2" in
                /*) feed=$2 ;;
                *) feed=$caller/$2 ;;
            esac
            case "$feed" in
                *,*) echo "QEMU feed paths cannot include commas" >&2; exit 1 ;;
            esac
            cp_opts="$cp_opts,cp-frame-source=$feed"
            shift 2
        fi
        if [ "${1:-}" = "--mmio" ]; then
            cp_opts="$cp_opts,mmio-trace=on"
            shift
        fi
        exec python3 inputs/1m2-emu.py start --name "$name" --inputs "$inputs" \
            --cp-opts "$cp_opts" --boot-timeout 600 "$@" ;;
    status) exec python3 inputs/1m2-emu.py status ;;
    key) exec python3 inputs/1m2-emu.py key --name "$name" --hold 0.85 --gap 1.2 \
             --settle 0.8 --wait-change 8 "$@" ;;
    *) exec python3 inputs/1m2-emu.py "$action" --name "$name" "$@" ;;
esac
