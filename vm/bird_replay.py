#!/usr/bin/env python3
"""Execute the CP's Bird XED list on demand or prepare both frame-bank replies."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import pack_into
import tempfile

if __package__:
    from . import bird_host, bird_list, native_bird, native_sema, sema_frame, sema_host
else:
    import bird_host
    import bird_list
    import native_bird
    import native_sema
    import sema_frame
    import sema_host


def run_list(data, params, frame, graph, execute, stem):
    info = bird_list.decode(data, params)
    source = info["source"]
    magic = f'BIRDXED{len(info["graph_ids"])}'.encode("ascii")
    result, report = native_bird.replay(data, params, graph=graph, frame=frame, execute=execute)
    return save_reply(stem, data, params, frame, graph, source, magic, result, report)


def save_reply(stem, data, params, frame, graph, source, magic, result, report):
    packet = sha256(data + params).digest()
    report.update(source=source, packet_sha256=packet.hex())
    stem.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    native_sema.write_reply(stem.with_suffix(".reply"), magic, packet, sha256(graph).digest(),
                            report["command"], report["ack"], sha256(frame).digest(), result)
    return report


def render(directory, trace, feed, output, execute):
    """Relocate only the source pointers. The device checks the full packet."""
    info = bird_list.verify_capture(trace, directory)
    data, parameters = ((directory / name).read_bytes() for name in info["files"])
    frame = sema_frame.find_frame(feed, info["frame_sha256"])
    graph, _ = native_sema.stock_graph(trace, 7)
    cache = {}

    def inference(image):
        if image not in cache:
            cache[image] = execute(graph, image)
        return cache[image]

    for source in (0x13000000, 0x13258000):
        params = bytearray(parameters)
        for i in range(len(info["graph_ids"])):
            pack_into("<I", params, i * 0xa8 + 0x64, source)
        yield run_list(data, bytes(params), frame, graph, inference, output / f"xed-{source:08x}")


def request(directory, execute):
    """The virtual device supplies a fixed-size request in its own trace directory."""
    packet = (directory / "request.bin").read_bytes()
    boundary = len(packet) - sema_frame.LEVEL0_BYTES
    data, params, frame = packet[:native_bird.LIST_BYTES], packet[native_bird.LIST_BYTES:boundary], packet[boundary:]
    nab = bird_host.DEV / "nflasha15_unpacked" / bird_host.NAB.lstrip("/")
    graph = bird_host.stock_graph(nab, 7)
    if len(params) == 0x2b60:
        if __package__:
            from . import native_mixed
        else:
            import native_mixed
        graphs = {7: graph, 8: bird_host.stock_graph(nab, 8)}
        result, report = native_mixed.replay(
            data, params, graphs=graphs, frame=frame,
            execute=lambda slot, image: execute(graphs[slot], image))
        count = (int.from_bytes(data[:4], "little") - 4) // 2
        source = hex(int.from_bytes(params[0x64:0x68], "little"))
        return save_reply(directory / "result", data, params, frame, graph + graphs[8], source,
                          f"BIRDMIX{count}".encode("ascii"), result, report)
    return run_list(data, params, frame, graph, lambda image: execute(graph, image), directory / "result")


def infer(exe, graph, image, cache):
    """Share only byte-identical graph inputs within the same paired run."""
    slot = 7 if len(graph) == bird_host.SLOTS[7]["size"] else 8
    digest = sha256(image).hexdigest()
    if cache:
        target = cache / f"slot{slot}-{sha256(graph).hexdigest()}-{digest}"
        if target.is_dir():
            print(f"slot {slot} input={digest} cached", flush=True)
            return bird_host.read_outputs(target, slot)
    tensors, warnings = bird_host.execute(exe, slot, graph, image)
    print(f"slot {slot} input={digest} SRAM overlap warnings={warnings}", flush=True)
    if cache:
        cache.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as stage:
            bird_host.save_outputs(Path(stage), slot, tensors)
            Path(stage).rename(target)
    return tensors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--request", type=Path, help="Device directory containing request.bin")
    mode.add_argument("--capture", type=Path, nargs=3, metavar=("REPORT", "FEED", "OUTPUT"),
                      help="Observe report beside its DMA files, RGB24 feed and private output directory")
    args = parser.parse_args()
    output = args.request or args.capture[2]
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as work:
        exe = sema_host.build_simulator(Path(work))

        def run(graph, image):
            return infer(exe, graph, image, output.parent / "tensors" if args.request else None)

        if args.request:
            request(output, run)
        else:
            path, feed, _ = args.capture
            for report in render(path.parent, json.loads(path.read_text()), feed, output, run):
                print(f'{report["source"]} result={report["result_sha256"]}')


if __name__ == "__main__":
    main()
