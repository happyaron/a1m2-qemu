# Optional RGB diagnostic replay

This offline diagnostic sends user-supplied photos or decoded video frames through the guest RGB client. The guest exports slots 8 and 7 from its installed dictionary, prepares the tensors, decodes proposals and draws annotations. The host verifies the exported graph hashes and raster bytes, then executes the compiled graphs with an external Vivante OpenVX simulator. No images, models, firmware or SDK files are distributed here.

Install NumPy and Pillow in your Python environment. Video input also needs FFmpeg. The host helper needs a C compiler and a user-supplied TIM-VX checkout containing its NBG parser and the x86-64 SDK. `TIM_VX_SDK` defaults to `references/TIM-VX/prebuilt-sdk/x86_64_linux` under this repository. Set it to the corresponding directory in your external checkout if needed. The parser is compiled from that checkout. **Graph execution uses a separate 6.4.8 SDK.** Point `TIM_VX_RGB_SDK` at its `prebuilt-sdk/x86_64_linux` directory or place the external checkout in `references/TIM-VX-6.4.8`. The [dependency notes](../NOTICE.md) give both revisions. In our stock diagnostic the 6.4.15 runtime crashed while running slot 8. It is used for the 17 boot imports only.

Prepare the diagnostic sensor inputs using your external firmware inputs and the guest compiler selected by `AARCH64_CC`. Then replay your own photo from the repository root.

```sh
python3 -B vm/prepare.py --sensor --diagnostic
vm/sensor.sh --image /path/to/photo.jpg --output runs/my-rgb
vm/sensor.sh --video /path/to/clip.mkv --frames 2 --output runs/my-video
```

The default uses `inputs/1m2-stock-diag-sensor`. Add `--custom` to both preparation and replay commands to use `inputs/1m2-diag-sensor`. Each output directory must be new. Omitting `--output` creates a directory under `references/a7iv-qemu/runs`. Outputs include PNG annotations, guest and QEMU logs, and `results.json` with graph, tensor and output hashes. Inputs are padded to 640 × 480. Graph execution can take several minutes per frame.

A running paired sensor session can display the returned frame through the RGB plane. Prepare the paired inputs without `--diagnostic`, start the session, finish the camera setup if needed, and use the following commands.

```sh
python3 -B vm/prepare.py --sensor
vm/session.sh --sensor start
vm/sensor.sh --paired --image /path/to/photo.jpg
vm/session.sh --sensor shot
vm/sensor.sh --paired --clear
vm/session.sh --sensor stop
```

For custom inputs, use `--custom` consistently on all commands, before `--sensor` for session commands. Clearing removes the displayed replay frame. The diagnostic always requests bird proposals independently of the camera menu setting.

The detector decoder uses provisional anchors, a 0.85 class threshold, a 0.35 overlap threshold and at most eight proposals. The three eye markers are raw heatmap maxima. Their channel semantics and autofocus acceptance are unverified. This diagnostic bypasses the physical sensor, ISP, native inference dispatch, tracking and lens control. It cannot establish physical camera accuracy or frame rate.

## Check the native eye scheduler offline

Use a stock paired preparation for the factory tuning records and install Unicorn as described in [recognition experiments](recognition.md). Supply a successful registration report from the same profile, a diagnostic replay of still images and the directory containing the original photos. At least one photo must have produced a proposal. The diagnostic guest compiler used in the lab was `aarch64-none-elf-gcc`. It links against the user-supplied `nflasha7_unpacked/lib/` copies of `libm-2.25.so`, `libc-2.25.so` and `ld-2.25.so`.

```sh
python3 -B vm/verify_eye.py private/registered.json runs/my-rgb/results.json /path/to/photos \
  > private/eye.json
```

The verifier recreates the RGB crops, checks the input hashes, reconstructs the graph span sent to Adam and runs the isolated CP job, ARM scheduler and result reader. The host OpenVX backend supplies inference and a modeled peak finder supplies the JNP result. Each output and heatmap must agree with the guest replay. This checks a selected path on recorded images. Live frame delivery remains unresolved.
