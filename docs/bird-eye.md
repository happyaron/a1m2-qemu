# Run stock α1 II bird-eye recognition

This recipe boots the paired ILCE-1M2 4.00 VM, repeats one 640 × 480 RGB24 image and checks the **camera processor's published eye** in its 640 × 360 plane. The worker executes stock slot 7 on demand. In the reference run the first eye scan preceded the combined request for slots 7 and 8. No physical camera is needed.

Use one Bash shell at the root of `a1m2-qemu`, in a short path without spaces or commas. Commands depend on variables from earlier blocks. Keep the input photo, SDKs, firmware, generated files and logs private.

## 1. Set up the shell

```bash
umask 077
mkdir -p private
set -o pipefail
bird_vm() { vm/session.sh --bird "$bird_mode" --trace "$@"; }
bird_start() {
    local log
    log=$(mktemp "$PWD/private/boot.XXXXXXXX") || return
    bird_vm start "$@" 2>&1 | tee "$log" || return
    trace_dir=$(sed -n 's/^Trace directory //p' "$log")
    run_dir=$(sed -n 's/.*started persistent .*dir=\(.*\))$/\1/p' "$log")
    test -d "$trace_dir" && test -d "$run_dir"
}
bird_key() { bird_vm key "$1" --settle 0.58 --wait-change 3; }
```

If the same session is running, finish or stop it before starting another. A reused session keeps its original feed. Each new start prints a screenshot path and sets `trace_dir` and `run_dir` for that boot.

