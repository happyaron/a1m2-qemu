# Provenance and distribution

This is an independent research project. The scripts adapt a public emulator to the α1 II. They do not include a camera firmware distribution, SDK, executable emulator, models, input photos or captures.

## External projects

| Project | Revision used | Role |
| --- | --- | --- |
| [Max-Sum/a7iv-qemu](https://github.com/Max-Sum/a7iv-qemu/tree/f6f5284cf277fa73834af9d7e7a2889768a7b671) | `f6f5284cf277fa73834af9d7e7a2889768a7b671` | A7 IV machines, upstream α6700 code, boot scripts and session manager |
| [AlphaPrism-dev/prism-research](https://github.com/AlphaPrism-dev/prism-research/tree/c9acb6dba70f9a00f52b0cf6ec4bd41a276883f4) | `c9acb6dba70f9a00f52b0cf6ec4bd41a276883f4` | AP/CP bridge, clock synchronization and settings readers |
| [QEMU](https://download.qemu.org/qemu-11.1.4.tar.xz) | 11.1.4, SHA-256 `2ec793f6eb71425797906837e05f7539df2ba580810d5bcfcbb06f2dc9b07458` | AArch64 system emulation and plugin API |
| [HeMu32/Sony_Camera_Detection_Models](https://github.com/HeMu32/Sony_Camera_Detection_Models) | α1 II graph layout and dispatch notes | Reference for slot boundaries, selectors and bindings |
| [Unicorn](https://github.com/unicorn-engine/unicorn) | 2.1.4 | Isolated ARM and Thumb replay |
| [VeriSilicon/TIM-VX](https://github.com/VeriSilicon/TIM-VX/tree/702715d714277376d7ff466b7b72833ff57564c1) | `702715d714277376d7ff466b7b72833ff57564c1` | Optional 6.4.15 OpenVX imports and NBG parser source |
| [VeriSilicon/TIM-VX](https://github.com/VeriSilicon/TIM-VX/tree/ec77be3a312f2e5cf3ba50d788bd78cfc9827fb8) | `ec77be3a312f2e5cf3ba50d788bd78cfc9827fb8` | Optional 6.4.8 x86-64 RGB execution |
| [VeriSilicon/TIM-VX](https://github.com/VeriSilicon/TIM-VX/tree/6e38e64a1a1d359803fe4a49225c7e20dea06093) | `6e38e64a1a1d359803fe4a49225c7e20dea06093` | Optional 6.4.14 x86-64 execution of stock slots 4, 5, 7, 8 and 18 |

## Licensing

The original contributions to a1m2-qemu are free software. You may redistribute and modify them under the terms of the [GNU General Public License](LICENSE) as published by the Free Software Foundation, either version 3 of the License or, at your option, any later version (`GPL-3.0-or-later`).

This project is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY, including the implied warranties of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the license for details.

### Upstream material

The patch files include context from upstream code. The [GPL version 2 text](licenses/GPL-2.0.txt) is reproduced from the pinned a7iv-qemu checkout for those upstream portions. See the individual upstream source headers and license notices. External projects and user-supplied inputs retain their own terms.
