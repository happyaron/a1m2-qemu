# Camera frame delivery in the paired VM

The goal is to make the unmodified camera processor (CP) consume successive frames and issue its own recognition work. The [RGB diagnostic](rgb.md) exercises a separate guest application. Its annotated display cannot tell us whether the native path ran.

## Design and success criteria

1. **Trace control flow.** Observe the camera step, image detector table (IDT) parameter update and dispatch, optical detector (OPD) buffer changes and exposure sequence. Compare the same shooting mode with the feed disabled and enabled. Keep the camera firmware in charge of state transitions.
2. **Clock the source.** Start with two distinguishable RGB24 frames and loop them in virtual time. Latch a frame on each running CamV and SGC cycle at the programmed input phase. Respect pending image-input (IIF) acknowledgments. Record its sequence, virtual time and content identity independently of the guest. A source tick alone proves only that the device saw input.
3. **Deliver measurements.** Identify the interface the CP actually programs. Respect its enable bits, destination, format, pitch, ownership and acknowledgment. Publish a result only when a request exists. Check that the CP itself updates the OPD output, advances the exposure sequence and finishes its preview transition. A result or completion written directly into the firmware's private control structures would invalidate the test.
4. **Prove native consumption.** Match at least two distinct source frames to the guest's own inputs. Check the wake, submission and result paths separately. Stop or withhold the source to test that progress depends on it. A moving preview is insufficient evidence of AF.

Run the stock 17-network control first. Keep the optional R6 graph and phase-detection experiments separate until the stock path works. RGB cannot uniquely determine a physical pair of phase-detection samples. Any synthetic displacement must be labeled as a test input.

## Baseline

[COMPUTED] With frame-event mask 3, empty mount and IDT preload, an earlier paired shooting run reached preview step 39 of 40. The selected mask was `0x897f`. Only channel 2 disagreed, requesting `0x307` and reporting `0x326`. Both OPD buffers showed status `0x08` and zero metadata. That status is also an initialization value. It cannot identify the failing peripheral by itself.

Keep all frame files and logs private. See [the paired session procedure](recognition.md) for the boot and control checks.

## Prepare local frames

```sh
mkdir -p private
python3 -B vm/frame_source.py private/pair.rgb
python3 -B vm/frame_source.py private/photos.rgb --image first.jpg second.jpg
python3 -B vm/frame_source.py private/clip.rgb --video clip.mkv --frames 8
```

Choose one input. The default moving square needs only Python. Image conversion uses Pillow. Video conversion uses FFmpeg. Output is headerless packed RGB24, top to bottom, 640 × 480, exactly 921,600 bytes per frame. The tool prints a SHA-256 per frame and refuses to overwrite an existing file. This is a host interface. Guest image format and layout depend on the active peripheral.

## Trace the measurement path

Build the observer, then follow [the paired control run](recognition.md) with the timing, empty mount and IDT options. The CP section of the report separates execution counts from the `sensor_writers` table. The latter records stores, including writes overlapping a watched byte, by instruction address and last caller. The plugin cannot see device DMA directly.

| Question | Probe or field |
| --- | --- |
| Did firmware request the adjustment step? | `cam_step_request`, `cam_step_acquire`, `cam_step_enable_write` |
| Did firmware supply IDT parameters? | `idt_update`, `idt_update_lock`, `idt_params_copy`, `idt_sync_write` |
| Did the vertical post-processing task dispatch the IDT work? | `idt_resource`, `idt_sync_state`, `idt_dispatch` |
| Did the CP process or publish a measurement? | `opd_process`, `opd_staging`, `opd_decode`, `opd_copy`, `opd_publish` |
| Did either output reach exposure control? | `opd_a_sequence_write`, `opd_b_sequence_write`, corresponding valid bytes and `ec_seq_changed` |

The camera-step flag is also used by the adjustment sequencer. Its value alone cannot diagnose normal preview. Repeated zeros from the startup clear and status 8 from buffer initialization are insufficient evidence of an OPD job. Check the first-hit order and the writer addresses.

## Run a control and a feed

Rebuild with `vm/build.sh` and `python3 -B vm/observe.py build`. The [recognition procedure](recognition.md) describes the local stock profile and matching capture for `--adam`. Use the same shooting mode in each run. Start the control first by omitting only `--feed private/pair.rgb`. Save a preview sample, stop that session, then repeat with the feed. Keep a distinct trace and run directory for each.

