# Sony α1 II under QEMU

A Linux lab for the ILCE-1M2 4.00 application processor (AP) and camera processor (CP). Boot a disposable camera, inspect the UI, trace dictionary registration and replay bird detection on your own images. The repository contains source code, emulator patches, tests and research notes. Bring your own unpacked firmware.

**Bird recognition** — Stock 4.00 in the [paired VM](docs/frame-feed.md#run-the-bird-worker) published a left eye at (372, 157) and (432, 157) when the image moved 60 pixels right. A 30-pixel left shift failed the second validity check. The CP requested slot 7 alone and later slots 7 then 8 in a combined list. These [controlled tests](docs/recognition.md#bird-mode-in-the-paired-camera) use a photograph, precomputed segmentation and scene replies, host simulation of unchanged networks and modeled image and peak hardware. Sustained tracking, lens focus, physical NPU selection and speed remain unverified.

| Goal | Start here |
| --- | --- |
| Run the bird-eye test on a photograph and verify the CP result | [Bird-eye recipe](docs/bird-eye.md) |
| Check the native paired-line destination and SaipDnb completion | [SAIP probes](docs/saip.md) |
| Understand the architecture and current stall | [Bring-up notes](docs/bring-up.md) |
| Investigate native sensor delivery | [Frame feed](docs/frame-feed.md) |
| Boot stock 4.00 and verify the guest dictionary | [Quick start](#quick-start) |
| Test a separately prepared partition | [Custom profile](#custom-profile) |
| Trace boot, replay Adam commands or inspect live CP state | [Recognition experiments](docs/recognition.md) |
| Run an image through the guest and the host simulator | [RGB replay](docs/rgb.md) |
| Check source provenance and exact dependency revisions | [Notices](NOTICE.md) |

## Quick start

Run commands from the repository root. Use a short path without spaces or commas. The upstream runners use Unix sockets and comma-separated QEMU options. An x86-64 Linux host is needed for the optional simulator. The AP uses 8 GiB of guest memory and each profile creates a sparse 2 GiB disk. Use a local filesystem with space for the build, inputs and logs. Run as an ordinary user in an isolated environment with trusted inputs.

### 1. Test the source and build the emulator

The offline tests use Python 3.11 or newer and a C compiler. Session tests also need the pinned upstream checkout and run after bootstrap. No firmware is needed for this step.

```sh
python3 -B -m unittest discover -s tests
tools/bootstrap.sh
python3 -B -m unittest discover -s tests
JOBS=4 vm/build.sh
python3 -B -m unittest discover -s tests -p test_frame_device.py
python3 -B -m unittest discover -s tests -p test_prc_device.py
```

Bootstrap uses Git with sparse checkout support, curl, sha256sum and standard shell tools. It fetches the pinned [source dependencies](NOTICE.md) into ignored `references/` and verifies the QEMU archive. It does not fetch firmware or install the optional SDKs.

The build uses Bash, a C/C++ toolchain, GNU Make, Python with venv support, Ninja, pkg-config, GLib, zlib, Pixman, libfdt, dtc, flex, bison, patch, shasum and xz. Example Debian packages for the build and disk tools are listed below.

```sh
sudo apt install build-essential git curl ca-certificates xz-utils patch libdigest-sha-perl \
  python3 python3-venv ninja-build pkg-config libglib2.0-dev libpixman-1-dev \
  zlib1g-dev libfdt-dev device-tree-compiler flex bison e2fsprogs dosfstools mtools
```

The build installs the upstream machine definitions into QEMU, applies the α1 II patches and creates private session wrappers. The upstream checkout stays unchanged. If the build is interrupted while applying core patches, start with a fresh QEMU source tree and keep the verified archive.

### 2. Supply a local firmware tree

Set `A1M2_FIRMWARE` to the **absolute path** of the unpacked 4.00 root, or use the ignored `private/firmware/` directory. Keep this variable set for all commands. Extraction and camera access are outside this project. The scripts never need a connected camera or a personal flash backup.

```sh
export A1M2_FIRMWARE=/absolute/path/to/firmware.tar_unpacked
python3 -B vm/prepare.py --diagnostic
vm/run.sh
```

The expected tree includes the following. Keep the original names and retain the partition images alongside extracted subdirectories.

```text
0110_backup/MainDest.txt      plus the factory settings it selects
0300_partconf/partinf.conf
0700_part_image/dev/
  nflasha3  nflasha5  nflasha7  nflasha8  nflasha15
  nflasha3_unpacked/          initrd.img, vmlinux.bin, av-cam.bin, bonobo.bin
  nflasha8_unpacked/          cpapp-b.bin, MIS.bin, DmmCfg.bin, loader_spi.bin, tomco.txt
0800_appli/setting/            kemco.txt, cxd90057.dtb and supplied settings
0800_appli/                    other supplied volume directories
```

The diagnostic boots only the AP, waits for the guest prompt, checks a read-only `/usr` mount and compares the guest dictionary and graph 7 SHA-256 values with the prepared inputs. It shuts down automatically. For an interactive UART use `vm/run.sh --shell`. Exit QEMU with Ctrl-A then X.

### 3. Run both processors

```sh
python3 -B vm/prepare.py
vm/session.sh status
vm/session.sh start
vm/session.sh shot
vm/run.sh --paired
vm/session.sh stop
```

On a fresh disk the first screen is usually the language selector. Allow several minutes. Between start and stop, use `vm/session.sh key OK`, `vm/session.sh screens` or `vm/session.sh gsh "ps"` as needed. Inspect the new screenshot after each change. Reuse the session while exploring. Stop the matching session before rebuilding inputs. The paired check verifies the dictionary bytes, the loaded library and the controller thread. [Check registration separately](docs/recognition.md).

## Custom profile

Supply an existing 4.00-compatible ext2 partition with the same layout. The rest of the VM still comes from the stock tree. Use `--custom` consistently as the first option on preparation, session and run commands. Omitting it selects the separate stock inputs.

```sh
export A1M2_USR=/absolute/path/to/your/usr.img
python3 -B vm/prepare.py --custom --diagnostic
vm/run.sh --custom
python3 -B vm/prepare.py --custom
vm/session.sh --custom start
vm/run.sh --custom --paired
vm/session.sh --custom stop
```

The alternate default location is `private/usr.img`. A known R6-derived slot 7 is recognized by its digest and zero padding. Other variants are measured across the whole slot. The optional RGB client supports the two known layouts only. No replacement image, graph, firmware modification tool or flashing procedure is included.

## Keeping local data private

Every prepared image, generated plugin, session log, screenshot and trace is private. The plugin contains instruction signatures derived from local firmware. A run directory can include copied graph data, settings and photos. Keep `private/`, `references/`, `runs/`, `.tmp/` and environments out of Git. Never distribute a copy of a working lab directory.

The ignore rules allow only selected source paths. Run the following before sharing any revision. The guard reads the Git index and flags unexpected paths, links, binary data, long encoded payloads and common private identifiers. It is a heuristic. Review the diff and any earlier history separately.

```sh
python3 -B tools/check_source.py
git diff --cached --check
git diff --cached
```

For a local source archive of the reviewed index, use `git archive --format=tar.gz --prefix=a1m2-qemu/ -o ../a1m2-qemu-source.tar.gz "$(git write-tree)"`. See [licensing and attribution](NOTICE.md) before distribution.

## License

The original code, patches and documentation in this project are licensed under the [GNU General Public License](LICENSE), version 3 or, at your option, any later version (`GPL-3.0-or-later`). See [NOTICE.md](NOTICE.md#licensing) for upstream material.
