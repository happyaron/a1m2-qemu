#!/usr/bin/env python3
"""Replay the 4.00 Adam network-load handler with real captured CP records."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import pack, unpack
import subprocess
import tempfile

if __package__:
    from . import native_xhd as cp
    from .prepare import CUSTOM_USR, DEV, EMU, NAB, ROOT
else:
    import native_xhd as cp
    from prepare import CUSTOM_USR, DEV, EMU, NAB, ROOT

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR, UC_PROT_READ, UC_PROT_EXEC
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_R0
from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R5

SDK = Path(os.environ.get("TIM_VX_SDK", ROOT / "references/TIM-VX/prebuilt-sdk/x86_64_linux")).resolve()
APP = DEV / "nflasha3_unpacked/adam_app.bin"
APP_SHA256 = "828e5deaab5f272303c4e2bbea0b086511e7eb11679063874bf816df625bca4f"
ENTRY = 0x0FE21E7C
COMMAND = 0x0FE00000
COMPLETE_ENTRY = 0x0FE1FAF8
TRACE_EVENT = 0x0FE1E580
GPIO_READ = 0x0FE48E24
GPIO_WRITE = 0x0FE48E78
NB_BASE = 0x17800000
REQUEST = 0x16DFE000
REPLY = REQUEST + 0x280
MANAGER = 0x20000000
IMPORT = MANAGER + 0x800
END = MANAGER + 0x900


def reconstruct(trace):
    request, = trace["requests"]
    command = trace["commands"][0]
    if command != [5, REQUEST, 0x280, 0] or request["operation"] or int(request["reply"], 16) != REPLY:
        raise ValueError("Expected an Adam boot load command")
    graphs = request["graphs"]
    if len(graphs) != request["count"] or len(graphs) != 17:
        raise ValueError("Expected 17 CP graph records")
    raw = pack("<3I", request["operation"], REPLY, len(graphs))
    for g in graphs:
        raw += pack("<5I", g["id"], g["address"], g["size"], g["flags"], g["extra"])
    raw = raw.ljust(0x280, b"\0")
    if sha256(raw).hexdigest() != request["sha256"]:
        raise ValueError("Reconstructed request differs from Adam memory")
    return raw


def load_app():
    app = APP.read_bytes()[32:]
    if sha256(app).hexdigest() != APP_SHA256:
        raise ValueError("Adam image differs from ILCE-1M2 4.00")
    return app


def capture_inputs(trace, work):
    if trace["firmware"]["cpapp-b.bin"] != cp.CP_SHA256 or not trace["archive_matched"]:
        raise ValueError("Expected a matching 4.00 CP transfer")
    app = load_app()
    usr = CUSTOM_USR if trace["input"].get("custom") else DEV / "nflasha15"
    subprocess.run(["/usr/sbin/debugfs", "-R", f"dump {NAB} default.nab", usr],
                   cwd=work, check=True, stderr=subprocess.PIPE)
    nab = (work / "default.nab").read_bytes()
    for region, data in (("app", app), ("nb", nab)):
        if dict(region=region, bytes=len(data), sha256=sha256(data).hexdigest()) not in trace["transfers"]:
            raise ValueError(f"Local image does not match Adam transfer for {region}")
    return app, nab


def build_importer(work):
    program = work / "import_nb"
    subprocess.run(["gcc", "-O2", "-Wall", "-Werror", "-I", SDK / "include", "-L", SDK / "lib",
                    f"-Wl,-rpath-link,{SDK}/lib", ROOT / "vm/import_nb.c", "-lOpenVX", "-o", program],
                   check=True)
    return program


def translate_result(reply):
    """Execute the CP's status mapping alone, after its transport/lock operations."""
    fixture = cp.Fixture(cp.CP_IMAGE.read_bytes())
    fixture.cpu.mem_write(cp.BLOCK, reply)
    return fixture.run(0x1576B4, 0x1576DE, registers=((UC_ARM_REG_R5, cp.BLOCK),))


def adam_cpu(app):
    cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    cpu.mem_map(COMMAND, 0x100000)
    cpu.mem_write(0x0FE10000, app)
    cpu.mem_protect(0x0FE10000, 0x84000, UC_PROT_READ | UC_PROT_EXEC)
    cpu.mem_map(MANAGER, 0x10000)
    cpu.reg_write(UC_ARM_REG_SP, MANAGER + 0xFF00)
    cpu.reg_write(UC_ARM_REG_LR, END)
    cpu.reg_write(UC_ARM_REG_R0, MANAGER)
    return cpu


def capture_cache_calls(cpu):
    calls = []

    def cache_service(arm, interrupt, _):
        # The isolated memory is coherent. The SVC still supplies its arguments.
        if interrupt != 2 or arm.reg_read(UC_ARM_REG_PC) != 0x0FE521D8:
            raise RuntimeError("Unexpected Adam supervisor call")
        args = arm.reg_read(UC_ARM_REG_R0)
        calls.append(unpack("<4I", arm.mem_read(args, 16)))
        arm.reg_write(UC_ARM_REG_R0, 0)

    cpu.hook_add(UC_HOOK_INTR, cache_service)
    return calls


