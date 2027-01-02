# Reproducing the recognition experiments

Start with the [stock paired setup](../README.md#quick-start). All paths below are local. Keep `A1M2_FIRMWARE` set to the absolute root for the same revision. Use the same input profile throughout an experiment. For a custom partition add `--custom` first on every session, preparation and run command and keep `A1M2_USR` set. Capture a new report for that profile.

## Collect a request without supplying a reply

The observer needs `nflasha15_unpacked/lib/libAiDictionary.so`, `nflasha15_unpacked/lib/appFw.so` and `nflasha8_unpacked/cpapp-b.bin` under the unpacked device directory. The build verifies each SHA-256, reads local instruction signatures and compiles the plugin against the QEMU plugin headers. Rebuild after changing the probe definitions. Never share the generated header or plugin.

```sh
umask 077
mkdir -p private
python3 -B vm/observe.py build
vm/session.sh status
vm/session.sh --adam-capture --trace start
```

Wait for the first screen. Use the two paths printed by this start. `trace_dir` contains `ap.log` and `cp.log`. The paired `run_dir` appears after `dir=` in the supervisor line and contains `ap/` and `cp/`. Keep the pair together. The tool checks that the input manifests agree.

```sh
trace_dir=/absolute/path/to/runs/recognition-XXXXXXXX
run_dir=/absolute/path/to/runs/vm-XXXXXXXX
vm/session.sh --adam-capture --trace stop
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" > private/capture.json
export A1M2_CAPTURE="$PWD/private/capture.json"
```

Expect a matched archive, command 5 and one request with 17 records. A driver timeout is expected here. The scripted device supplies boot status and records the load. The next experiment completes it. The plain paired session omits the Adam device model, so its trace cannot substitute for this one.

## Replay the handler and complete the handshake

This stage needs the matching `nflasha3_unpacked/adam_app.bin`, a prepared stock paired profile for the standalone power tests, Unicorn and an external TIM-VX 6.4.15 checkout. See the [pinned revisions](../NOTICE.md). Supply the SDK on a Linux x86-64 host and retain its directory layout. The default is `references/TIM-VX/prebuilt-sdk/x86_64_linux`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install unicorn==2.1.4
export TIM_VX_SDK=/absolute/path/to/TIM-VX/prebuilt-sdk/x86_64_linux
python3 -B vm/native_adam.py "$A1M2_CAPTURE" > private/handler.json
python3 -B vm/adam_power.py > private/power.json
vm/session.sh status
vm/session.sh --adam --trace start --frame-events 3 --front-lens-off --idt
vm/run.sh --paired --adam --trace
```

The last three start options are independent of the dictionary test. They enable timing events, an empty mount and the image detector table. For registration alone omit those options. The IDT experiment also needs `nflasha3_unpacked/sabin/idt_cam.bin`. Use the flag order shown. The session regenerates its private reply from the report and rejects a different CP, graph or dictionary.

Set **new** paths from this start. Capture the result while the session is active or after stopping it.

```sh
trace_dir=/absolute/path/to/runs/recognition-YYYYYYYY
run_dir=/absolute/path/to/runs/vm-YYYYYYYY
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-power-down > private/registered.json
```

`--require-load` checks the notification, DMA reads, ordered CP steps and matching successful application reply. `--require-power-down` also checks the parameter transfer, second handshake and return status. With `final_counts` false the event counts are lower bounds. Probes sample high-frequency events after the first 64 hits.

## Inspect the preview barrier

Keep the same session running. Use `vm/session.sh --adam --trace shot` and individual `key` commands to finish initial setup and reach the shooting screen. In our experiments `adc 1 4 0x150` selected movie P. Select Bird in the recognition menu and inspect the UI before testing AF input.

```sh
python3 -B vm/observe.py preview "$run_dir" > private/preview.json
vm/session.sh --adam --trace key AF-ON SHUTTER_HALF --hold 3 --gap 2.2 --settle 4
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-af-keys --require-frame-clock --require-mount --require-idt > private/controls.json
vm/session.sh --adam --trace stop
vm/session.sh status
```

The preview reader uses fixed RAM addresses and the CP monitor while the guest runs. It checks the CP digest and decodes the active wait mask. The transition block comes from one read. Later fields may reflect a different instant. A passing controls report checks interrupts, handshakes and initialization. To investigate actual frames inspect the CP hits for `frame_input`, wake and submission separately. See the [observed stall](bring-up.md#where-preview-stops).

## Offline firmware-backed tests

After preparing the stock paired profile, the following use the local CP, Adam and backup images. The network tests also read the stock `nflasha15_unpacked/data/ai_dict/default/default.nab`. No running VM is needed.

```sh
python3 -B -m unittest discover -s integration
python3 -B vm/native_xhd.py
python3 -B vm/native_eye.py --regions 8
python3 -B vm/adam_power.py --wake
```

These isolate selected firmware routines. Route selectors, geometry, RTOS services, interrupts and device responses can be synthetic. The tests exercise error paths as well as successful dispatch.

## Replay the first segmentation command

Start with a stopped [paired frame-feed run](frame-feed.md#first-adam-command). Keep its report and descriptor file together. Use the same local stock 4.00 Adam application, backup, and extracted `nflasha15_unpacked/data/ai_dict/default/default.nab` as the graph tests. This step uses Unicorn and requires no running QEMU pair.

```sh
export A1M2_ADAM_REPORT="$PWD/private/prc-report.json"
export A1M2_ADAM_LIST="$trace_dir/adam-list.bin"
python3 -B vm/native_sema.py "$A1M2_ADAM_REPORT" "$A1M2_ADAM_LIST"
python3 -B -m unittest discover -s integration -p test_native_sema.py
```

[COMPUTED] The [replay](../vm/native_sema.py) verifies the seven writes and graph 5 digest, registers that graph through the native controller and submits the captured command to the Adam HIF task. The original scheduler programs two image devices. The replay supplies IRQ 141 once and IRQ 140 twice, letting the firmware ISRs release the waiting task. With no frame argument the probe stops on entry to `vip_run_network` before supplying any VIP return code.

| Stage | Observed register or buffer layout |
| --- | --- |
| First image operation | Adam frame at `0x13000000` or `0x13258000`, input pitch 1,280 bytes, scratch at `0x1051a340`, output pitch 640 |
| Mode 2 | 320 × 180, three planes starting at `0x104e0440`, `0x104ee540`, `0x104fc640` |
| Mode 3 | 320 × 60, three contiguous destinations starting at `0x1050a740` |
| Graph 5 | Inputs of 172,800 and 57,600 bytes. Output shares the second input at `0x1050a740` |
| Mode 1 | All three sources alias the completed mask. The packed destination starts at `0x1051b540` |
| Second resize | Packed 320 × 180 to 64 × 36 at `0x1051a340` |
| Final mode 2 | Three planes at `0x10518840`, `0x10519140` and `0x10519a40`. The CP requests the first 2,304 bytes |

### Host execution check

The [host runner](../vm/run_sample.c) imports the original compiled network. The [segmentation backend](../vm/sema_host.py) checks the entire 2,546,112-byte slot against the stock SHA-256 in [prepare.py](../vm/prepare.py), including its SRAM declaration. It requires the 6.4.14 Linux x86-64 libraries from the [pinned SDK revision](../NOTICE.md) with the matching headers. This backend queries the imported kernel directly. Only the 6.4.8 [RGB replay](rgb.md) needs the external NBG parser. Set `TIM_VX_SEMA_SDK` to that build's `prebuilt-sdk/x86_64_linux` directory.

[COMPUTED] For target `VIP9000NANODI_PID0XD4`, 6.4.8 reported only `0xfff00` bytes of AXI SRAM and rejected the stock graph. The 6.4.14 build supplies `0x100000` bytes and passes `vxVerifyGraph`. Its file importer leaves the process in source-graph mode and the first tensor processor command crashes there. After verification the runner sets the exported internal simulator flag `_VXState::m_nbg` for the lifetime of the single graph process. This relies on an undocumented ABI, so the build checks both library digests. No graph, SDK or firmware file is modified. The test below checks a complete output hash on the first moving-square frame. It takes about a minute here.

```sh
A1M2_RUN_SEMA_GRAPH=1 python3 -B -m unittest discover -s integration \
  -p test_sema_graph.py -k unchanged_graph_on_synthetic_prc_frame
python3 -B vm/native_sema.py "$A1M2_ADAM_REPORT" "$A1M2_ADAM_LIST" \
  --feed private/frames.rgb --reply private/first.reply > private/first.json
```

`--feed` reconstructs the PRC level-0 plane and requires a SHA-256 match to the captured 460,800-byte DMA. To reuse that exact command list with a different input, replace `--feed` with `--frame` and supply one 640 × 480 RGB24 frame. The report identifies whether the selected frame matched the capture. Keep all replies and captures private.

[INFERRED] The [pixel model](../vm/sema_pixels.py) assumes a 2 × 2 box reduction, rounded Q11 conversion, a zero initial mask, neutral chroma for the three aliased labels and center sampling of 5 × 5 blocks. Hardware filtering, rounding and temporal feedback remain unverified. The camera's native Adam workers run on an emulated ARM CPU. The compiled network runs in the host simulator. This arrangement cannot establish the camera's physical accelerator selection, fallback behavior or throughput.

### Second command

[COMPUTED] After the segmentation read, the CP sends `[0, 0x10496000, 0x4d0, 0]`. Its list has two operations. The first programs the resize and converter for a 224 × 224 planar image at `0x104bb0d0`. The second selects stock slot 4. The simulator writes thirteen unsigned bytes. The native command uses a 64-byte output allocation at `0x104dfcd0`. The remaining 51 bytes retain their initial value of zero in this model. The worker cleans its mailbox and drives a rising GPIO edge.

The [scene replay](../vm/native_scene.py) checks the 1,232-byte list against the queued DMA and the frame against the recorded transfer. It uses an area average for the resize and the same Q11 color conversion as segmentation. The scores are reported in tensor order. Their class names and any connection to eye localization remain unverified. See the [paired frame procedure](frame-feed.md#replay-the-first-frame) for capture and readback.

### Second frame and peak processing

Use the [paired capture](frame-feed.md#check-the-next-launch) to run [native_detector.py](../vm/native_detector.py). It verifies the stock slot 18 and 14 spans against the load request and local dictionary before replay. With the default Human target the CP submitted one slot 18 descriptor and eight slot 14 crop descriptors. The separate [Bird profile](frame-feed.md#run-the-bird-worker) requests a different list.

[COMPUTED] Slot 18 uses NBG version `0x10016`. The external parser accepts through `0x10014`. The pinned 6.4.14 OpenVX importer accepts the original file. Its metadata API reports one 416 × 288 × 3 input and twelve outputs on a 52 × 36 grid. The native Adam worker programs a resize and planar conversion. The same area averaging and Q11 assumptions used for the scene graph apply here.

[COMPUTED] On the bird photograph, the simulator produced byte-identical tensors across repeated runs. It also issued 22 SRAM overlap warnings. The report records the count under `sram_overlap_warnings`. Hardware equivalence is unknown.

| Observed Adam JNP setting | Value in this replay |
| --- | --- |
| Mode at `0x0300301c` | `0x131000` |
| Grid, plane count and stride | 52 × 36, 20 planes, 1,872 bytes |
| Primary source at `0x0ff73a80` | Output 2 followed by 11 and 1, checked byte for byte |
| Secondary source at `0x0ffba800` | Output 5, 36 planes |
| Four bytes at `0x03003028` | 139, 44, 22, 174 |
| Scratch pointer | `0x0ffccc80` |

By default, the replay stops at the peak-processing device with `stopped_at=jnp_start` and a null acknowledgment. With `--finish`, the modeled peak device supplies IRQ 95. The native worker then runs eight slot 14 classifiers, completes the command and packs results. Peak grouping, placement and crop filtering remain approximations. The [XED experiment](../vm/native_jnp.py) models different 32 × 32 inputs. Its single-maximum rule has no validation for this mode. Running a bird photograph through this list does not establish selection of bird body and eye slots 8 and 7.

### Bird mode in the paired camera

Follow the [bird-eye recipe](bird-eye.md) to reproduce the first valid eye on the reference crop or run your own image.

[COMPUTED] Setting the ordinary Recognition Target preference to Bird changed the live scheduling path. With the [Bird profile](frame-feed.md#run-the-bird-worker), the AP supplied 4 and the CP applied 2. Stock 4.00 first issued segmentation and scene analysis. The initial XED list contained three resizes, three slot 7 executions and a JNP peak search. Its crop plan had already been prepared before the segmentation result. We saw no slot 8 prerequisite for this first scan.

The worker runs the original Adam command handler, native scheduler, stock 6.4.14 simulator calls and native result packer. The CP receives the result through its own SSI and DMA paths. The area filter, edge padding, Q11 conversion and strongest-cell peak model remain approximations. The emulator supplies no eye coordinates directly to the CP. It runs without a lens. Earlier control tests used different isolated crop geometry.

[COMPUTED] Three framings of the same local pigeon photograph gave different results. The original 3840 × 2560 RGB image had SHA-256 `1cdac237ececf564aabe1caceb2d57836db1645f0ebb0e424628cb1d3541043f`. Crop endpoints are exclusive. The cropped frames used bilinear sampling to 640 × 480 and the virtual PRC produced 640 × 360 UYVY. Each session used one repeated frame.

| Input | First three-region scan | Later observation |
| --- | --- | --- |
| Wide view | All nine peak counts were zero | CP published three invalid records |
| (1370, 1340) to (2250, 2000) | Two eye peaks passed, the third point failed and the Bird invalidator rejected the record | A four-region search published two valid records with the same left eye at (344, 136) |
| (1546, 1402) to (2074, 1798) | Left eye and third point passed, valid target 2 at (372, 157) | The same point recurred on the other frame bank. The CP then scheduled a 176 × 176 region centered at (372, 156) |

[COMPUTED] On the tight frame the first two CP publications had a left-eye score of 1.0 and visibility 255. The score threshold was 0.8906 and the visibility minimum was 180. The right-eye score was 0.8095 and the third point scored 0.9048. The measured pass bits were [1, 0, 1]. The CP's Bird-specific validity function returned zero for invalidation. The eye coordinates select RGB pixel (372, 210) in the feed, inside the visible pupil. The next adaptive search also produced a valid record, with target code 1. Counting every valid keypoint as a Bird hit would overstate persistence.

[COMPUTED] The combined requests in both close views had six entries. The CP supplied one XED resize, slot 7 and JNP, then one XHD resize, slot 8 and the XHD postprocessor. Only entries covered by the count are active. The reused command buffer retained stale entries after the list. Other scans may schedule these graphs differently.

[COMPUTED] On a fresh boot with the tight crop, the CP received 544 eye bytes at `0x34d86140` and 608 body bytes at `0x34d8a5e0` in one successful callback. The digest across the two buffers matched the native worker result. The CP read a body count of two. The combined scan and the subsequent four-region scan yielded no valid eye. The first two scans establish repeated detection on the same frame. They do not establish a persistent lock.

### Two-position test

[COMPUTED] We used the tight crop for two [horizontal displacement tests](frame-feed.md#check-a-horizontal-displacement). The worker reused simulator tensors only for identical graph and input hashes. The first three-region scan in each run returned a valid left eye at (372, 157) in the 640 × 360 plane.

* With a 30-pixel step left, the left peak moved two heatmap cells. The third point fell below the CP threshold. The pass bits were [1, 0, 0] and the second publication contained no valid eye.
* We screened four more shifts with the stock slot 7 simulator and chose a 60-pixel step right as a positive control. The CP processed frame sequences 1636 and 1638 for the first two eye scans. It published (432, 157) on the second scan. Both left eyes scored 1.0 with visibility 255, pass bits [1, 0, 1] and a successful Bird validity check. The CP buffers matched both native readbacks. All 580 overlapping columns matched on all 360 rows after the displacement.

[COMPUTED] In that positive control four of six slot 7 inputs came from a prefilled simulator cache. The worker ran the other two on demand. Both the input and the selected success case were controlled, so these observations cannot estimate detection rates, general tracking performance or focusing speed. No lens or focus actuator was attached.
