# Porting the paired camera VM

The upstream α7 IV project provides two QEMU machines. The AP runs AArch64 Linux and the camera UI. The CP runs the camera control firmware. A Python bridge exchanges PCIe traffic and advances their clocks together. Adam is the firmware's accelerator-side subsystem. The paired VM implements a limited device interface for it. Separate Unicorn runs execute selected ARM handlers against modeled services.

## Lessons from the α1 II port

| Symptom | What changed | How to check it |
| --- | --- | --- |
| An AP shell worked while application startup failed | [Preparation](../vm/prepare.py) builds the configured volumes, an empty Bluetooth configuration and virtual updater records. Only the AP RAM settings receive a synthetic power-on event. | Check the read-only mount and guest hashes first. Keep the settings volume and CP settings at their factory values. |
| Settings map B exceeded the α7 IV fixture stride | Use the BK4 header lengths rounded up to 4 KiB. The 4.00 stride was `0x17f000`. | Confirm both copies fit. Use factory defaults selected by `MainDest.txt`. |
| The paired machines stopped during transfer | [PCIe changes](../vm/pcie-copy.patch) handle the inline copy command and additional mapped RAM. The bridge allows a longer exchange at each clock boundary. | One 1 MiB transfer took 257 request/response pairs. Retain synchronized clocks, then check the bridge log. |
| The first screen was visible while startup kept waiting | The [session generator](../tools/session-scripts.sh) accepts the language screen as well as shooting mode. | Verify a nonblack frame and a named screen. Check the controller thread separately. |
| A failed start could leave QEMU running | The [cleanup patch](../vm/session-cleanup.patch) gives the AP and CP launcher trees distinct process groups and cleans them up on partial startup, failure or stop. | The tests use local dummy processes, including an unrelated sentinel. A reused session survives a failed readiness wait. |

The VM uses disk snapshots and disables guest networking by default. Generated wrappers and patched QEMU sources live under the upstream checkout. Session directories are fresh for each new boot. If sockets fail to bind, check that the host permits local Unix sockets and that the complete monitor path fits Linux's limit. Inspect the private supervisor log, bridge log and both `qemu.out` files before changing guest behavior.

## Dictionary startup

[COMPUTED] In the original 4.00 experiments both the stock and local R6-derived dictionaries produced 17 records in a 640-byte load request. The dictionary was 40,047,760 bytes. Graph 7 occupied 1,808,960 bytes. The local replacement used 1,620,288 bytes followed by 188,672 zeros. The graph 8 span was unchanged. The application returned ten dictionary IDs after a matched completion. IDs and graph records are different lists.

1. [Window emulation](../vm/adam-window.patch) records the application, archive and parameter transfers and the CP command. [Synthetic polling](../vm/adam.status) supplies boot readiness.
2. [Offline replay](../vm/native_adam.py) rebuilds the request, checks hashes and runs the original loader in Unicorn. At the graph creation boundary a separate host process imports each graph and creates an OpenVX node. Success here does not establish simultaneous device memory capacity.
3. The [completion device](../vm/adam-completion.patch) compares live hashes and commands with the local reply fixture. It withholds a mismatched reply. The interrupt mapping and 1 ms virtual delay are modeling choices.
4. [Power replay](../vm/adam_power.py) uses parameters reconstructed from backup records. The CP takes a second interrupt after the modeled PowerDown completion. The standalone replay supplies a GPIO 3.0 pulse. The paired device waits for the guest to pulse P9.11, then uses the recorded wake status and raises P17.0.

The [observer](../vm/observe.c) reads guest execution and memory. The device models supply responses. A successful report establishes the specific handshake checked by the probes. It does not show that the paired application ran a graph on a camera NPU.

## Where preview stops

[COMPUTED] In the original movie P experiments the [AF inputs](../vm/af-keys.patch) reached the CP on interrupt IDs 294 and 301. The [clock model](../vm/frame-clock.patch) used the guest's programmed phase. Bit 0 of the event mask enables interrupt 48, bit 1 routes DummyCamOutV and bit 2 optionally routes CamOutV. Mask 3 released the observed VD_CamOut waits. These events supply timing only.

[COMPUTED] The [empty mount](../vm/front-lens.patch) sent a powered-off status through the Front interface and interrupt 304. This advanced exposure from `0x320` through `0x324` to `0x326`. The [IDT preload](../vm/idt.py) used the settings address and loaded the local table at CP address `0x09139000`. The CP accepted version `0x003d` and the camera channel reported `0x107`.

[COMPUTED] At step 39 of 40, wait mask `0x897f` selected nine channels. Eight matched. Exposure on channel 2 still reported `0x326` for request `0x307`. Both OPD result buffers had zero metadata and status `0x08`. The sequence and validity bytes remained zero. Neither frame input nor bird-eye submission appeared in the observed interval.

[COMPUTED] The [stock frame-feed experiment](frame-feed.md#dfs-readiness-check) confirmed ongoing source ticks in Movie P. With the original clock controller the capture task returned early in DFS state 1. [Modeling clock readback](frame-feed.md#clock-readback) allowed the stock guest to send command 4, store state 2 and proceed to FDT and IDT updates. Use `--require-dfs` to check this path and `--require-opd-job` for a subsequent measurement. Each check applies only to its own stage. The camera-step enable belongs to an adjustment path and is insufficient evidence of preview readiness.

[COMPUTED] The [CamCore model](frame-feed.md#camcore-frame-events) now allows the same guest to finish the transition. The [PRC0 experiment](frame-feed.md#native-frame-queue) reaches the native frame queue. With the wake model and [SSI0](../vm/adam_ssi.h) enabled, the guest copies a frame and sends its [first segmentation list](frame-feed.md#first-adam-command). By default the driver times out after launching that job. An [opt-in replay](frame-feed.md#replay-the-first-frame) checks mask publication and scene score delivery inside the CP. After a second wake the driver submits a 14-operation list. The [isolated replay](recognition.md#second-frame-and-peak-processing) reaches the JNP request after graph 18.

## Adapting this to another body

Re-derive partition sizes, settings layout and transfer windows before enabling application checks. Record the firmware hashes and locate the relevant routines for the new revision before rebuilding the probes. Treat every table address, GPIO route and clock phase as model-specific until observed. A matching menu alone provides little evidence about sensor or AF behavior.