```sh
vm/session.sh status
vm/session.sh --adam --trace start --frame-events 7 --front-lens-off --idt --idt-sa --dfs-clock --camcore --feed private/pair.rgb
# Operate the running camera, then set run_dir and trace_dir from THIS start.
python3 -B vm/observe.py preview "$run_dir" --require-running-feed > private/feed-preview.json
vm/session.sh --adam --trace stop
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-power-down --require-mount --require-idt --require-frame-clock \
  --require-dfs --require-camcore --require-opd-stream --require-feed private/pair.rgb > private/feed-report.json
```

Mask 7 includes the optional CamOutV route. Use mask 3 to compare without that route. Omit `--require-running-feed`, `--require-feed`, `--require-camcore` and `--require-opd-stream` for the no-source control. `--idt-sa` enables the SA peripheral independently of the IDT preload. The source is optional and needs frame-event bit 0. Use an immutable local file with no commas in its path. QEMU maps the file read-only and loops from index 0. A pending IIF interrupt retains the current frame until the guest acknowledges it. The `frame_feed` report samples the first eight latches, then powers of two. The feed check requires an acknowledged guest clock path plus increasing virtual timestamps and hashes matching two distinct source frames. A single still can loop but cannot pass the two-frame check.

Check `cp_exception` in preview and report, and `cp_link_errors` in the report. A sensor can tick after a guest exception. A trace can also pass a stage check and record a later link failure. Use `loader0_writes` and `loader1_writes` to see the first four writes to each upper RAM window and later samples at powers of two.

Run the preview check **in the target shooting mode**. The read-only `cp-frame-sequence` property must advance by at least two during the sample, with up to five extra seconds for a slow host. Inspect `feed_window` alongside `iif_control`, which lists IIF offsets 0, 0x10 and 0x50. Movie P can disable the IIF start interrupt while CamV and SGC keep running. The sensor continues sampling independently in this case. Neither the live counter nor the file hashes establish guest pixel consumption.

After building QEMU, run `python3 -B -m unittest discover -s tests -p test_frame_device.py` for a firmware-free device test. It drives the registers through QEMU's stdio qtest interface with the CPUs stopped. It checks virtual timing, interrupt acknowledgment, frame ownership and wraparound.

## Synthetic CAM0 measurements

Using both `--idt-sa` and `--feed` activates the [experimental measurement path](../vm/opd_device.h). With either option absent, the new measurement device is inactive. Firmware still has to issue a job. The device never writes a capture descriptor, OPD sequence, validity byte or exposure state.

[COMPUTED] In the 4.00 CP, the CAM0 selector at `0x8cf80c` sets the parameter and result addresses. The stores at `0x801a70` and `0x801a7c` issue the two core commands. The decoder at `0x322abc` checks for `0x1000` before calling the statistics routine. The brightness consumer at `0x366c5e` reads 12-byte records. These observations establish software behavior. The device below is a test approximation.

| Device input | Implemented behavior |
| --- | --- |
| SA base `0xf3590000` | Bit 0 at the base enables jobs. Command bits 1 and 2 at offset `0x0c` must both arrive for the same frame and address pair. |
| Word addresses at offsets `0x1098` and `0x109c` | Require a RAM parameter block with a result destination 256 bytes later. Reject unmapped, device and unsupported memory. |
| Parameter bytes at `+0x14` and `+0x20` | Scale 12 horizontal and 10 vertical boundaries by the last edge of each axis. Reject non-increasing edges. |
| Raw result | Compute a [synthetic luma grid](../vm/opd_grid.h) and write only the first 1,188 bytes. The remaining statistics, color ratios, phase samples and full-resolution pixels are unmodeled. |
| Completion | After a synthetic 100 µs delay, recheck enable and addresses. On successful write set the low half of `+0x10b8` to `0x1000`, then set bit 0 in both factor banks at `+0x204` and `+0x304`. Their masks and write-one-to-clear acknowledgments remain independent. |

The delay, paired completion, brightness scaling and secondary metric are assumptions. The firmware-free tests compare all 99 cells on black and white input, guard bytes, factor acknowledgments and cancellation on destination changes. The `opd_completions` array in the report contains sampled device writes and their source sequence. Check `opd_grid_decode`, `opd_publish` and the metadata writers separately. The firmware can read an initialized empty grid many times without submitting a job.

## Capture selection

The vertical task supplies a descriptor to its enqueue routine at `0x5294e0`. A null argument skips the enqueue. Compare `capture_mode_word` and `capture_handler` from the selector with `capture_descriptor` and `capture_enqueue`. The preview command also samples the current descriptor callback, enable, countdown and inhibit flags under `capture_queue`. A selected callback is evidence of scheduling only. Follow it through `idt_update` and `opd_submit` before attributing an empty result to the measurement device.