def complete(command, handler_return, gpio_level=0):
    """Execute Adam's command 5 event completion with a mock GPIO pin."""
    if command[0] != 5:
        raise ValueError("Expected Adam load command 5")
    cpu = adam_cpu(load_app())
    cpu.mem_write(COMMAND, pack("<4I", *command))
    cpu.mem_write(MANAGER, pack("<I", COMMAND))
    event_address = MANAGER + 0x100
    event = bytearray(0x20)
    # The dispatcher translates command 5 to event type 9 at 0xFE1F864.
    # The worker represents an out-of-range handler return as 4 at 0xFE1F614.
    event[0] = 9
    event[0x1C] = min(handler_return, 4)
    cpu.mem_write(event_address, bytes(event))
    cpu.reg_write(UC_ARM_REG_R1, event_address)
    cache_calls = capture_cache_calls(cpu)
    level = gpio_level

    def service(arm, address, _size, _data):
        nonlocal level
        if address != TRACE_EVENT:
            port = arm.reg_read(UC_ARM_REG_R0)
            pin = arm.reg_read(UC_ARM_REG_R1)
            arg = arm.reg_read(UC_ARM_REG_R2)
            if (port, pin) != (3, 7):
                raise RuntimeError("Unexpected Adam completion GPIO")
            if address == GPIO_READ:
                arm.mem_write(arg, pack("<I", level))
            else:
                if cache_calls != [(COMMAND, 16, 1, 2)]:
                    raise RuntimeError("Adam signaled before cleaning the command buffer")
                level = arg
        arm.reg_write(UC_ARM_REG_R0, 0)
        arm.reg_write(UC_ARM_REG_PC, arm.reg_read(UC_ARM_REG_LR))

    for address in (TRACE_EVENT, GPIO_READ, GPIO_WRITE):
        cpu.hook_add(UC_HOOK_CODE, service, begin=address, end=address)
    cpu.emu_start(COMPLETE_ENTRY, END, count=1000)
    if cpu.reg_read(UC_ARM_REG_PC) != END or level != (gpio_level ^ 1):
        raise RuntimeError("Adam did not complete the load command and toggle GPIO 3.7")
    return {
        "command_words": list(unpack("<4I", cpu.mem_read(COMMAND, 16))),
        "gpio": {"port": 3, "pin": 7, "toggle": True, "level": level},
        "cache_calls": [list(call) for call in cache_calls],
    }


def replay(trace, work):
    raw = reconstruct(trace)
    app, nab = capture_inputs(trace, work)
    program = build_importer(work)
    env = dict(os.environ, LD_LIBRARY_PATH=str(SDK / "lib"), VIVANTE_SDK_DIR=str(SDK),
               VSIMULATOR_CONFIG="VIP9000NANODI_PID0XD4")
    cpu = adam_cpu(app)
    cpu.mem_map(NB_BASE, 0x2800000, UC_PROT_READ)
    cpu.mem_write(NB_BASE, nab)
    cpu.mem_map(REQUEST, 0x1000)
    cpu.mem_write(REQUEST, raw)
    cpu.mem_write(REPLY, b"\xa5" * 16)
    # The private manager supplies only the virtual call at slot +0x40.
    cpu.mem_write(MANAGER + 4, pack("<I", MANAGER + 0x100))
    cpu.mem_write(MANAGER + 0x100, pack("<I", MANAGER + 0x200))
    cpu.mem_write(MANAGER + 0x240, pack("<I", IMPORT))
    cpu.reg_write(UC_ARM_REG_R1, REQUEST)
    cpu.reg_write(UC_ARM_REG_R2, len(raw))
    cache_ops = capture_cache_calls(cpu)
    created = []
    pc = ENTRY
    for g in trace["requests"][0]["graphs"]:
        cpu.emu_start(pc, IMPORT, count=10000)
        if cpu.reg_read(UC_ARM_REG_PC) != IMPORT or cpu.reg_read(UC_ARM_REG_LR) != 0x0FE21B94:
            raise RuntimeError("Adam did not reach the CreateNetwork virtual call")
        slot, addr, size = (cpu.reg_read(reg) for reg in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        if (slot, addr, size) != (g["id"], g["address"], g["size"]):
            raise ValueError("Native CreateNetwork arguments differ from CP request")
        data = bytes(cpu.mem_read(addr, size))
        if sha256(data).hexdigest() != g["sha256"]:
            raise ValueError(f"Adam graph {slot} differs from CP transfer")
        (work / "selected.nb").write_bytes(data)
        result = subprocess.run([program, "selected.nb"], cwd=work, env=env,
                                stdout=subprocess.PIPE, timeout=60, check=True)
        created.append(slot)
        cpu.reg_write(UC_ARM_REG_R0, result.returncode)
        pc = cpu.reg_read(UC_ARM_REG_LR)
    cpu.emu_start(pc, END, count=10000)
    if cpu.reg_read(UC_ARM_REG_PC) != END:
        raise RuntimeError("Adam did not return to caller")
    reply = bytes(cpu.mem_read(REPLY, 16))
    handler_return = cpu.reg_read(UC_ARM_REG_R0)
    command = trace["commands"][0]
    return dict(backend="isolated ARM handler and per-graph host OpenVX 6.4.15 import and node creation",
                adam_sha256=APP_SHA256, request_sha256=sha256(raw).hexdigest(),
                nab_sha256=sha256(nab).hexdigest(), imported=created, cache_calls=cache_ops,
                handler_return=handler_return,
                result_words=unpack("<4I", reply), result_prefill="0xa5",
                isolated_cp_status=translate_result(reply),
                completion=complete(command, handler_return))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=EMU / "inputs") as directory:
        print(json.dumps(replay(json.loads(args.report.read_text()), Path(directory)), indent=2))
