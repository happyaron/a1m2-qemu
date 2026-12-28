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