## Stock 4.00 controls in Movie P with the clock model off

[COMPUTED] All three runs used the stock 17-network profile, an empty mount, the IDT preload and the SA register bank. The two feed runs used the default moving square. All ended at preview index 39 with channel 2 alone pending. Exposure requested `0x307` and reported `0x326`. The counts below cover sessions of different lengths and cannot measure frame rate.

| Run | IIF acknowledgments | Live source sample | IDT updates | OPD submissions | Recognition inputs |
| --- | ---: | --- | ---: | ---: | ---: |
| Mask 3, source off | 1,855 | Disabled | 0 | 0 | 0 |
| Mask 3, source on | 1,634 | 2,130 → 2,132 | 0 | 0 | 0 |
| Mask 7, source on | 1,623 | 1,855 → 1,857 | 0 | 0 | 0 |

The two-frame callback at `0x513b64` ran 1,532 times in the mask 3 feed test. The IIF control words changed from `1, 1, 1` at startup to `0x50, 0x10, 1` in Movie P. A test that only checks the first two hashes would miss a source that stopped at this transition.

### DFS readiness check

[COMPUTED] A repeat with mask 7 and additional probes observed both AF-ON and half-press interrupts. The callback ran 742 times. It reached the check at `0x5143a8` 245 times. Every visit branched to the early return at `0x514fb2`. None continued at `0x5143ae`. This branch precedes the FDT update and the later IDT work. In the same run the IDT synchronizer ran 245 times and never dispatched.

| Evidence in the CP report | Meaning |
| --- | --- |
| `dfs_command` sampled only 1 | The dispatcher at `0x4fc8d6` received one command. Its table maps 4 to the fixed-mode handler at `0x4fc962`. |
| `sensor_writers.dfs_state_write` | The CP wrote 0 at `0x4fc8f4` and 1 at `0x4fcf0a`. The observer tracks the low byte of the state word at `0x01225d5c`. |
| `dfs_state`, `dfs_check` | The helper at `0xbb3fb4` compares this word with 2. Samples showed state 1 and a false result. |
| `dfs_set_fixed`, `dfs_continue` | Both counts were zero. The fixed-mode handler contains a store of 2 at `0x4fc984`. |

## Clock readback

[COMPUTED] With frame mask 3 and the source running, the CP sent the camera-ready acknowledgment and entered power management phase 4. At `0xca2cdc` it requested mode 1. At `0xca3ef4` it read back 0. The delayed comparison ran 57,021 times. All 84 capture checks returned early. The old SCU model set command-complete without updating the mode.

The optional [SCU change](../vm/dfs-clock.patch) builds on the existing `cp-scu-cmd` device. The CP clears completion bits at `0xf1388f48`, writes its request to `0xf1388f54`, then strobes bit 0 of `0xf1388f50`. With `--dfs-clock`, the device copies the low eight mode bits into `0xf1388f58` before reporting completion. Bit 8 of the request controls synchronous waiting. It does not carry over to the busy bit in the result. Completion is instantaneous. Clock rates and switching latency are unmodeled.

To reproduce the baseline, keep the same frame source and omit `--dfs-clock` and `--camcore` at startup and `--require-dfs`, `--require-camcore` and `--require-opd-stream` at report time. Inspect `dfs_scu_request`, `dfs_scu_current`, `dfs_upm_phase` and `dfs_state` in the live preview. For the enabled run, `--require-dfs` checks the ordered records under `cp.dfs`. It requires the request, start, matching readback, outgoing and incoming command 4, the fixed handler, the native store of 2 at `0x4fc984` and a subsequent capture continuation. A command-complete bit or a snapshot of state 2 alone cannot pass.

[COMPUTED] The first enabled run advanced through power management phases 1, 2, 3, 4 and 5. The CP observed mode 1 immediately, issued commands 1, 0 and 4, and wrote states 0, 1 and 2. All seven capture checks continued. Four IDT updates led to one dispatch. The guest started both measurement cores and the device wrote a grid at `0x33dc1800` from frame 1,584. The link then stopped during an AP transfer.

`--require-opd-job` checks that the capture continuation preceded FDT and IDT updates, dispatch, native submission and both core starts. It also requires a device grid write with a nonzero source sequence in the paired log. It does not check decoding, publication or recognition.

### Shooting transfer window

