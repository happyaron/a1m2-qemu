# Check the native SAIP path on 4.00

The Bird worker answers Adam graph requests. The separate ZPD path prepares paired lines for `SaipDnb`. Run the checks independently. A published eye, an OPD measurement or driver initialization alone cannot pass `--require-saip`.

## Reproduce the Movie P control

Use the [Bird setup](bird-eye.md) through step 1 with the stock profile, capture and RGB24 image. Rebuild the observer before starting a fresh session. This control runs CamCore and metering with the simulated empty mount. It leaves PRC and the host Bird worker off so an unmatched crop cannot block the monitor.

```bash
python3 -B vm/observe.py build
bird_mode=--adam
bird_start --frame-events 3 --front-lens-off --idt --idt-sa --dfs-clock \
    --camcore --feed "$bird_image"
```

Use the [setup screens in step 2](bird-eye.md#2-boot-the-bird-profile) to reach shooting. Select Movie P before pressing either AF key. Check the movie icon and P on the new screenshot.

```bash
bird_vm adc 1 4 0x150
python3 -B vm/observe.py preview "$run_dir" --require-running-feed
```

Wait for current and target 8 with an empty pending list. Sample once while each input is held. Verify the press and release pairs in `cp.samples.af_on_level` and `cp.samples.shutter_half_level`. The setup half-press is a separate pair.

```bash
for key in AF-ON SHUTTER_HALF; do
    bird_vm key "$key" --action down --settle 2.5 --wait-change 1
    python3 -B vm/observe.py preview "$run_dir" --require-running-feed > "$trace_dir/$key.json"
    bird_vm key "$key" --action up --no-shot
done
bird_vm stop --drain
vm/session.sh status
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" \
    --require-af-keys --require-frame-clock --require-mount --require-idt \
    --require-dfs --require-camcore --require-opd-job > "$trace_dir/controls.json"
python3 -B vm/observe.py report "$trace_dir" --run "$run_dir" --require-saip
```

The last command is the independent pass criterion. It currently exits nonzero. To compare against a working eye scan, repeat the full [Bird recipe](bird-eye.md) with the new plugin. Inspect `cp.saip` in its JSON and run that last command on the Bird trace after shutdown.

## Read the evidence

The [plugin](../vm/observe.c) verifies the CP instruction bytes before counting. For the setter and object states it records the completed 32-bit store, including the effective address and value. As a control, `cp.samples.opd_a_init` recorded 8 at `0x1f3d1e4`. A live `preview` reads RAM sequentially. Use the stopped trace for counts.

| Checkpoint | CP evidence |
| --- | --- |
| Installation | `zpd_install` at `0xbef74c` receives the callbacks. `saip_init` at `0x56359c` enters driver setup. |
| Frame entry | `zpd_frame` at `0xbef61a` checks the sequencer callback. `zpd_frame_call` at `0xbef644` invokes it. |
| Allocation | `zpd_allocate` at `0xa8b28a` reads the request. `zpd_gate` marks admission. States 1 and 2 are `zpd_seeded` and `zpd_requested`. |
| Frame parameters | `zpd_destination` at `0xbf40ee` writes P to the setter's base + `0x84`. `zpd_descriptor` at `0xbf4102` reads back job, status pointer U, P, capacity and line count. |
| Arm and readiness | `zpd_control` at `0xbf3ce4` writes H + `0x84` at `0xf8100084`. Bit 0 enables the frame, bit 3 selects the bank and bit 14 records a descriptor hit. IRQ 6 alone carries no job ID. The CP must accept the returned status and set state 3. |
| Dispatch | `saip_build` at `0xbdc7d2` sees the object, job and P. `saip_input` records the translated buffer and geometry. `saip_submit` at `0xbdd424` passes the low job byte. `saip_accepted` records state 4. |
| Result | `saip_callback` at `0xbdcbf8` precedes worker delivery, the firmware's job/status check and result lookup. `saip_converted` at `0xbdd4f6` records state 5 after successful conversion. |

The two direct M + `0x84` addresses are `0xf8100184` and `0xf8105384`. The setter can also target staging RAM. A staged store does not prove that a later DMA copy reached the shared bank. The observer sees CPU stores and CP-side completion. It cannot validate the contents of paired sensor lines or lens movement.

In `cp.saip`, `hits` are exact once `final_counts` is true. `destination_samples`, `nonzero_samples` and `direct_samples` describe the logged subset. Older traces without the setter probe omit this section. The [job check](../vm/saip.py) requires an uninterrupted sequence through state 5. It compares the 31-bit job and P before matching the object and low job byte, and requires zero callback and delivery status. It can miss interleaved jobs or jobs beyond the first 64 dense samples. A null `matched_job` alone cannot establish zero activity.

## Observed on 4.00

[COMPUTED] All four stopped traces had zero hits for `zpd_allocate`, `zpd_destination`, `saip_build`, `saip_submit` and `saip_converted`. Each reached `saip_init` once. Counts cover whole boots with different durations.

| Run | Observation |
| --- | --- |
| Bird worker, mask 3 | `--require-bird-eye` verified a left eye at (372, 157). `--require-mixed` verified the later [7, 8] list and both CP readbacks in that same trace. A subsequent key command timed out during host inference, so this run only establishes recognition. |
| Saved replies, mask 3 | Movie Intelligent Auto showed an exclusion on half-press. Both key pairs reached the CP. A later mixed request lacked a matching reply and one driver timeout was recorded. |
| Metering, mask 3 | Movie P, 580 OPD submissions and 573 publications. AF-ON and half-press reached the CP with the feed advancing, preview at 8 and no pending channels. |
| Metering, mask 7 | Before leaving Language, `adc 1 4 0x200` then `adc 1 5 0x80` yielded MR2 with the movie icon and P. The run also reached ordinary Movie P. There were 552 OPD submissions and 545 publications. |

[COMPUTED] In both metering runs the two allocation modes, controller pointers, job counter, busy byte and IRQ 6 callback were zero during the settled key holds. The SAIP driver pointer was `0x1627db8`. With mask 7 the installed frame and allocation callbacks read `0xad8235` and `0xa8b28b`. Neither metering run entered `zpd_frame`. Neither had a CP exception, link error or Adam timeout.

[INFERRED] The earliest missing step in these runs is the ZPD frame request. The driver has no submission to complete. The next useful observation is which shooting configuration starts the sequencer and supplies the allocation modes at `0x0184c6c8` and `0x0184c6cc`. All four runs used the simulated empty mount and entered movie mode. Still mode and an attached AF lens remain untested.
