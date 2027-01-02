"""Passive CP evidence for the 4.00 paired-line and SaipDnb path."""
from struct import unpack

CONTROL = 0xf8100084
DESTINATIONS = (0xf8100184, 0xf8105384)


def snapshot(read):
    """Sample the allocation gates and callback pointers in CP RAM."""
    lc = 0x184bf7c
    controller = 0x1627b60
    resources, driver = unpack("<II", read(controller + 4, 2))
    return {"lc_modes": list(unpack("<II", read(lc + 0x74c, 2))),
            "frame_callback": hex(unpack("<I", read(0x19539bc + 0x94, 1))[0]),
            "allocation_callback": hex(unpack("<I", read(0x1852c4c + 4, 1))[0]),
            "resource": hex(resources), "controller_input": hex(driver),
            "job_counter": unpack("<I", read(controller + 0xa4, 1))[0],
            "busy": read(controller + 0x10c, 1)[0],
            "irq6_callback": hex(unpack("<I", read(0x19596e8, 1))[0]),
            "saip_driver": hex(unpack("<I", read(0x1953384, 1))[0])}


def decode(event, regs, words):
    if event == "zpd_install":
        return {"frame_callback": hex(regs[1]), "ready_callback": hex(regs[2]),
                "request_callback": hex(regs[3])}
    if event == "zpd_frame_call":
        return {"callback": hex(regs[2])}
    if event == "zpd_allocate" and len(words) == 5:
        return {"route": words[0], "channel": words[1], "frame_keys": words[3:]}
    if event == "saip_init":
        return {"driver": hex(regs[0])}
    if event == "zpd_destination" and len(words) == 2:
        addr, p = words
        return {"address": hex(addr), "p": hex(p),
                "direct_bank": DESTINATIONS.index(addr) if addr in DESTINATIONS else None}
    if event == "zpd_control" and len(words) == 2:
        addr, control = words
        return {"address": hex(addr), "control": hex(control), "bank": (control >> 3) & 1,
                "enabled": bool(control & 1), "descriptor_hit": bool(control & (1 << 14))}
    if event == "zpd_descriptor" and len(words) == 38:
        return {"address": hex(regs[2] + 0x84), "job": words[30], "u": hex(words[32]),
                "p": hex(words[33]), "size": words[36], "count": words[37]}
    if event in ("zpd_seeded", "zpd_requested", "zpd_seed_ready", "zpd_request_ready",
                 "saip_accepted", "saip_converted") and len(words) == 2:
        return {"object": hex(words[0] - 4), "state": words[1]}
    if event == "saip_build" and len(words) == 23:
        return {"object": hex(regs[1]), "state": words[1], "job": words[2], "p": hex(words[22])}
    if event == "saip_input" and len(words) == 6:
        return {"translated": hex(words[0] | words[1] << 32), "size": words[2],
                "pitch": words[3], "left": words[4], "halfwords": words[5]}
    if event in ("saip_submit", "saip_matched") and len(words) == 1:
        return {"object": hex(words[0]), "job_byte": regs[1]}
    if event == "saip_callback":
        return {"job_byte": regs[1], "status": regs[2]}
    if event == "saip_delivery" and len(words) == 2:
        return {"object": hex(regs[1]), "job_byte": words[0], "status": words[1]}


# A conservative witness for one uninterrupted job. Stop at the first gap
# in sampling rather than associating reused object pointers or job bytes.
PATH = ("zpd_destination", "zpd_descriptor", "zpd_control", "ready", "saip_build",
        "saip_input", "saip_submit", "saip_accepted", "saip_callback", "saip_delivery",
        "saip_matched", "saip_result", "saip_converted")


def witness(rows):
    path = {}
    for event, number, sample in rows:
        if event in ("zpd_seed_ready", "zpd_request_ready"):
            event = "ready"
        if event not in PATH:
            continue
        if number > 64:
            break
        if event == PATH[0]:
            path = {}
        if event != PATH[len(path)] or (sample is None and event != "saip_result"):
            path = {}
            continue
        path[event] = sample
        if len(path) == len(PATH):
            if matches(path):
                return {"descriptor": path["zpd_descriptor"], "bank": path["zpd_control"]["bank"],
                        "object": path["saip_build"]["object"], "input": path["saip_input"]}
            path = {}


def matches(path):
    store = path["zpd_destination"]
    desc = path["zpd_descriptor"]
    arm = path["zpd_control"]
    build = path["saip_build"]
    job = build["job"] & 0x7fffffff
    return (store["address"] == desc["address"] != hex(CONTROL)
            and store["p"] == desc["p"] == build["p"] != "0x0"
            and desc["u"] != "0x0" and desc["size"] == path["saip_input"]["size"] == 0x3900
            and 0 < desc["count"] <= 16 and desc["job"] & 0x7fffffff == job
            and arm["address"] == hex(CONTROL) and arm["enabled"] and arm["descriptor_hit"]
            and store["direct_bank"] in (None, arm["bank"])
            and all(path[k]["object"] == build["object"] for k in
                    ("ready", "saip_submit", "saip_accepted", "saip_delivery",
                     "saip_matched", "saip_converted"))
            and [path[k]["state"] for k in
                 ("ready", "saip_build", "saip_accepted", "saip_converted")] == [3, 3, 4, 5]
            and all(path[k]["job_byte"] == job & 255 for k in
                    ("saip_submit", "saip_callback", "saip_delivery", "saip_matched"))
            and path["saip_callback"]["status"] == path["saip_delivery"]["status"] == 0)