[COMPUTED] The AP transferred a 3,840-byte chunk to `0xfe98a000` on the CP. The generic link had admitted only low DRAM. The 4.00 CP settings in `DmmCfg.bin` at offset `0x190` and the window table at `0xd88a80` agree on a 5 MiB region starting at `0xfe800000`. The machine already provides it as `cp.loader1` with `cp-loader=on`. The [transfer model](../vm/pcie-copy.patch) now accepts writes into that window when the entire transfer maps to direct RAM. Reads still use low DRAM.

[COMPUTED] The next mask 3 run passed all 24 DFS checks, ran 12 IDT updates and had no link error. The synchronizer sampled state 1 eleven times. The guest repeatedly reset the parameters before dispatch. The CP UART then recorded a data abort in `CAM_VD_SEQUENCE`. The source counter continued to advance. This run did not produce a measurement.

[COMPUTED] A mask 7 repeat confirmed successful writes to the same region, starting at `0xfe98a000`, `0xfe98af00` and `0xfe98be00`. There were 24 capture continuations, 13 IDT updates, one dispatch, and one raw grid from frame 1,583. Both OPD factor registers had bit 0 set and both interrupt masks read zero in the final snapshot. Neither core acknowledgment ran. The decoder and publisher did not run. A final mask snapshot alone cannot establish when the guest masked interrupts.

### CamCore L0 and refresh

[COMPUTED] Both runs with the RAM fix stopped at the firmware's own refresh retry limit in `CAM_VD_SEQUENCE`. When the counter reached 11, the firmware entered its exception handler. The checks below distinguish three reasons the firmware can request a refresh.

| Observation | Interpretation |
| --- | --- |
| `cam_head_result`, `cam_l0_result`, `cam_iif_pre_result`, `cam_iif_post_result`, `cam_refresh_request` | Camera setup and start return codes, and an explicit request to refresh on error. |
| `cam_l0_arm`, `cam_l0_signal`, `cam_l0_wait`, `cam_l0_poll`, `cam_l0_lost` | L0 start clears bit 0 of event group `0x3e`. The callback at `0xbc4950` signals that bit. A failed poll can request a refresh. |
| `cam_refresh_flags` | A separate request from the camera status byte when bits in `0x81` are set. |
| `cam_refresh_count`, `cam_refresh`, `cam_refresh_limit` | Retry count, recovery attempt and limit reached. |

[COMPUTED] In a second mask 7 run the CP passed all 24 DFS checks again. It issued one job at frame 1,598. The 1,188 bytes at `0x33dc1800` matched the device log by SHA-256. The CP's grid boundaries were 0 through 11 horizontally and 0 through 9 vertically. Recomputing brightness records independently from both moving-square frames matched the three observed writes. Odd sequences used source index 0 and even sequences used index 1. These were separate runs with one job each. None reached `opd_publish` or `frame_input`.

[COMPUTED] All 13 L0 starts returned zero and cleared the event bit. There were zero L0 signals and 11 failed polls with result `0xffffffce`. The refresh counter rose from 0 to 11. There were also 23 explicit refresh requests. The first preceded the first failed L0 poll. The pre-input result changed from zero to `0x208` on the second start. Camera head setup returned `0x2a06` on 11 later calls. The flag samples were zero.

[INFERRED, medium confidence] Trace the first setup error and the CamCore L0 callback registration together. The callback at `0xbc4950` can be reached from the PIG start handler at `0x264120`. The run showed no layer interrupt enable at `0x26fb08` and no CAM0 interrupt. An absent interrupt alone cannot establish which peripheral should signal. Native bird-eye AF remains unverified.

## CamCore frame events

[COMPUTED] The camera task registers two callbacks per layer through a separate interrupt controller. The earlier `cam_start_enable` probe covers another registration method. The control trace showed the CP enabling bit 27 and then reading zero from the same register when it tried to add bit 26. Its CAM0 and CAM1 register pages were unmapped. The image transfer controls on mapped AIF pages retained bit 0, leading to a busy return of `-3` when the guest submitted parameters again.

| CP evidence | Device behavior |
| --- | --- |
| `cam_pig_start_register`, `cam_pig_start_enable` | Start uses bit 26 at layer offset `0x70`, selected by `0x20`. |
| `cam_pig_register`, `cam_pig_enable` | End uses bit 27 at the same mask, selected by `0x24`. |
| `cam0_irq`, `cam1_irq`, `cam_pig_ack` | Interrupts 50 and 51 each cover three layers. The firmware acknowledges pending bits by writing ones to offset `0x68`. |
| `cam_pig_irq`, `cam_pig_dispatch`, `cam_l0_callback` | The start handler dispatches to the firmware's current callback. The CP owns the subsequent L0 event and refresh state. |