**On the prepared lab host**, load the local preset for the saved pigeon crop, SDKs, stock capture and two pairs of graph 5 and 4 replies. This ignored file is specific to that workspace. On a new checkout, follow [first-time preparation](#first-time-preparation) instead, then return to step 2.

```bash
. private/bird-lab.sh
```

For your own photo on the prepared host, go to [prepare one frame](#prepare-one-frame), then [reuse the captured lists](#reuse-the-captured-lists). For the saved pigeon, continue directly.

## 2. Boot the Bird profile

```bash
vm/session.sh status
```

Check that `onestockbirdadamtrace` is absent from the active session list before launching.

```bash
bird_mode=--adam
bird_start --frame-events 3 --front-lens-off --idt --idt-sa --dfs-clock \
    --camcore --prc --sema-reply "$bird_replies" --bird-worker --feed "$bird_image"
```

Wait for `ready`. Inspect the new `shot:` PNG after each action. For a fresh English setup, issue each command separately when its screen matches.

| Current screen | Command |
| --- | --- |
| Language with English highlighted | `bird_key OK` |
| Accessibility with Not Now highlighted | `bird_key OK` |
| Privacy Notice | `bird_key OK` |
| Initial Setting with Creators' App | `bird_key SHUTTER_HALF` |
| Touch function tutorial | `bird_key OK` |
| Movie Intelligent Auto with AF-C, HD and 60p | Stop pressing buttons |

Use `bird_vm shot` to check the display again. The Bird preference is already set. Recognition starts automatically. Leave the dial alone and skip AF-ON, which can display a mode exclusion. The preview can be black because the input goes to the modeled processing pipeline. Check the trace for the result.

## 3. Wait for publication and shut down

```bash
timeout 300 bash -c '
    until grep -qE "^[0-9]+ [0-9]+ xed_publish 1 " "$1/cp.log"; do
        sleep 1
    done
' _ "$trace_dir"
bird_vm stop --drain
vm/session.sh status
```

The wait is silent. A cold simulation can take minutes. If the wait times out, still run the stop command. Draining lets the current host job finish and the CP trace flush. If you leave early, use the same `bird_vm stop --drain` in this shell.

## 4. Verify the stopped run

The segmentation list digest selects the actual frame bank. The QEMU log identifies the first worker in launch order. The random `xed-*` directory names are unordered.

```bash
seg_hash=$(sha256sum "$trace_dir/adam-list.bin" | cut -d' ' -f1)
seg_json=$(grep -lF "$seg_hash" "$bird_reports"/*/graph5.json)
scene_json="${seg_json%/*}/graph4.json"
worker=$(awk '/^adam-worker: processing / {print $3; exit}' "$run_dir/cp/qemu.out")

python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
    --require-idt --require-dfs --require-mount --require-frame-clock --require-opd-job \
    --require-sema "$seg_json" --require-scene "$scene_json" \
    --require-xed "$worker/result.json" --require-bird-eye \
    > "$trace_dir/bird-eye.json" &&
python3 -B - "$trace_dir/bird-eye.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    report = json.load(f)
print(report["bird"]["published"])
print(sys.argv[1])
PY
```

[COMPUTED] The prepared crop produced `{'eye': 'left', 'score': 1.0, 'x': 372.0, 'y': 157.0, 'visibility': 255}`. A pass requires the stock graph, input and result hashes, a successful CP readback, the Bird validity decision and an in-frame eye. This is recognition with modeled resizing and peak selection. It does not verify lens focus, sustained tracking or hardware speed.

### If a check fails

```bash
grep -E '^adam-(sema|scene|worker|xed|mixed):|Error:' "$run_dir/cp/qemu.out" | tail -25
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" > "$trace_dir/observed.json"
```

* For `no matching replay` on graph 5 or 4, check that the replies cover the image and bank that the CP used. Regenerate missing replies from the matching lists below.
* If the worker ran but the eye check failed, inspect `cp.samples.xed_decision` and `cp.samples.xed_publish` in `observed.json`. The strict check applies to the first crop of the first scan. An image can yield no valid eye or a later acquisition.
* A report without CP final counters cannot pass the full checks. Use `stop --drain` on a fresh run.

See the [two-position test](frame-feed.md#check-a-horizontal-displacement) and [observed results](recognition.md#bird-mode-in-the-paired-camera) for motion and the combined eye/body check.

## First-time preparation

### Build and prepare the two profiles

Start from step 1 above. Use the [build prerequisites](../README.md#1-test-the-source-and-build-the-emulator) on x86-64 Linux and the [unpacked 4.00 tree](../README.md#2-supply-a-local-firmware-tree). In `0700_part_image/dev` also supply the following original files.

```text
nflasha3_unpacked/adam_app.bin
nflasha3_unpacked/sabin/idt_cam.bin
nflasha15_unpacked/data/ai_dict/default/default.nab
nflasha15_unpacked/lib/{libAiDictionary.so,appFw.so,libJiritsu.so,libsencore.so}
```

Use the [pinned TIM-VX revisions](../NOTICE.md#external-projects) for 6.4.15 (initial import) and 6.4.14 (graph execution). To populate two new SDK directories, run the following once. Skip this block if you already have these builds.

```bash
mkdir -p references
get_bird_sdk() {
    mkdir "$1" && git init -q "$1" &&
    git -C "$1" fetch --depth=1 https://github.com/VeriSilicon/TIM-VX.git "$2" &&
    git -C "$1" checkout -q --detach FETCH_HEAD
}
get_bird_sdk references/TIM-VX 702715d714277376d7ff466b7b72833ff57564c1
get_bird_sdk references/TIM-VX-6.4.14 6e38e64a1a1d359803fe4a49225c7e20dea06093
```

Bootstrap fetches the QEMU sources separately. Keep the environment active through shutdown.

```bash
export A1M2_FIRMWARE=/absolute/path/to/firmware.tar_unpacked
export TIM_VX_SDK="$PWD/references/TIM-VX/prebuilt-sdk/x86_64_linux"
export TIM_VX_SEMA_SDK="$PWD/references/TIM-VX-6.4.14/prebuilt-sdk/x86_64_linux"
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install unicorn==2.1.4 Pillow==11.1.0
tools/bootstrap.sh
JOBS=4 vm/build.sh
python3 -B vm/prepare.py
python3 -B vm/prepare.py --bird
python3 -B vm/observe.py build
```

The offline scheduler reads CP parameters from `inputs/1m2-stock`. The interactive session uses `inputs/1m2-stock-bird`, with the AP's Bird preference selected.

### Capture the dictionary request once

```bash
bird_mode=--adam-capture
bird_start
```

Wait at the first setup screen. Confirm the following command prints a line before stopping. A timeout in the guest is expected in capture mode.

```bash
grep -m1 '^adam-stub: command 00000005 16dfe000 00000280 00000000' "$run_dir/cp/qemu.out"
bird_vm stop --drain
export A1M2_CAPTURE="$trace_dir/capture.json"
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" > "$A1M2_CAPTURE"
```

### Prepare one frame

Use a fresh case directory for each image. Reply files are created exclusively and include the input digest.

```bash
bird_case=$(mktemp -d "$PWD/private/bird.XXXXXXXX")
bird_image="$bird_case/one.rgb"
bird_replies="$bird_case/frame.reply"
bird_reports="$bird_case/banks"
mkdir "$bird_reports"
```

For **your own image**, choose a close view of a bird's head and run the following command. This is a detection test, so a valid eye is not guaranteed.

```bash
python3 -B vm/frame_source.py "$bird_image" --image /absolute/path/to/photo.jpg
```

For **the reference crop**, use this block instead of the previous command with your local copy of `assets_aux/Bird_DSC02510.jpg` from [Sony Camera Detection Models](https://github.com/HeMu32/Sony_Camera_Detection_Models). The expected RGB24 SHA-256 is `65b52866fea0c9da9c8657820809466ccecf3e323c3416420a5dc77919e986e3`.

```bash
photo=/absolute/path/to/Bird_DSC02510.jpg
python3 -B - "$photo" "$bird_image" <<'PY'
import hashlib, sys
from PIL import Image, ImageOps
with Image.open(sys.argv[1]) as src:
    rgb = ImageOps.exif_transpose(src).convert("RGB")
    crop = rgb.crop((1546, 1402, 2074, 1798))
    data = crop.resize((640, 480), Image.Resampling.BILINEAR).tobytes()
print(hashlib.sha256(data).hexdigest())
with open(sys.argv[2], "xb") as out:
    out.write(data)
PY
```

### Reuse the captured lists

If the local preset supplied `bird_templates`, the two captured command lists can be reused with a new frame. The following recomputes graphs 5 and 4 for **each** bank. On the first setup, skip to [collect both frame banks](#collect-both-frame-banks).

```bash
render_bird_replies() {
    local src bank
    for src in "${bird_templates[@]}"; do
        bank="$bird_reports/$(sha256sum "$src/adam-list.bin" | cut -d' ' -f1)"
        mkdir "$bank" || return
        python3 -B vm/native_sema.py "$src/adam-report.json" "$src/adam-list.bin" \
            --frame "$bird_image" --reply "$bank/seg.reply" > "$bank/graph5.json" || return
        python3 -B vm/native_scene.py "$src/adam-report.json" "$src/next-list.bin" \
            --frame "$bird_image" --reply "$bank/scene.reply" > "$bank/graph4.json" || return
    done
    cat "$bird_reports"/*/seg.reply "$bird_reports"/*/scene.reply > "$bird_replies"
    wc -c "$bird_replies"
}
render_bird_replies
```

Expect 5,408 bytes. Go to [step 2](#2-boot-the-bird-profile) with the new image and replies.

### Collect both frame banks

The CP can place the first frame at either of two Adam addresses. The address changes the list digest. For each bank, the first matching boot captures segmentation. A later boot using that segmentation reply reaches scene analysis. Keep the same image and case directory throughout.

**A. Start a capture** with all segmentation replies prepared so far. The first pass starts with none.

```bash
bird_mode=--adam
reply_args=()
if test -s "$bird_case/segmentation.reply"; then
    reply_args=(--sema-reply "$bird_case/segmentation.reply")
fi
bird_start --frame-events 3 --front-lens-off --idt --idt-sa --dfs-clock \
    --camcore --prc "${reply_args[@]}" --feed "$bird_image"
```

**B. Follow the [step 2 key sequence](#2-boot-the-bird-profile)** to reach shooting on each boot. Wait for the first missing reply, then drain the session. The withheld completion is deliberate during preparation.

```bash
timeout 90 bash -c '
    until grep -q "^adam-stub: post-wake strobe, completion withheld" "$1/cp/qemu.out"; do
        sleep 1
    done
' _ "$run_dir"
bird_vm stop --drain
```

**C. Process the stopped trace.** The function generates one missing reply per boot and lists the source address of each completed graph report. For subsequent passes the function stays defined, so just call `save_bird_bank` after step B.

```bash
save_bird_bank() {
    local report="$trace_dir/adam-report.json" bank
    python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
        --require-adam-command > "$report" || return
    bank="$bird_reports/$(sha256sum "$trace_dir/adam-list.bin" | cut -d' ' -f1)"
    mkdir -p "$bank"
    if ! test -s "$bank/seg.reply"; then
        python3 -B vm/native_sema.py "$report" "$trace_dir/adam-list.bin" \
            --feed "$bird_image" --reply "$bank/seg.reply" > "$bank/graph5.json" || return
    elif ! test -s "$bank/scene.reply"; then
        python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
            --require-sema "$bank/graph5.json" > "$report" || return
        python3 -B vm/native_scene.py "$report" "$trace_dir/next-list.bin" \
            --feed "$bird_image" --reply "$bank/scene.reply" > "$bank/graph4.json" || return
        printf '%s\n' "$trace_dir" > "$bank/trace.txt"
    fi
    cat "$bird_reports"/*/seg.reply > "$bird_case/segmentation.reply"
    grep -H -m1 '"source":' "$bird_reports"/*/graph[45].json
}
save_bird_bank
```

Repeat A–C until the listing shows **both** `graph5.json` and `graph4.json` for **each** of `0x13000000` and `0x13258000`. If a completed bank repeats, the function leaves it alone. A timeout without the expected log line calls for inspecting the QEMU log before continuing.

```bash
cat "$bird_reports"/*/seg.reply "$bird_reports"/*/scene.reply > "$bird_replies"
wc -c "$bird_replies"
mapfile -t bird_templates < <(cat "$bird_reports"/*/trace.txt)
```

Expect 5,408 bytes, comprising two 2,472-byte segmentation records and two 232-byte scene records. Keep the reports with their replies. Return to [step 2](#2-boot-the-bird-profile) with these variables still set. Only the final boot uses `--bird-worker`.

To save this case for a new Bash shell, write a private preset once. In step 1 on later runs, source the printed path in place of `private/bird-lab.sh`.

```bash
{
    echo '. .venv/bin/activate'
    declare -p A1M2_FIRMWARE TIM_VX_SDK TIM_VX_SEMA_SDK A1M2_CAPTURE
    declare -p bird_case bird_image bird_replies bird_reports bird_templates
} > "$bird_case/env.sh"
echo "$bird_case/env.sh"
```