The [device](../vm/camcore.h) models transfer timing only. It consumes the observed IIF, AIF and camera run bits on a latched frame. The 100 µs gap between start and end is synthetic. For the DFS-only comparison, omit `--camcore`, omit `--require-camcore` and replace `--require-opd-stream` with `--require-opd-job`.

[COMPUTED] The first implementation cleared the L0 wait, but the CP still reported 11 errors of `0x3206` and stopped. Completing the additional layer 2 and metering transfers cleared that failure. The repeat recorded 242 L0 signals and 241 polls, zero missing L0 events, zero layer 2 errors and no CP exception. The transition ended at current and target 8 with no pending channels. Exposure reported the requested `0x307`. The `--require-camcore` check rejects a stopped guest, link errors, missing probes and the previous refresh failures.

## Confirm fresh measurements

[COMPUTED] That repeat recorded 236 submissions and 231 publications, but only one device write. Both interrupt masks were zero and the guest read the result status without acknowledging the factors. The old pending-factor check prevented the next measurement. The model now keeps masked factors latched and accepts another job after the previous timer finishes. Either enabled pending factor still blocks a new job.

The observer hashes all 1,188 bytes at entry to the CP grid decoder. `opd_reads` pairs a decode with the most recent preceding write to that destination using the same host monotonic clock and SHA-256. It counts each write at most once and stops before sparse logging. `--require-opd-stream` requires two different source sequences and grid hashes, repeated native publication and exposure sequence changes. Use input that changes the brightness grid.

[COMPUTED] On stock 4.00 in Movie P, the CP published 117 measurements and exposure changed sequence 116 times. All 57 matched reads in the dense sample also matched an independent calculation from the moving-square input. The guest alternated between `0x33dc1800` and `0x33dcb800`. All sampled masks were zero. The CP triggered PRC0 129 times with no corresponding interrupt.

## Native frame queue

To test [PRC0](../vm/prc_device.h), use the same stock profile and moving-square input as above. Rebuild both QEMU and the observer. Leave out `--prc` for the metering-only comparison. The PRC experiment requires a source and the board's default AIF port page.

```sh
vm/session.sh status
vm/session.sh --adam --trace start --frame-events 7 --front-lens-off --idt --idt-sa --dfs-clock --camcore --prc --feed private/pair.rgb
# Set run_dir and trace_dir from this boot. Enter shooting mode and inspect the display.
vm/session.sh --adam --trace adc 1 4 0x150
python3 -B vm/observe.py preview "$run_dir" --require-running-feed > private/prc-preview.json
vm/session.sh --adam --trace key AF-ON --hold 3 --settle 2
vm/session.sh --adam --trace key SHUTTER_HALF --hold 3 --settle 2
vm/session.sh --adam --trace stop
vm/session.sh status
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-af-keys --require-mount --require-idt --require-dfs --require-adam-command \
  --require-opd-stream --require-feed private/pair.rgb > private/prc-report.json
```

[COMPUTED] Stock 4.00 writes five destination addresses at `0xf35a0128..138`, selects all levels at `+0x13c`, enables mask 6 at `+0x08` and starts the engine at `+0x110`. The interrupt table at `0xf6da60` maps INTID 117 to the handler at `0x282864`. The handler acknowledges status at `+0x04`. Cause 2 reaches the camera task, which calls the recognition sequence. The CP frame descriptor uses the `0x800000000` alias of the device addresses.

| Level | Active pixels | Pitch in pixels | Offset in bytes |
| --- | --- | --- | --- |
| 0 | 640 × 360 | 640 | `0` |
| 1 | 320 × 180 | 320 | `0x96000` |
| 2 | 160 × 90 | 192 | `0xbb800` |
| 3 | 80 × 45 | 128 | `0xc6c00` |
| 4 | 40 × 22 | 64 | `0xca800` |

[INFERRED, medium confidence] The allocation spacing is consistent with two bytes per pixel. The device uses limited-range UYVY, nearest-neighbor resizing of the full RGB frame and a 100 µs delay. Byte order, filtering, crop and latency have not been measured on hardware. Only this layout is modeled. The device checks every destination against RAM and the programmed offsets before writing, then raises the interrupt. The firmware owns the queue and all recognition decisions.

[COMPUTED] The first four callbacks reached `frame_input` and `frame_enqueue`. An AP transfer to `0xfe0b3300` then stopped the link. Both the CP window table at `0xd88a60` and `DmmCfg.bin` at `0x17c` identify the first 5 MiB window at `0xfe000000`. Writes to either upper window now require the full transfer to fit in one directly writable RAM region. The link rejects transfers in the gap between them.

[COMPUTED] Before the paired wake model was added, the stock run with both windows available recorded 181 PRC callbacks and 181 native frame inputs. All 56 queue attempts returned 1. The other 125 inputs followed the frame release path. The firmware dispatched one Adam wake request, received zero wake interrupts and entered timeout recovery once. There was no CP exception or link error. Both AF buttons reached the guest. This run used the default shooting settings and a moving square. No bird-eye submission was observed.

`--require-prc` includes the CamCore check, requires repeated guest interrupt delivery and queue acceptance, and compares up to eight initial PRC writes against the native plane addresses, sizes and pitches.

## First Adam command

[COMPUTED] In the stock 4.00 Movie P run with a moving square, the CP received 215 native frame inputs. It accepted 57 queue entries and released 158 frames. A single frame reached Adam. Both AF key handlers ran. The trace ended without a CP exception or link error. The driver timed out once after launching segmentation, with recovery argument 4. No bird-eye submission occurred.

Use the `--adam --trace` profile and the report command above. The observer offers three increasingly strict checks.

| Check | Required evidence |
| --- | --- |
| `--require-wake` | A successful PowerDown, first frame enqueue, request 14, P9.11 pulse, third P17.0 interrupt, successful event and release of resource `0x26` |
| `--require-adam-frame` | Wake and PRC checks, a type 8 copy from the guest's first plane, matching job ID and callback status 0, and matching SHA-256 over all 460,800 bytes |
| `--require-adam-command` | Frame check, all seven list transfers, matching graph bindings and result request, command agreement between the queue, driver and mailbox, SSI interrupts, successful bus receipt and P0.6 strobe |

[COMPUTED] Frame sequence 1621 used CP address `0x33efba00`, exposed through the alias `0x833efba00` in the frame descriptor. Job 3 sent the 640 × 360 plane to `0x13000000`. The match uses the most recent preceding write to that source. This matters when PRC reuses a buffer. The [Adam RAM model](../vm/adam_io.h) covers two frame banks of `0x258000` bytes each and the adjacent work allocations in `[0x10496000, 0x10757600)`. The input pixel format remains a modeling assumption.

[COMPUTED] The CP uses OctalSPI for the frame and list writes. It then uses SSI0 at `0xf101c000` to deliver the execute command. The [SSI model](../vm/adam_ssi.h) handles three P0.7 requests and corresponding GPIO4 interrupts at INTID `0x124`. DMA channel 9 stages 16 bytes at `0xf6001800`. Channel 3 transfers them to the SSI FIFO. The CP receives INTIDs `0x183` and `0x17d`, reads a 16-byte bus receipt and strobes P0.6. The emulated ready delay is 20 µs. The register model covers this observed command path only.

The command is `[0, 0x104dfe00, 0x550, 0]`. The seven separately aligned parameter transfers span `0x63c` bytes. The observer checks each written span against the private `adam-list.bin` in the trace directory. Treat that file as private firmware-derived material. The default model leaves the command pending. Use the optional replay below to supply a result from the original compiled network.

## Replay the first frame

Use the [6.4.14 host backend](recognition.md#host-execution-check) and the paired stock configuration above. This is a capture and replay test. The host runs inference outside QEMU so its wall time does not expire the CP's driver timeout. Use a single RGB24 frame to keep the input stable between boots. The two-frame `--require-feed` and `--require-opd-stream` checks belong to the moving-input experiment.

1. Create the input with `python3 -B vm/frame_source.py private/one.rgb --image "$photo"`. Capture the first Adam command as above with `--feed private/one.rgb`. After stopping, save a report with `--require-adam-command`. Set `first_trace` to its trace directory.
2. Run the first list through the native Adam workers and the host simulator. The reply file must be new. It contains data derived from your frame and firmware.

```sh
python3 -B vm/native_sema.py private/first-report.json "$first_trace/adam-list.bin" \
  --feed private/one.rgb --reply private/seg.reply > private/seg.json
vm/session.sh --adam --trace start --frame-events 3 --front-lens-off --idt --idt-sa \
  --dfs-clock --camcore --prc --sema-reply private/seg.reply --feed private/one.rgb
```

3. Enter Movie P as before, then stop the VM. Use the new trace and run paths below. The segmentation check requires the CP's successful result callback, the hash of all 2,304 bytes in **CP memory**, the frame ID, destination and 64 × 36 geometry, and the firmware's valid flag. This run also captures the next list.

```sh
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-sema private/seg.json > private/second-report.json
python3 -B vm/native_scene.py private/second-report.json "$trace_dir/next-list.bin" \
  --feed private/one.rgb --reply private/scene.reply > private/scene.json
cat private/seg.reply private/scene.reply > private/frame.reply
```

4. Repeat the paired run with `--sema-reply private/frame.reply`. After stopping, use its new directories with `vm/observe.py report` and both `--require-sema private/seg.json` and `--require-scene private/scene.json`. The scene check compares the 64-byte CP destination against the result of [graph 4 replay](../vm/native_scene.py).

The CP rotates the first frame between Adam addresses `0x13000000` and `0x13258000`. A different source pointer changes the list digest. If the QEMU log says `no matching replay`, save that run's report with `--require-adam-command` and replay the newly captured list. Concatenate the complete reply records for both banks, and pass the JSON for the selected bank to each check. The device requires a matching graph, list, frame, command, acknowledgment and result digest. It serves one segmentation job and one scene job in that order. After the scene read, the CP repeats the standby and wake exchange. The device accepts the same power command and parameter digest, pulses the completion line and captures the next list. It withholds the detector completion.

[COMPUTED] With a local bird photograph, graph 5 produced 17,457 nonzero bytes out of 57,600. The compact plane contained 697 nonzero labels. The CP's queued type 13 read reached the callback in driver state `0x24`. The callback's destination hash matched the isolated result. The CP passed the same pointer to the publication path and reported a valid mask at `0xa64e1a`.

[COMPUTED] The next command returned through SSI0. DMA3 received the 16-byte acknowledgment and 64-byte result via the FIFO at `0xf101c060`. DMA9 moved both through scratch at `0xf6001800` into the CP. At driver state `0x23`, the callback saw the expected 64 bytes at `0x0139a780`. The 13 scores in tensor order were `62 0 2 0 0 2 106 243 241 0 0 0 0`. These values describe one frame. Neither test establishes eye coordinates or AF performance.

[COMPUTED] The paired test used `--frame-events 3` to leave the optional CamOutV interrupt disabled. With mask 7, some runs reached Adam while two aborted at CP `0x47021e` before the first frame transfer. The cause of that intermittent startup failure is unknown.

## Check the next launch

After the combined run, use the graph reports corresponding to the bank in the new trace. Keep the report outside the source tree or in the ignored private run directory.

```sh
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-sema private/seg.json --require-scene private/scene.json \
  --require-detector-command > "$trace_dir/verified.json"
python3 -B vm/native_detector.py "$trace_dir/verified.json" \
  "$trace_dir/detector-list.bin" --feed private/one.rgb > private/graph18.json
```

[COMPUTED] The CP returned success from the second standby request and issued another wake. The [check](../vm/detector_list.py) matches the next 460,800-byte upload to the latest PRC write, checks both copy callbacks and compares the private 10,336-byte list to the bus digest. The CP sent `[0, 0x10550c00, 0x74, 0]`. The length covers the count and fourteen 8-byte entries. The parameters follow that header in Adam memory. A successful bus receipt and launch can be followed by a timeout because the device has no reply for this list.

For the optional integration tests, set `A1M2_DETECTOR_TRACE` to the directory containing `verified.json` and `detector-list.bin`, and `A1M2_DETECTOR_FEED` to the original RGB24 file. The tests exercise the native control path with synthetic output planes. The [standalone command](recognition.md#second-frame-and-peak-processing) above runs the compiled graph.

## Run the Bird worker

The [bird-eye recipe](bird-eye.md) covers first-time setup, both frame banks, the camera key sequence and automatic report selection.

Use stock 4.00 inputs and the [first-frame procedure](#replay-the-first-frame) for segmentation and scene replies. Both frame banks can occur. For a different single image use `--frame private/one.rgb` in place of `--feed` with both native scripts and regenerate the replies for each captured bank. This preserves the captured commands, marks a changed frame in the report and binds each new reply to the new image. Concatenate the replies into `private/frame.reply`. Keep the original reports for comparison.

The Bird profile changes the AP startup preference for Recognition Target. The ordinary menu changed BK4 item `0x02cf03a7` from 1 to 4. The separate AP RAM preload differs by one byte at `0x9e10a`. The CP settings volume, executable images and network dictionary remain stock.

```sh
python3 -B vm/prepare.py --bird
vm/build.sh
python3 -B vm/observe.py build
vm/session.sh --bird --adam --trace start --frame-events 3 --front-lens-off \
  --idt --idt-sa --dfs-clock --camcore --prc --sema-reply private/frame.reply \
  --bird-worker --feed private/one.rgb
```

Use the same `--bird --adam --trace` flags for each UI action and for `stop`. Inspect each screenshot before proceeding. Finish setup and enter shooting. In the initial Movie Intelligent Auto screen, recognition ran automatically. AF-ON can display a mode exclusion. A key interrupt alone does not establish AF activation.

For a complete report, stop with `vm/session.sh --bird --adam --trace stop --drain`. This lets the CP finish an outstanding host computation and flush the observation plugin before session cleanup. The monitor wait has a 300-second timeout. An immediate stop during a calculation can leave the CP log without final counters and the strict checks will reject it.

The opt-in worker requires the same Python, firmware, compiler and SDK environment as the offline tools. On an unmatched XED launch QEMU supplies the resident list, parameter transfer and UYVY plane to [bird_replay.py](../vm/bird_replay.py) in a private `xed-*` subdirectory of the trace. The CP pauses during the host calculation. QEMU checks the returned command, ACK, SHA-256 of the concatenated transfers, stock graph, frame and result before signaling completion. Matching later launches can reuse the result. A simulator error leaves the command pending. The worker supports one to eight XED crops and the observed XED-then-XHD layout. It caches identical graph inputs under the private trace directory. Host elapsed time cannot measure camera throughput.

Use the trace and VM directories printed at startup. Select the graph reports corresponding to the first frame bank and the first worker's `result.json`. Without `--bird-worker`, omit `--require-xed` and use `--require-bird-command` for a capture-only run.

```sh
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-sema "$seg_json" --require-scene "$scene_json" \
  --require-xed "$xed_json" > "$trace_dir/verified.json"
```

The Bird check matches the AP selection with CP message `0x41030005`, target 2, tuning pointer `0x1739540`, the second PRC frame, the two DMA writes, CP queue, SPI and command launch. The XED check additionally requires a successful CP callback with the same result digest at the requested destination. Add `--require-bird-eye` to require a valid, in-frame Bird eye in the first record of the initial three-region publication. It compares the converted records with the CP publication buffer and checks the observed score, visibility and final validity branch. A run with a later acquisition can still have valid eyes. Inspect `cp.samples.xed_output` and `cp.samples.xed_publish` for the complete sequence.

For a combined list, add `--require-mixed "$mixed_json"` using the corresponding worker report. This checks both stock graph identities, the list and parameter transfer hashes, the combined result and both destinations at one successful CP callback. Each request directory contains `request.bin`, `result.json` and `result.reply` after a successful execution. Use `graph_ids` and `parameters_sha256` in the report to distinguish requests. A pending request at shutdown can leave an incomplete directory.

For offline replay, save the verified JSON beside the captured transfers. The following command processes the captured feed once and runs the native scheduler with each frame-bank binding. Append these replies to the matching segmentation and scene replies to avoid waiting for simulation inside QEMU.

```sh
python3 -B vm/bird_replay.py --capture "$trace_dir/verified.json" private/one.rgb private/eyes
cat private/frame.reply private/eyes/xed-*.reply > private/bird.reply
```

All request files, replies, tensors, input frames and VM logs belong in ignored private directories.

### Check a horizontal displacement

Start with a single RGB24 image that gives a valid eye in the first crop. This example moves every row 60 pixels right, fills the exposed strip with the leftmost pixel, and writes a repeating A, B, B, A feed.

```sh
python3 -B - <<'PY'
from pathlib import Path
a = Path("private/one.rgb").read_bytes()
rows = [a[i:i+1920] for i in range(0, len(a), 1920)]
b = b"".join(row[:3] * 60 + row[:-180] for row in rows)
Path("private/right.rgb").write_bytes(b)
Path("private/step.rgb").write_bytes(a + b + b + a)
PY
```

Prepare segmentation and scene replies for both images at both banks and concatenate them. Use the Bird worker with that reply file and `--feed private/step.rgb`. After two `xed_publish` events, stop with `--drain`. Identify the reports by comparing their frame and transfer hashes with the trace, in launch order. The initial segmentation and first eye command can use different images.

```sh
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
  --require-sema "$seg_json" --require-scene "$scene_json" \
  --require-feed private/step.rgb --require-bird-eye \
  --require-xed "$first_xed_json" --require-bird-shift "$second_xed_json" \
  > "$trace_dir/verified.json"
```

This check is specific to exact horizontal steps by an even number of pixels. Each of the first two three-region scans must pass its own Bird decision and match its transfer hashes, simulator result and CP readback. The verifier checks the same eye and row, derives the signed displacement, and compares every overlapping UYVY pair in the uploaded images. The CP can skip feed ticks. Repeated input, a missing detection or a change of target fails the check. A pass demonstrates two localizations, without establishing identity tracking between them.
