#!/usr/bin/env python3
"""Build passive QEMU probes pinned to the ILCE-1M2 4.00 CPU images."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from struct import pack, unpack_from
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import adam_list, bird_list, detector_list, saip
    from .adam_params import TRANSFER_SHA256
    from .idt import DIGEST as IDT_DIGEST
    from .prepare import ROOT, EMU, DEV, SLOTS
else:
    import adam_list
    import bird_list
    import detector_list
    import saip
    from adam_params import TRANSFER_SHA256
    from idt import DIGEST as IDT_DIGEST
    from prepare import ROOT, EMU, DEV, SLOTS

LIB = DEV / "nflasha15_unpacked/lib"
QEMU = EMU / "third_party/qemu-11.1.4"
PLUGIN = EMU / "inputs/1m2-observe.so"
# AP ELF offsets in the first, zero-based executable LOAD segment. CP addresses
# are Thumb PCs, with bit zero clear. Optional fields denote a register and the
# number of little-endian words in the message at that register. For r4 or
# r5 with length zero, the extra field is the register value itself.
DICTIONARY = {
    "dic_init": (0x83d4,), "dic_init_command": (0x7a64,),
    "dic_send": (0x7b24, 1, 1), "dic_send_return": (0x7b28,),
    "dic_default_reply": (0x6e58, 0, 14), "dic_list": (0x7358,),
    "dic_resource": (0x73e4,), "dic_state": (0x6d6c,),
}
APP = {
    "ui_open_screen": (0x1d206b8,),
    "ee_ready": (0x31de4d8,), "ee_ready_callback": (0x31de594,),
    "ee_ready_still": (0x3153c88,),
    "ee_still": (0x3069098,), "ee_movie": (0x306b708,),
    "ee_still_params": (0x306af54,), "ee_movie_params": (0x306d228,),
    "ee_params_send": (0x31e310c,), "ee_sequence": (0x312c7b8,),
    "ee_cmd_3003": (0x31f29f0,), "ee_reply_3003": (0x31f29f4,),
    "ee_cmd_3000": (0x31f2b70,), "ee_reply_3000": (0x31f2b74,),
    "ee_packet": (0x31f2a78, 1, 6), "ee_send_result": (0x31e113c,),
    "ee_future": (0x31e11d4,), "ee_future_result": (0x31e11d8,),
    "ee_completion": (0x31dc618,), "ee_lookup": (0x31dc668,),
    "target_ui": (0x2306a40,), "target_ctor": (0x2e364bc,),
    "target_setting": (0x3105680,), "detection_setting": (0x3105580,),
    "target_convert": (0x31cf2dc,), "detection_config": (0x31f1184,),
    "detection_bulk": (0x31e2988,),
    "target_request": (0x31f1264, 0, 2), "target_send": (0x31f12d4, 1, 3),
    "detection_send": (0x31f1180, 1, 5), "bird_settings": (0x31c56f0,),
}
# Count completed word stores, including the effective address and data.
# H+0x84 controls the frame. Only M+0x84 sets the paired-line destination.
CP_STORES = {
    "opd_a_init": (0x8d24c4,),  # Positive control for CP word-store observations
    "zpd_seeded": (0xbdd0ea,), "zpd_requested": (0xbdd2a6,),
    "zpd_destination": (0xbf40ee,), "zpd_control": (0xbf3ce4,),
    "zpd_seed_ready": (0xbdd356,), "zpd_request_ready": (0xbdd3d0,),
    "saip_accepted": (0xbdd432,), "saip_converted": (0xbdd4f6,),
}
CP = {
    **CP_STORES,
    "zpd_init": (0xbe52b2,), "zpd_install": (0xbef74c,),
    "zpd_irq_setup": (0xbf2fee,), "zpd_sequence": (0xbe6e48,),
    "zpd_frame": (0xbef61a,), "zpd_frame_call": (0xbef644,),
    "zpd_allocate": (0xa8b28a, 0, 5), "zpd_gate": (0xa8b2c6,),
    "zpd_object": (0xbdd008,), "zpd_request": (0xbed6f2,),
    "zpd_compare": (0xbdd118,), "zpd_match": (0xbdd124,), "zpd_regions": (0xbdd296,),
    "zpd_prepare": (0xbed780,), "zpd_fetch": (0xbedcc0,),
    "zpd_hit": (0xbedcca,), "zpd_pack": (0xbf3dca,),
    "zpd_descriptor": (0xbf4102, 2, 38), "zpd_arm": (0xbf34d2,),
    "zpd_irq6": (0xbf2efa,), "zpd_callback": (0xbed112,),
    "zpd_worker": (0xbdcdcc,), "zpd_check_seed": (0xbdd2f6,),
    "zpd_check_request": (0xbdd35c,),
    "saip_init": (0x56359c,), "saip_gate": (0xbdd3dc,),
    "saip_busy": (0xbdd3ee,), "saip_build": (0xbdc7d2, 1, 23),
    "saip_input": (0xbdc83a, 1, 6), "saip_submit": (0xbdd424, 4, 0),
    "saip_callback": (0xbdcbf8,), "saip_delivery": (0xbdcf8a, 2, 2),
    "saip_matched": (0xbdd492, 4, 0), "saip_result": (0xbdca5a,),
    "reset_release": (0x152f6a,), "error_pin": (0x152f74,), "ready_pin": (0x152f8a,),
    "boot_error": (0x152fb4,), "ready_timeout": (0x152fd2,), "driver_state": (0x15313e,),
    "cp_start": (0x108000,), "seq_wait": (0x15e286,), "seq_command": (0x15e2aa,),
    "seq_case": (0x15e2e4,), "seq_wait_for_load": (0x15e420,),
    "seq_load_done": (0x15e444,), "seq_reply": (0x15e52e, 1, 14),
    "seq_reply_return": (0x15e532,), "seq_layout": (0x15e914,),
    "driver_boot": (0x1530bc,), "driver_precheck": (0x153148,),
    "driver_config": (0x153192,), "driver_stage1": (0x1531b0,),
    "driver_stage2": (0x1531c2,), "driver_stage3": (0x1531d8,),
    "driver_stage4": (0x15320c,), "driver_stage5": (0x153220,),
    "driver_stage6": (0x153250,), "driver_allocate": (0x153260,),
    "adam_app_request": (0x153274, 1, 6), "adam_app_return": (0x153278,),
    "adam_app_check": (0x153286,), "archive_request": (0x1532ec, 1, 10),
    "archive_return": (0x1532f0,), "nb_load_boot": (0x6876a2,),
    "read_status": (0x152c96, 1, 3), "loader_status": (0x1533d8,),
    "app_status": (0x153714,), "app_online": (0x153752,),
    "archive_wait": (0x15361c,), "archive_check": (0x153620,),
    "archive_parse": (0x153654,), "archive_parse_return": (0x153658,),
    "archive_transfer": (0x1536d4,), "archive_transfer_return": (0x1536d8,),
    "nb_submit": (0x687756,), "nb_submit_return": (0x68775a,),
    "nb_build": (0x156dd8,), "nb_record": (0x689f8a,),
    "nb_request_ready": (0x689e0e,), "nb_prepare_reply": (0x689e7c,),
    "adam_gpio_init": (0x68961c,), "adam_gpio_event": (0x155254, 1, 1),
    "adam_strobe": (0x1552ce,), "adam_gpio_other": (0x1552a6,),
    "ospi_cmd": (0x15557c,), "ospi_done": (0x1553e4,),
    "ospi_ack": (0x1554d2,), "ospi_read_wait": (0x1557e4,),
    "adam_gpio_callback": (0x1549dc,), "adam_gpio_irq": (0x687bf2,),
    "nb_finish": (0x15762c,), "nb_result": (0x157672, 5, 4),
    "nb_register": (0x1576a8,), "nb_translated": (0x1576de,), "nb_ack_decoded": (0x1554d6,),
    "driver_ok": (0x1539e0,), "driver_error": (0x1539c6,),
    "power_down": (0x15cd90,), "power_down_result": (0x68ae62,),
    "power_down_error": (0x15bc14,), "wake_check": (0x15c918,), "wake_driver": (0x153c64,),
    "power_down_latch": (0x15e4a6,), "wake_submit": (0x15c964,), "wake_dispatch": (0x154700,),
    "wake_queued": (0x153c8e,), "wake_pin_low": (0x1552c4,),
    "adam_phase_advance": (0x153df8,), "adam_resource_release": (0x688794,),
    "adam_resource_event": (0x153d4c,), "adam_command_queue": (0x68751e, 0, 28),
    "frame_job": (0x15ca18, 0, 2), "frame_job_result": (0x15ca1c,),
    "frame_job_callback": (0x68ae3a,), "driver_timeout": (0x153e4a,),
    "adam_job_done": (0x153e30, 5, 10), "adam_job_alt": (0x153e8c, 5, 10),
    "adam_list_callback": (0x68ae14,), "adam_list_continue": (0x15b67e, 1, 1),
    "sema_handler": (0x401688, 1, 1), "sema_pointer": (0xa64d68,),
    "sema_geometry": (0xa64d74,), "sema_valid": (0xa64e1a,),
    "adam_list_end": (0x15cc40, 3, 1),
    "adam_spi_cmd": (0x155b04, 1, 7), "adam_spi_result": (0x15597c,),
    "adam_spi_start": (0x1636fc,), "adam_spi_header": (0x163860,),
    "adam_spi_data": (0x16397c,), "adam_spi_status": (0x163d2c,),
    "adam_spi_ready": (0x1642e8,), "adam_spi_dma": (0x68bc98,),
    "adam_spi_timeout": (0x163f24,), "adam_spi_irq": (0x164624,),
    "adam_spi_stage_irq": (0xc8df4c,), "adam_spi_fifo_irq": (0xc8df28,),
    "adam_spi_pin": (0x1638b8,), "adam_spi_payload_return": (0x163bee,),
    "driver_salvage": (0x154822,),
    "driver_failed": (0x153832,), "driver_reply": (0x1539bc, 0, 14),
    "af_on_irq": (0xb76dec,), "af_on_level": (0xb76e08,),
    "shutter_half_irq": (0xb76ca0,), "shutter_half_level": (0xb76cbc,),
    "keypoint_init": (0x889774,), "bed_select": (0x889788,),
    "subject_request": (0x38406c, 0, 3), "subject_apply": (0x38408e,),
    "subject_tuning": (0x2fd4c0,), "subject_profile": (0x2ffd9a,),
    "keypoint_select": (0x2f997c,), "keypoint_gate": (0x2fa6d4,),
    "keypoint_result": (0x2fa8be,), "keypoint_callback": (0x2fbe94,),
    "keypoint_plan": (0x30a30e, 1, 2), "keypoint_route": (0x3132e2,),
    "xed_convert": (0x89d2d6,), "xed_output": (0x89cfba, 1, 50),
    "xed_threshold": (0x89d564,), "xed_gate": (0x89d5c0, 5, 0),
    "xed_publish": (0x89d8e6, 1, 50), "xhd_count": (0x2f823e,),
    "keypoint_pattern": (0x30ea54,),
    "xed_invalidate": (0x89d642,), "xed_peak_bits": (0x89d63a, 1, 1),
    "bird_left_min": (0x30d4fa,), "bird_right_min": (0x30d506,),
    "bird_peak_type": (0x30d518,), "bird_invalid": (0x30d568,),
    "keypoint_admit": (0x2fa766,), "keypoint_submit": (0x15d632, 0, 3),
    "xhd_binding": (0x2f7550, 2, 1), "xed_binding": (0x2f6206, 2, 1),
    "xhd_consume": (0x2f77f4,), "xhd_request": (0x2cabc4,),
    "bed_map1": (0x803a92,), "bed_map2": (0x803a9e,), "bed_submit": (0x80f4f6,),
    "xed_reader": (0x2f6ee4,), "xed_selector": (0x89d99a,), "xed_reject": (0x89d5d2,),
    "iif_config": (0x7ddd0c,), "iif_enable": (0x26f8e0,), "iif_irq": (0x7dbee4,),
    "iif_ack": (0x7dbf00,), "iif_owner": (0x7dde16,), "iif_notify": (0x7dded8,),
    "iif_owner_end": (0x7ddf04,), "iif_end_notify": (0x7ddf34,),
    "sgc_register": (0x2701bc,), "sgc_start": (0x7ddf8e,),
    "sgc_geometry": (0x2702f8,), "sgc_arm": (0x270374,),
    "cam0_irq": (0x26fe18,), "cam1_irq": (0x26fe58,), "clv_irq": (0x26fe98,),
    "cam_layer_irq": (0x7dbf10,),
    "cam_start_register": (0x7d8f62, 1, 5), "cam_end_register": (0x7d923c, 1, 5),
    "cam_start_enable": (0x26fb08,), "cam_end_enable": (0x26fc1e,),
    "cam_start_flags": (0x7d9118,), "cam_end_flags": (0x7d93e2,),
    "cam_start_notify": (0x7d9228,), "cam_end_notify": (0x7d94f2,),
    "cam_v_irq": (0x7fe7fc,), "cam_v_compare_irq": (0x7fe864,),
    "cam_event_callback": (0x7fe66e,),
    "cam_event_target": (0x688ed8,), "cam_vertical": (0x5240ac,),
    "dummy_period": (0xc37f80,), "dummy_cam_out": (0x52487c,), "dummy_signal": (0x524998,),
    "cam_out": (0x5249e4,), "cam_out_stamp": (0x524a1a,),
    "vd_cam_wait": (0x52964c,), "vd_cam_result": (0x529650,),
    "hs_cam_wait": (0x52c30a,), "hs_cam_result": (0x52c30e,),
    "ee_receive": (0x4fd68e,), "ee_decode": (0x4fd6f2, 0, 6),
    "ee_start": (0x4ffe4c,), "ee_change": (0x4ffe6e,),
    "ee_forward": (0x5000a6, 2, 8), "ee_forward_result": (0x4ffd72,),
    "capcon_wait": (0x5005a8,), "capcon_dispatch": (0x5005d4, 1, 8),
    "capcon_handler": (0x4fdaaa, 1, 7),
    "ee_stage": (0x4fc5d0,), "ee_dispatch": (0x4fc604,),
    "ee_stage_done": (0xbb4148,), "ee_complete": (0x4ff688,),
    "dfs_upm_ready": (0x5e6b24,), "dfs_upm_transition": (0xca3766,),
    "dfs_upm_event": (0xca37d6,), "dfs_scu_request": (0xca2cdc,),
    "dfs_scu_start": (0xca2ce2,), "dfs_scu_compare": (0xca3ef4, 4, 0),
    "dfs_scu_poll": (0xca3ffa, 5, 0), "dfs_scu_immediate": (0xca3f00,),
    "dfs_scu_delayed": (0xca402c,), "dfs_notify": (0xca3afc,),
    "dfs_notify_result": (0xca3b86,), "dfs_camera_ready": (0x4fc8c8,),
    "dfs_command": (0x4fc8d6,), "dfs_set_fixed": (0x4fc962,),
    "dfs_state": (0xbb3fc0,), "dfs_check": (0x5143a8,),
    "dfs_early_return": (0x514fb2,), "dfs_continue": (0x5143ae,),
    "ec_prepare": (0x9348d4,), "ec_latch": (0x934e28,),
    "ec_vd1": (0x9349dc,), "ec_vd2": (0x934ab0,), "ec_post": (0x934b96,),
    "ec_hs": (0x934bf4,), "ec_drive": (0x3391f0,),
    "ec_work_queue": (0x934816,), "ec_worker": (0x93483e,), "ec_compute": (0x93493a,),
    "ec_ready_store": (0x358ff8,), "ec_copy": (0x90fcd0,),
    "ec_seq": (0x901432,), "ec_seq_changed": (0x90147e,), "ec_seq_check": (0x90166e,),
    # Distinguish a missing request, a failed acquisition and an inactive IDT.
    "cam_step_request": (0x78ff9e,), "cam_step_acquire": (0x790006,),
    "cam_step_primary": (0x790048,), "cam_step_fallback": (0x790060,),
    "idt_update": (0x533174,), "idt_update_lock": (0x533184,),
    "idt_params_copy": (0x5331aa,), "idt_resource": (0x52a7fc,),
    "idt_sync": (0x5330ec,), "idt_sync_state": (0x53310c,),
    "idt_dispatch": (0x533122,), "opd_process": (0x328a2c,),
    "opd_pre": (0xbc5bf2,), "opd_submit": (0x329682,),
    "opd_start_core1": (0x801a70,), "opd_start_core2": (0x801a7c,),
    "opd_core1_result": (0x8ce55e,), "opd_core2_result": (0x8ce730,),
    "opd_core1_ack": (0x8018de,), "opd_core2_ack": (0x8018f6,),
    "opd_wait_result": (0x3272c6,), "opd_job_result": (0x3296c4,),
    "opd_raw_status": (0x322a0c,),
    "opd_grid_decode": (0x322ace, 0, 99 * 3), "opd_grid_read": (0x366c5e,),
    "opd_output": (0x328c08,), "opd_staging": (0x328c5a,),
    "opd_decode": (0x322978, 2, 1), "opd_status": (0x322ab2,),
    "opd_copy": (0x328f08,), "opd_publish": (0x328f10,),
    "idt_address": (0x32a0ea,), "idt_version": (0x32a202, 0, 1),
    "idt_init": (0x32a0fc,), "resource_get": (0x504f34, 0, 4),
    "idt_get": (0x505864,), "idt_top": (0x505b24,), "idt_activate": (0x505d54,),
    "idt_start": (0x505d7e,), "resource_commit": (0x5055fc, 5, 1),
    "cam_107_check": (0x50a10e,), "cam_107_resource": (0x50a11e,),
    "cam_hold": (0x50a358,), "cam_publish": (0x5284ea,),
    "front_request_irq": (0x798128,), "front_request": (0x79951a,),
    "front_pin": (0x79953c,), "front_async": (0x7997e2,),
    "front_record": (0x7999c6, 1, 2),
    "front_lens_power": (0x799a0c,), "lens_power_rx": (0x454940, 0, 1),
    "lens_power_ready": (0x45499c,), "lens_power_wait": (0x457692,),
    "lens_detach": (0x45593c,), "lens_ready": (0x44c39a,),
    "ec_ready_check": (0x3784bc,), "ec_publish": (0x378dd2,),
    "vd_flag": (0x5296ac,), "vd_step": (0x51e7d8,),
    "vd_work": (0x509f88,), "vd_mode": (0x50a04a,), "vd_sequence": (0x52980a,),
    "capture_wait": (0x529308,), "capture_resource": (0x5293fe,),
    "capture_busy": (0x529458,), "capture_enabled": (0x529474,),
    "capture_inhibit": (0x529484,), "capture_descriptor": (0x5294e0, 0, 13),
    "capture_allocated": (0xbbda8c,), "capture_enqueue": (0xbbda8e,),
    "capture_mode_check": (0x5253a6,), "capture_candidate": (0x52540a,),
    "capture_select": (0x5261c6,), "capture_compare": (0x5262da,),
    "capture_alternate": (0x52682e,), "capture_mode_word": (0x50af1a,),
    "capture_handler": (0xbbeebe,),
    # VD_CAM two-frame callback. Record the decisions leading to the
    # direct and deferred IDT paths separately from the enqueue.
    "vd2_entry": (0x513b64,), "vd2_blocked": (0x513c2a,),
    "vd2_stage": (0x513d60,), "vd2_mode": (0x513ee2,),
    "vd2_countdown": (0x513ef8,), "vd2_prepare": (0x5144f0,),
    "vd2_matching": (0x514508,), "vd2_acquire5": (0x514550,),
    "vd2_acquire2": (0x5145c8,), "vd2_acquire21": (0x51464c,),
    "vd2_retry": (0x513f86,), "vd2_ready": (0x51432c,),
    "vd2_clear_idt": (0x514354,), "vd2_acquire3": (0x514c40,),
    "vd2_configured": (0x514c52,), "vd2_setup": (0x514394,),
    "vd2_idt_enabled": (0x51480a,), "vd2_idt_deferred": (0x51483c,),
    "vd2_idt_direct": (0x514846,),
    "hs_drive": (0x509d50,), "hs_first": (0x509d9a,), "hs_second": (0x509dec,),
    "fdt_update": (0x532d24,), "fdt_gate": (0x532d72,), "fdt_clear": (0x532f44,),
    "fdt_geom": (0x533064,), "fdt_mode": (0x53307c,),
    "seq_face_setup": (0x51e974,), "seq_face_enabled": (0x51e9a2,),
    "seq_face_res1": (0x51ea24,), "seq_face_res2": (0x51ea50,),
    "seq_face_work": (0x51ed0c,),
    "cam_l2_error": (0x532508,),
    "cam_pig_arm": (0x7cd6d0, 2, 5), "cam_pig_irq": (0x264120,),
    "cam_pig_end": (0x263f2c,), "cam_pig_start_enable": (0x7d9f5e,),
    "cam_pig_register": (0x7da02c, 1, 5), "cam_pig_result": (0x7da030,),
    "cam_pig_enable": (0x7da076,), "cam_pig_ack": (0x7dbf3a,),
    "aif_param": (0x26bdd4,), "aif_result": (0x26bdd8,),
    "cam_pig_start_register": (0x7d9f3a, 1, 5),
    "cam_pig_dispatch": (0x26414c,), "cam_l0_callback": (0x7cd8cc,),
    "cam_head_result": (0x531644,), "cam_l0_result": (0x532694,),
    "cam_iif_pre_result": (0x53269e,), "cam_iif_post_result": (0x5326a8,),
    "cam_l0_arm": (0x53270e,), "cam_l0_signal": (0xbc4958,),
    "cam_l0_wait": (0x509976,), "cam_l0_poll": (0x509e84,),
    "cam_l0_lost": (0x509eae,), "cam_refresh_request": (0xbbd484,),
    "cam_refresh_flags": (0x509c4a,), "cam_refresh_count": (0x509c5e,),
    "cam_refresh": (0x509c7c,), "cam_refresh_limit": (0x509c64,),
    "start_cam": (0x5309dc,), "start_l0": (0x532620,),
    "vd_pre_task": (0x524a60,), "vd_pre_wait": (0x524a9a,), "vd_pre_result": (0x524a9e,),
    "cam_core_start": (0x7c9ce2,), "sa_status": (0x801b4a,),
    "cam_core_init": (0x26c47e,), "cam_core_init_done": (0x26c4a4,),
    "face_common": (0x51c2e4,), "face_stop_flag": (0x51c2f8,),
    "face_requirements": (0x51c308,),
    "prc_mode": (0x51c43c,), "prc_start": (0x51fa64,), "prc_return": (0x51fae4,),
    "prc_submit": (0x282794,), "prc_trigger": (0x803244,), "prc_irq": (0x282864,),
    "prc_irq_status": (0x28287a,), "prc_wait_task": (0x51f954,),
    "prc_callback": (0xbc0ed8,), "prc_wait": (0x51f9c4,), "prc_value": (0x51f9ca,),
    "face_sequence": (0x51eb64,), "face_enabled": (0x51eb7c,), "face_sync": (0x51ec4c,),
    "frame_sync": (0xbc453c,), "frame_from_ddm": (0x4f5512,),
    "frame_input": (0x15e1a4, 0, 26), "frame_inhibit": (0x15e1e0,),
    "frame_gate": (0x15e1d6,), "frame_released": (0x15e204,),
    "frame_enqueue": (0x15ddac,), "frame_enqueue_return": (0x15e1f8,),
    "mode_decision": (0x15c0f0,), "process_request": (0x23f4e4,),
    "exec_request": (0x2a5ca0,), "auto_dispatch": (0x2c9a68,),
    "xhd_backend": (0x2cb454,), "graph_field": (0x2f84ea,),
    "eye_descriptors": (0x2f6190, 0, 2), "eye_init": (0x2f6e14,),
    "eye_allocate": (0x2f60ac,), "eye_regions": (0x2f6e70,),
    "body_descriptors": (0x2f74ec, 0, 2), "body_init": (0x2f8090,),
    "seq_callback": (0x15b608,), "load_detection": (0x2a4148,),
    "result_callback": (0x84088e,),
}
JIRITSU = {
    # SAR-documented fixed-slot loader landmarks (docs/01 VAs in libJiritsu.so).
    "jiritsu_adj_set_file": (0x9008,),
    "jiritsu_adj_set_file2": (0x983c,),
    "jiritsu_adj_set_file_path": (0x8cc8,),
    # Other useful chain landmarks in libJiritsu.so (from export dump).
    "jiritsu_adj_set_firm": (0xaad0,),
    "jiritsu_adj_compare_media": (0x9e10,),
    "jiritsu_adj_get_file": (0x92f4,),
    "jiritsu_adj_get_file2": (0xa188,),
    "jiritsu_adj_get_file_hash": (0xb054,),
    "jiritsu_adj_get_file_list": (0xa6e4,),
    "jiritsu_adj_get_access_filename": (0x95fc,),
    "jiritsu_cmd_start": (0x843c,),
    "jiritsu_cmd_jiritsu_get_version": (0x898c,),
    "jiritsu_cmd_factory": (0x8b54,),
    "jiritsu_cmd_debug": (0x86d4,),
    "jiritsu_ramdisk_mount": (0x8dec,),
    "jiritsu_ramdisk_umount": (0x8e64,),
    "jiritsu_sys_file_md5hash": (0x7340,),
}
SENSER = {
    # libsencore.so service lifecycle
    "senserInitStart": (0xcf80,),
    "senserInitStop": (0xcfec,),
    "senserInitRestart": (0xd03c,),
    "senserRecvSend": (0xd0c0,),
    "senserRecvSendPhys": (0xd13c,),
    "senserRecvRcvPhys": (0xd140,),
    "senserRecvCP": (0xd170,),
    "senserRecvCP2": (0xd270,),
    # Command-group dispatch entry points observed in strings.
    "ProductInfoFunc": (0xeb8c,),
    "FirmwareUpdateFunc": (0xecd8,),
    "MiconAccessFunc": (0xec78,),
    "AdjustControlFunc": (0x10414,),
    "TestMode": (0xece0,),
    "SonarFunc": (0xed6c,),
    # Auth boundary (SAR's chain stage S2 mechanism)
    "start_authentication_impl": (0xf370,),
    # Plugin/communication bridge entry points.
    "GetPluginModule": (0xdc38,),
    "CreatePluginCommand": (0xe324,),
    "HostCommunicationCommandDoExecute": (0xd4f0,),
}
IMAGES = [
    (LIB / "libAiDictionary.so", "01e372b36c3be210ea2f0d57a374c81c95a593f00dcc65d8625d7a9917485a99", 0, DICTIONARY),
    (LIB / "appFw.so", "d04cc70b41382a147ef5c67d7e86ba706d66526aee17619767b07cbb416b77ca", 0, APP),
    (LIB / "libJiritsu.so", "e1bf563806b3bbf95c09e19e9a0282c49d32b22a56f686e4cca7fa720031cc4b", 0, JIRITSU),
    (LIB / "libsencore.so", "451be2666adcfb75eb49c379fa75f53b48e3a609121b2a7faf55583575faa453", 0, SENSER),
    (DEV / "nflasha8_unpacked/cpapp-b.bin", "96b41427958c1b412b3e15c5bd9b51e34657ae1e1246344438b8368031ca4859", 0x108000, CP),
]


def build():
    os.umask(0o077)
    points = []
    for path, expected, base, events in IMAGES:
        data = path.read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Wrong firmware revision for {path.name}")
        side = "cp" if base else "ap"
        for label, (address, *payload) in events.items():
            reg, length = payload or (0, 0)
            code = data[address-base:address-base+24]
            if len(code) != 24:
                raise ValueError(label)
            values = ",".join(map(str, code))
            store = int(label in CP_STORES)
            points.append(f'{{"{side}","{label}",{address},{{{values}}},{reg},{length},{store},0}},')
    PLUGIN.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=PLUGIN.parent) as work:
        stage = Path(work)
        (stage / "observe-points.h").write_text("\n".join(points))
        flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", "glib-2.0"], text=True)
        subprocess.run(["gcc", "-O2", "-Wall", "-Werror", "-shared", "-fPIC",
                        "-I", QEMU / "include/plugins", "-I", stage, ROOT / "vm/observe.c",
                        *flags.split(), "-o", stage / PLUGIN.name], check=True)
        (stage / PLUGIN.name).replace(PLUGIN)
    print(f"Built {len(points)} execution probes in {PLUGIN}")


def decode(event, registers, words):
    if event == "opd_a_init" and len(words) == 2:
        return {"address": hex(words[0]), "value": words[1]}
    if event.startswith(("zpd_", "saip_")):
        return saip.decode(event, registers, words)
    if event == "subject_request" and len(words) == 3:
        return {"command": hex(words[0]), "target": words[2] & 255}
    if event == "subject_apply" and registers[0] == 0x1502ec8:
        return registers[1]
    if event in ("keypoint_admit", "keypoint_result", "subject_tuning", "subject_profile"):
        return registers[0]
    if event == "keypoint_plan" and len(words) == 2:
        return {"count": words[0], "regions": hex(words[1])}
    if event == "keypoint_route":
        return {"region": hex(registers[2]), "driver": registers[3]}
    if event == "xed_peak_bits" and words:
        return list(pack("<I", words[0])[:3])
    if event in ("bird_left_min", "bird_right_min", "bird_peak_type", "bird_invalid"):
        return registers[0]
    if event == "xed_threshold":
        return unpack_from("<f", pack("<I", registers[0]))[0]
    if event == "xed_gate" and words:
        return {"enabled": bool(registers[0] & 1), "passing": words[0] & 255}
    if event == "keypoint_pattern":
        return {"pattern": registers[1], "target": registers[3]}
    if event == "xhd_count":
        return registers[3]
    if event == "xed_publish":
        records = [decode("xed_output", registers, words[i:i + 50]) for i in range(0, len(words), 50)]
        return {"count": registers[2], "records": records}
    if event == "xed_output" and len(words) == 50:
        data = pack("<50I", *words)
        row = dict(valid=bool(data[0]), target=data[0xa9], part=data[0xaa])
        if row["valid"]:
            row["score"], = unpack_from("<f", data, 8)
            for name, offset in (("left", 0x58), ("right", 0x6c), ("nose", 0x80)):
                score, x, y, visibility = unpack_from("<f4xffB", data, offset)
                row[name] = dict(score=score, x=x, y=y, visibility=visibility)
        return row
    if event == "keypoint_select":
        return registers[2]
    if event == "keypoint_submit" and words:
        return words
    if event in ("body_descriptors", "eye_descriptors") and len(words) == 2:
        return {"graph": words[1], "block": hex(registers[1]), "count": registers[2]}
    if event in ("xhd_binding", "xed_binding") and words:
        return {"address": hex(registers[2])}
    if event in ("adam_job_done", "adam_job_alt") and len(words) >= 10:
        row = decode("adam_command_queue", [], words[:10])
        row["status"] = registers[0]
        row["target"] = hex(registers[1])
        if len(words) == 14:
            row["copies"] = decode("adam_command_queue", [], words[:13])["copies"]
            row["result_sha256"] = f"{words[13]:064x}"
        if len(words) == 11:
            row["destination"] = hex(words[7])
            row["result_sha256"] = f"{words[10]:064x}"
        return row
    if event.startswith("sema_") or event in ("adam_list_callback", "adam_list_continue", "adam_list_end"):
        return registers + words
    if event == "adam_spi_cmd" and len(words) == 7:
        return [*words[4:7], 0]
    if event == "adam_spi_result":
        return registers[0]
    if event == "adam_resource_event":
        return registers[:2]
    if event in ("wake_queued", "wake_dispatch", "adam_resource_release",
                 "frame_job_result", "frame_job_callback", "driver_salvage"):
        return registers[0]
    if event == "adam_command_queue" and len(words) >= 7:
        job, command, callback, count, op, addr, size = words[:7]
        row = {"id": job, "type": command, "callback": hex(callback)}
        if command in (0, 4):
            row["request"] = [op, addr, size, 0]
        if command in (0, 8, 12, 13, 0x23, 0x24) and len(words) >= 7 + 3 * count:
            row["copies"] = [{"cp": hex(words[i]), "adam": hex(words[i + 1]), "bytes": words[i + 2]}
                             for i in range(7, 7 + 3 * count, 3)]
        return row
    if event == "frame_job" and words:
        return [hex(word) for word in words]
    if event in ("adam_app_request", "archive_request") and words:
        return b"".join(w.to_bytes(4, "little") for w in words).split(b"\0", 1)[0].decode("ascii")
    if event == "dic_send" and words:
        return {"queue": hex(registers[0]), "command": words[0]}
    if event in ("seq_reply", "dic_default_reply") and len(words) >= 2:
        status, count = words[:2]
        return {"status": status, "count": count, "ids_observed": words[2:2+count]}
    if event in ("driver_reply", "adam_gpio_event") and words:
        return words[0]
    if event == "nb_result" and words:
        return words
    if event == "dic_state":
        return registers[1]
    if event == "adam_gpio_other":
        return registers[:2]
    if event in ("cam_head_result", "cam_refresh_flags"):
        return registers[1]
    if event == "cam_l2_error":
        return hex(registers[1])
    if event == "cam_pig_ack":
        return {"base": hex(registers[0]), "status": hex(registers[3])}
    if event == "cam_pig_start_enable":
        return {"base": hex(registers[1]), "value": hex(registers[2])}
    if event in ("aif_param", "aif_result", "cam_pig_result"):
        return registers[0]
    if event in ("cam_pig_register", "cam_pig_start_register"):
        return {"tag": hex(registers[0]), "descriptor": [hex(w) for w in words]}
    if event == "cam_pig_enable":
        return {"base": hex(registers[0]), "value": hex(registers[1])}
    if event == "cam_pig_arm":
        return {"endpoint": hex(registers[0]), "mask": hex(registers[1]),
                "method": hex(registers[3]), "descriptor": [hex(w) for w in words]}
    if event in ("cam_l0_result", "cam_iif_pre_result", "cam_iif_post_result",
                 "cam_l0_wait", "cam_l0_poll", "cam_refresh_count"):
        return registers[0]
    if event in ("cam_l0_arm", "cam_l0_signal"):
        return {"group": registers[0], "mask": hex(registers[1])}
    if event == "cam_event_callback":
        return hex(registers[2])
    if event == "capture_handler":
        return {"mode": registers[0], "callback": hex(registers[3])}
    if event == "capture_descriptor":
        result = {"address": hex(registers[0])}
        if len(words) == 13:
            result["callback"] = hex(words[12])
        return result
    if event in ("dfs_command", "dfs_state", "dfs_notify"):
        return registers[1]
    if event == "dfs_scu_compare":
        return {"current": registers[0], "target": words[0]}
    if event == "dfs_scu_poll":
        return {"current": words[0], "target": registers[0]}
    if event == "dfs_upm_event":
        return {"event": registers[0], "handler": hex(registers[2])}
    if event in ("dfs_check", "dfs_upm_ready", "dfs_upm_transition", "dfs_scu_request",
                 "dfs_notify_result", "dfs_camera_ready"):
        return registers[0]
    if event == "capture_mode_word":
        return hex(registers[1])
    if event.startswith("vd2_") and event not in (
            "vd2_entry", "vd2_setup", "vd2_clear_idt", "vd2_idt_deferred", "vd2_idt_direct"):
        return registers[0]
    if event in ("capture_busy", "capture_enabled"):
        return registers[1]
    if event in ("capture_wait", "capture_resource", "capture_inhibit",
                 "capture_allocated", "capture_mode_check", "capture_candidate",
                 "capture_select", "capture_compare"):
        return registers[0]
    if event == "frame_input" and len(words) == 26:
        return {"planes": [hex(words[i] | words[i+1] << 32) for i in range(0, 20, 4)],
                "pitch": [words[i] & 0xffff for i in range(2, 20, 4)],
                "size": [[words[i] & 0xffff, words[i] >> 16] for i in range(3, 20, 4)],
                "buffer_handle": hex(words[21]), "frame_id": words[22] & 0xffff,
                "selector": words[24]}
    if event == "frame_inhibit":
        return registers[1]
    if event in ("target_send", "detection_send") and len(words) >= 3:
        return {"queue": hex(registers[0]), "command": hex(words[0] >> 16),
                "value": words[2] & 255}
    if event in ("ee_packet", "ee_decode") and len(words) == 6:
        return {"command": hex(words[0] >> 16), "token": hex(words[1]),
                "words": [hex(w) for w in words[2:]]}
    if event == "capcon_handler" and words:
        return {"event": words[0], "handler": hex(registers[2])}
    if event == "ec_state_write":
        return {"state": hex(registers[0]), "writer": hex(registers[1])}
    if event == "idt_sync_state":
        return registers[1]
    if event == "opd_output":
        return {"channel": registers[1], "address": hex(registers[2])}
    if event == "opd_decode" and words:
        return {"address": hex(registers[2]), "status": hex(words[0])}
    if event == "opd_grid_decode" and len(words) == 99 * 3:
        return {"output": hex(registers[0]), "sha256": sha256(pack("<297I", *words)).hexdigest()}
    if event in ("cam_step_request", "cam_step_acquire", "cam_step_primary", "cam_step_fallback",
                 "idt_update_lock", "idt_resource", "opd_status", "opd_publish",
                 "opd_core1_result", "opd_core2_result", "opd_core1_ack", "opd_core2_ack",
                 "opd_wait_result", "opd_job_result", "opd_raw_status"):
        return registers[0]
    if event in ("idt_update", "opd_staging"):
        return hex(registers[0])
    if event == "idt_address":
        return hex(registers[0] | registers[1] << 32)
    if event == "idt_version" and words:
        return {"address": hex(registers[0]), "header": hex(words[0])}
    if event == "resource_get" and words:
        return [hex(w) for w in words if w != 0xfe]
    if event in ("idt_init", "idt_get", "idt_top", "idt_activate", "idt_start",
                 "cam_107_resource", "ec_ready_store", "ec_work_queue"):
        return registers[0]
    if event == "cam_publish":
        return hex(registers[1])
    if event == "front_record" and len(words) == 2:
        return {"type": words[0] & 255, "length": (words[0] >> 8) & 255,
                "status": words[1] >> 24}
    if event == "lens_power_rx" and words:
        return words[0] >> 24
    if event in ("lens_ready", "front_lens_power", "ec_publish", "front_pin"):
        return registers[0]
    if event == "ec_ready_check":
        return registers[1]
    if event in ("ee_stage", "ee_stage_done", "ec_latch"):
        return hex(registers[0])
    if event in ("ee_forward", "capcon_dispatch") and words:
        return [hex(w) for w in words]
    if event in ("hs_first", "hs_second", "vd_work"):
        return hex(registers[3])
    if event in ("cam_start_notify", "cam_end_notify", "iif_notify", "iif_end_notify"):
        return hex(registers[1])
    if event == "sgc_geometry":
        return hex(registers[2])
    if event == "cam_event_target":
        return hex(registers[2])
    if event in ("cam_start_enable", "cam_end_enable", "iif_enable", "iif_config"):
        return {"base": hex(registers[0]), "mask": hex(registers[1])}
    if event in ("dummy_period", "sgc_arm", "hs_cam_result", "vd_cam_result",
                 "vd_sequence", "ee_send_result", "ee_forward_result", "fdt_mode",
                 "cam_start_flags", "cam_end_flags", "cam_start_register",
                 "cam_end_register", "cam_layer_irq", "target_convert", "vd_pre_result"):
        return hex(registers[0])
    if event in ("driver_state", "adam_app_return", "adam_app_check", "archive_return",
                 "seq_command", "dic_send_return", "seq_reply_return", "archive_check",
                 "archive_parse_return", "archive_transfer_return", "nb_submit_return",
                 "nb_translated", "nb_ack_decoded", "ospi_ack", "adam_gpio_callback",
                 "prc_mode", "prc_return", "prc_callback", "prc_wait", "prc_value",
                 "prc_irq_status", "af_on_level", "shutter_half_level",
                 "face_stop_flag", "face_requirements", "face_enabled",
                 "frame_gate", "frame_enqueue_return", "power_down_result"):
        return registers[0]
    if event in ("loader_status", "keypoint_init"):
        return registers[1]
    if event == "app_status":
        return registers[2]


def clock_samples(rows):
    """Pair only contiguous CamV, wait, output, flag and return probes.

    At high counts the plugin logs only powers of two. Never join across
    those gaps or infer a duration from time on the host.
    """
    frames = []
    current = None
    for event, n, r0, r1 in rows:
        if event == "cam_vertical":
            current = {"v": n, "latch": r0}
        elif current is not None:
            if event == "vd_cam_wait":
                current.update(wait=n, group=r0, mask=r1)
            elif event == "dummy_cam_out" and "wait" in current:
                current.update(output=n, delta=(r0 - current["latch"]) & 0xffffffff)
            elif event == "dummy_signal" and n == current.get("output"):
                current.update(signal_group=r0, signal=r1)
            elif event == "vd_cam_result":
                if n == current.get("wait"):
                    current.update(status=r0 if r0 < 1 << 31 else r0 - (1 << 32))
                    frames.append(current)
                current = None
    return frames


WAKE_SEQUENCE = [
    ["wake_submit", None], ["wake_driver", None], ["wake_queued", 0],
    ["wake_dispatch", 14], ["adam_gpio_event", 14], ["adam_gpio_other", [9, 11]],
    ["wake_pin_low", None], ["adam_gpio_irq", None], ["adam_gpio_callback", 0],
    ["adam_resource_event", [2, 0]], ["adam_resource_release", 0x26],
]
WAKE_EVENTS = {event for event, _ in WAKE_SEQUENCE} | {"driver_timeout", "driver_salvage"}


def events(path):
    counts, samples, totals, order = {}, {}, {}, []
    ec_writers, sensor_writers = {}, {}
    eye_decision = {}
    saip_rows = []
    handshake = []
    wake = []
    dfs = []
    clock = []
    for line in path.read_text().splitlines():
        if line.startswith("# probe "):
            counts[line.split()[2]] = 0
        if line.startswith("# total "):
            _, _, event, number = line.split()
            totals[event] = int(number)
        if line.startswith("#"):
            continue
        host_us, _, event, number, _, *raw = line.split()
        if number == "1":
            order.append(event)
        if event in ("adam_strobe", "adam_gpio_irq", "power_down", "power_down_result",
                     "power_down_error", "driver_timeout", "driver_salvage") and int(number) <= 2:
            handshake.append(event)
        counts[event] = max(counts.get(event, 0), int(number))
        values = [int(value, 16) for value in raw]
        if event == "dfs_state_write":
            dfs.append((event, values[0], hex(values[1])))
        if (event.startswith(("ec_", "opd_", "cam_step_", "idt_", "dfs_"))
                and event.endswith("_write") and event != "ec_state_write"):
            value, pc, lr, size = values
            writers = ec_writers if event.startswith("ec_") else sensor_writers
            writer = writers.setdefault(event, {}).setdefault(
                hex(pc), {"values": [], "last_lr": None, "widths": []})
            if value not in writer["values"]:
                writer["values"].append(value)
            if size not in writer["widths"]:
                writer["widths"].append(size)
            writer["last_lr"] = hex(lr)
            continue
        if event in ("cam_vertical", "vd_cam_wait", "dummy_cam_out", "dummy_signal",
                     "vd_cam_result") and int(number) <= 64:
            clock.append((event, int(number), *values[:2]))
        sample = decode(event, values[:4], values[4:])
        if event.startswith(("zpd_", "saip_")):
            saip_rows.append((event, int(number), sample))
        # A rejected crop can skip the thresholds entirely. Align the observed
        # gates to their own converter output before indexing later scans.
        if event in ("xed_peak_bits", "xed_threshold", "bird_left_min", "bird_right_min", "bird_invalid"):
            eye_decision[event] = sample
        elif event == "xed_output":
            samples.setdefault("xed_decision", []).append(eye_decision)
            eye_decision = {}
        # A release is also queued on a timeout. Preserve the intervening
        # shared GPIO and resource events, including their argument order.
        if ((event == "wake_submit" and not wake) or
                (wake and wake[-1] != WAKE_SEQUENCE[-1] and event in WAKE_EVENTS)):
            wake.append([event, sample])
        if event in ("opd_grid_decode", "adam_command_queue") and sample is not None:
            sample["host_us"] = int(host_us)
        if event in ("dfs_scu_request", "dfs_scu_start", "dfs_scu_compare", "dfs_scu_poll",
                     "dfs_notify", "dfs_command", "dfs_set_fixed", "dfs_continue"):
            row = (event, sample)
            if not dfs or dfs[-1] != row:
                dfs.append(row)
        if sample is not None:
            samples.setdefault(event, []).append(sample)
    result = {"final_counts": bool(totals), "hits": counts | totals, "samples": samples,
              "first_hits": order}
    if "zpd_destination" in counts:
        stores = samples.get("zpd_destination", [])
        result["saip"] = {
            "final_counts": all(k in totals for k in counts if k.startswith(("zpd_", "saip_"))),
            "hits": {k: n for k, n in result["hits"].items() if k.startswith(("zpd_", "saip_"))},
            "destination_samples": len(stores),
            "nonzero_samples": sum(s["p"] != "0x0" for s in stores),
            "direct_samples": sum(s["direct_bank"] is not None for s in stores),
            "matched_job": saip.witness(saip_rows),
        }
    if dfs:
        result["dfs"] = dfs
    if handshake:
        result["handshake"] = handshake
    if wake:
        result["wake"] = wake
    if clock:
        result["clock"] = clock_samples(clock)
    if ec_writers:
        result["ec_writers"] = ec_writers
    if sensor_writers:
        result["sensor_writers"] = sensor_writers
    return result


def cp_exception(run):
    """A virtual sensor clock can continue after the guest enters its exception monitor."""
    uart = (run / "cp/cp-uart.log").read_text(errors="replace")
    before, marker, after = uart.rpartition("[Exception Syndrome]")
    if marker:
        task = re.findall(r"^Running Task: (\w+)", before, re.M)
        cause = re.search(r"^cause: (.*)$", after, re.M)
        return {"task": task[-1] if task else None, "cause": cause[1] if cause else None}


def report(directory, run):
    result = {side: events(directory / f"{side}.log") for side in ("ap", "cp")}
    result["firmware"] = {path.name: digest for path, digest, _, _ in IMAGES}
    if run:
        cmd = (run / "cp/cmd.txt").read_text()
        inputs = Path(re.search(r"cp-image=([^,]+)", cmd)[1]).parents[1]
        manifest = json.loads((inputs / "inputs.json").read_text())
        snapshot = directory / "inputs.json"
        if snapshot.exists() and json.loads(snapshot.read_text()) != manifest:
            raise ValueError("Trace and paired session have different inputs")
        result["input"] = {k: manifest[k] for k in ("nab", "slot7")}
        result["input"]["custom"] = manifest.get("custom", manifest["slot7"]["kind"] != "stock")
        result["scripted_adam"] = "adam-stub-status=" in cmd
        log = (run / "cp/qemu.out").read_text(errors="replace")
        result["dfs_clock"] = "cp-dfs-clock=on" in cmd
        result["camcore"] = "cp-camcore=on" in cmd
        result["prc"] = "cp-prc=on" in cmd
        result["cp_exception"] = cp_exception(run)
        result["cp_link_errors"] = re.findall(r"^a6700-cp-link: ERROR: (.*)$", log, re.M)
        for window in ("loader0", "loader1"):
            result[window + "_writes"] = [
                {"write": int(n), "address": addr, "bytes": int(length)}
                for n, addr, length in re.findall(
                    rf"^cp-{window}: write=(\d+) address=(0x[0-9a-f]+) bytes=(\d+)$", log, re.M)]
        result["frame_feed"] = feed_ticks(log)
        result["opd_completions"] = opd_completions(log)
        result["opd_reads"] = opd_reads(result["opd_completions"],
                                        result["cp"]["samples"].get("opd_grid_decode", []))
        result["prc_completions"] = [
            {"completed": int(n), "sequence": int(seq), "base": base}
            for n, seq, base in re.findall(
                r"^cp-prc: completed=(\d+) sequence=(\d+) base=(0x[0-9a-f]+)$", log, re.M)]
        result["prc_planes"] = [
            {"host_us": int(t), "sequence": int(seq), "base": base,
             "bytes": int(n), "sha256": sha}
            for t, seq, base, n, sha in re.findall(
                r"^cp-prc-plane: host_us=(\d+) sequence=(\d+) base=(0x[0-9a-f]+) "
                r"bytes=(\d+) sha256=([0-9a-f]{64})$", log, re.M)]
        result["adam_writes"] = [
            {"host_us": int(t), "address": addr, "bytes": int(n), "sha256": sha}
            for t, addr, n, sha in re.findall(
                r"^adam-dma: host_us=(\d+) address=(0x[0-9a-f]+) bytes=(\d+) "
                r"sha256=([0-9a-f]{64})$", log, re.M)]
        result["adam_frame"] = first_adam_frame(result)
        result["adam_spi"] = re.findall(r"^adam-ssi: (.+)$", log, re.M)
        result["mixed"] = re.findall(r"^adam-mixed: (.+)$", log, re.M)
        result["xed"] = re.findall(r"^adam-xed: (.+)$", log, re.M)
        result["scene"] = re.findall(r"^adam-scene: (.+)$", log, re.M)
        result["sema"] = re.findall(r"^adam-sema: (.+)$", log, re.M)
        result["adam_pending"] = log.count("adam-stub: post-wake strobe, completion withheld")
        first_list = directory / "adam-list.bin"
        if first_list.exists():
            packet = first_list.read_bytes()
            result["adam_list"] = adam_list.decode(packet, result["adam_writes"][1:])
            result["adam_list_sha256"] = sha256(packet).hexdigest()
        if "cp-frame-events=" in cmd:
            result["frame_events"] = {
                "initial_mask": int(re.search(r"cp-frame-events=(\d+)", cmd)[1]),
                "timing": [{"phase_clocks": int(phase), "delay_ns": int(delay),
                            "period_ns": int(period)}
                           for phase, delay, period in re.findall(
                               r"^cp-frame-events: phase (\d+) clocks, delay (\d+) ns, period (\d+) ns",
                               log, re.M)]}
        if "cp-front-lens-off=on" in cmd:
            result["front_lens_off"] = True
            result["front_events"] = re.findall(r"^cp-front-lens: (.+)$", log, re.M)
        idt = re.search(r";0x9139000=([^,;]+)", cmd)
        if idt:
            result["idt_sha256"] = sha256(Path(idt[1]).read_bytes()).hexdigest()
        result["transfers"] = [
            {"region": region, "bytes": int(size, 16), "sha256": digest}
            for region, size, digest in re.findall(
                r"adam-stub: region (app|nb|param) .*?len=(0x\w+) .*?sha256=([a-f0-9]{64})", log)
        ]
        result["device_refusals"] = re.findall(r"adam-stub: REFUSE (.*?) pc=", log)
        result["completion"] = re.findall(r"^adam-stub: completion (.+)$", log, re.M)
        result["archive_matched"] = any(
            t["region"] == "nb" and t["sha256"] == manifest["nab"] for t in result["transfers"])
        result["requests"] = load_requests(log)
        result["commands"] = [[int(word, 16) for word in line.split()]
                              for line in re.findall(r"adam-stub: command ([0-9a-f ]+)", log)]
    return result


def feed_ticks(log):
    """Parse complete sampled sensor-feed records from the CP QEMU log."""
    return [{"sequence": int(sequence), "index": int(index), "time_ns": int(time),
             "sha256": digest}
            for sequence, index, time, digest in re.findall(
                r"^cp-frame-feed: sequence=(\d+) index=(\d+) time_ns=(\d+) "
                r"sha256=([0-9a-f]{64})$", log, re.M)]


def opd_completions(log):
    """Device writes to raw stats RAM, before any firmware processing."""
    return [{"completed": int(number), "sequence": int(sequence),
             "output": address, "sha256": digest, "host_us": int(host_us),
             "masks": [int(first), int(second)]}
            for number, sequence, address, digest, host_us, first, second in re.findall(
                r"^cp-opd: completed=(\d+) sequence=(\d+) output=(0x[0-9a-f]+) "
                r"sha256=([0-9a-f]{64}) host_us=(\d+) masks=(\d+),(\d+)$", log, re.M)]


def opd_reads(writes, reads):
    """Match the last DMA to each decoded address while both logs are dense."""
    latest = {}
    matches = []
    index = 0
    for read in reads[:64]:
        while index < len(writes) and writes[index]["host_us"] < read["host_us"]:
            write = writes[index]
            if write["completed"] != index + 1:
                return matches
            latest[write["output"]] = write
            index += 1
        if index >= 64:
            break  # Subsequent device writes are sampled at powers of two.
        write = latest.pop(read["output"], None)
        if write and write["sha256"] == read["sha256"]:
            matches.append({"completed": write["completed"], "sequence": write["sequence"],
                            "output": read["output"], "sha256": read["sha256"]})
    return matches


def require_feed(trace, path):
    """Require native frame progress and the first two distinct raw RGB24 inputs."""
    require_frame_clock(trace)
    frame_bytes = 640 * 480 * 3
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size < 2 * frame_bytes or size % frame_bytes:
            raise ValueError("Feed requires at least two complete 640x480 RGB24 frames")
        hashes = [sha256(source.read(frame_bytes)).hexdigest() for _ in range(2)]
    if hashes[0] == hashes[1]:
        raise ValueError("Feed requires distinguishable first and second frames")
    ticks = trace.get("frame_feed", [])[:2]
    if (len(ticks) != 2 or [t["sequence"] for t in ticks] != [1, 2] or
            [t["index"] for t in ticks] != [0, 1] or
            ticks[1]["time_ns"] <= ticks[0]["time_ns"] or
            [t["sha256"] for t in ticks] != hashes):
        raise ValueError("Missing or mismatched first two sensor feed ticks")


def load_requests(log):
    requests = []
    for line in log.splitlines():
        if line.startswith("adam-stub: load request "):
            fields = dict(item.split("=") for item in line.split()[3:])
            requests.append({"bytes": int(fields["bytes"]), "reply": fields["reply"],
                             "operation": int(fields["operation"]), "sha256": fields["sha256"],
                             "count": int(fields["records"]), "graphs": []})
        elif line.startswith("adam-stub: NB record "):
            index, slot, address, size, flags, extra, digest = line.split()[3:]
            graphs = requests[-1]["graphs"]
            if int(index) != len(graphs):
                raise ValueError("Missing or reordered Adam load records")
            graphs.append({"id": int(slot, 16), "address": int(address, 16),
                           "size": int(size, 16), "sha256": digest.removeprefix("sha256="),
                           "flags": int(flags, 16), "extra": int(extra, 16)})
    return requests


def require_load(trace):
    """Require the paired boot handshake, including the CP and application responses."""
    if not trace.get("archive_matched") or trace["device_refusals"]:
        raise ValueError("Missing archive transfer or refused Adam transaction")
    if trace["commands"][:1] != [[5, 0x16dfe000, 0x280, 0]] or not trace["requests"]:
        raise ValueError("Missing Adam boot command or request")
    request = trace["requests"][0]
    if (request["count"] != 17 or len(request["graphs"]) != 17 or
            any(g["sha256"] == "outside" for g in request["graphs"])):
        raise ValueError("Expected all 17 transferred Adam network records")
    if trace["completion"][:5] != [
        "armed", "P0.6 matched", "P17.0 high ack=1 result=0 detail=0",
        "read 0fe00000 bytes=16", "read 16dfe280 bytes=16",
    ]:
        raise ValueError("Missing matched command, notification or full DMA reads")
    cp, ap = trace["cp"], trace["ap"]
    steps = ["adam_strobe", "adam_gpio_irq", "ospi_ack", "nb_ack_decoded", "nb_prepare_reply",
             "nb_result", "nb_register", "nb_translated", "driver_reply", "driver_ok", "seq_reply"]
    if [hit for hit in cp["first_hits"] if hit in steps] != steps:
        raise ValueError("Incomplete or out-of-order CP load path")
    for field, value in (("ospi_ack", 1), ("nb_ack_decoded", 0), ("nb_result", [0, 0, 0, 0]),
                         ("nb_translated", 0), ("driver_reply", 0)):
        if cp["samples"].get(field, [])[:1] != [value]:
            raise ValueError(f"Unexpected CP {field}")
    reply = [{"status": 0, "count": 10, "ids_observed": list(range(1, 11))}]
    if (cp["samples"].get("seq_reply", [])[:1] != reply or
            ap["samples"].get("dic_default_reply", [])[:1] != reply):
        raise ValueError("Missing matching successful CP and application dictionary replies")


def require_power_down(trace):
    """Check the second P17.0 edge and the CP return after dictionary registration."""
    require_load(trace)
    if trace["commands"][1:2] != [[1, 0, 0, 0]] or trace["completion"][5:7] != [
        "power-down matched", "P17.0 low ack=1",
    ]:
        raise ValueError("Missing matched Adam PowerDown completion")
    if dict(region="param", bytes=0x400, sha256=TRANSFER_SHA256) not in trace["transfers"]:
        raise ValueError("Missing 4.00 Adam PowerDown parameters")
    cp = trace["cp"]
    if cp.get("handshake", [])[:6] != [
        "adam_strobe", "adam_gpio_irq", "power_down",
        "adam_strobe", "adam_gpio_irq", "power_down_result",
    ]:
        raise ValueError("Incomplete or out-of-order CP PowerDown notification")
    if (cp["samples"].get("power_down_result", [])[:1] != [0] or
            cp["hits"].get("power_down_error") != 0):
        raise ValueError("CP PowerDown failed")


def require_wake(trace):
    """Check the first frame-triggered wake through the CP's GPIO worker."""
    require_power_down(trace)
    cp = trace["cp"]
    steps = ["power_down_result", "frame_enqueue_return", "wake_submit"]
    if ([hit for hit in cp["first_hits"] if hit in steps] != steps or
            cp["samples"].get("frame_enqueue_return", [])[:1] != [1] or
            cp["hits"].get("adam_gpio_irq", 0) < 3 or
            trace["completion"][7:9] != ["P9.11 wake pulse", "P17.0 high wake=1"] or
            cp.get("wake") != WAKE_SEQUENCE):
        raise ValueError("Missing frame-triggered Adam wake pulse, interrupt or successful release")


def first_adam_frame(trace):
    """Match the first CP copy to the latest PRC write to its rotating source."""
    samples = trace["cp"]["samples"]
    if not trace["adam_writes"] or samples.get("frame_job_callback", [])[:1] != [0]:
        return None
    job = next((row for row in samples.get("adam_command_queue", [])
                if row["type"] == 8 and row["callback"] == "0x68ae3b"), None)
    if (not job or len(job.get("copies", [])) != 1 or
            samples.get("frame_job_result", [])[:1] != [job["id"]]):
        return None
    copy = job["copies"][0]
    write = trace["adam_writes"][0]
    if (copy["adam"] not in ("0x13000000", "0x13258000") or
            write["address"] != copy["adam"] or job["host_us"] > write["host_us"] or
            copy["bytes"] != 640 * 360 * 2 or copy["bytes"] != write["bytes"]):
        return None
    plane = next((p for p in reversed(trace["prc_planes"])
                  if p["base"] == copy["cp"] and p["host_us"] <= write["host_us"]), None)
    if (not plane or plane["host_us"] > job["host_us"] or plane["bytes"] != copy["bytes"] or
            plane["sha256"] != write["sha256"]):
        return None
    for row, frame in zip(trace["prc_completions"], samples.get("frame_input", [])):
        if (row["sequence"] == plane["sequence"] and row["base"] == plane["base"] and
                int(frame["planes"][0], 16) == 0x800000000 + int(copy["cp"], 16)):
            return dict(copy, job=job["id"], sequence=plane["sequence"],
                        frame_id=frame["frame_id"], sha256=write["sha256"])
    return None


def require_adam_frame(trace):
    """Require a completed frame copy, independently of later graph execution."""
    require_wake(trace)
    require_prc(trace)
    if not trace["adam_frame"]:
        raise ValueError("Missing byte-matched PRC frame, Adam write or CP copy callback")


def require_adam_command(trace):
    """Prove submission of the first segmentation list, up to the launch strobe."""
    require_adam_frame(trace)
    cp = trace["cp"]
    samples = cp["samples"]
    jobs = samples["adam_command_queue"]
    command = adam_list.COMMAND
    request = next((job for job in jobs if job["type"] == 4), None)
    info = trace.get("adam_list")
    if (not info or info["source"] != trace["adam_frame"]["adam"] or
            info["size"] != [640, 360] or info["pitch"] != 640 or info["graph"] != 5 or
            info["inputs"] != [{"address": "0x104e0440", "bytes": 172800},
                               {"address": "0x1050a740", "bytes": 57600}] or
            info["inputs"][1] != info["output"] or info["result_size"] != [64, 36] or
            not any(job["type"] == 13 and len(job.get("copies", [])) == 1 and
                    job["copies"][0]["adam"] == info["result"] and
                    job["copies"][0]["bytes"] == 64 * 36 for job in jobs)):
        raise ValueError("Missing segmentation list, graph bindings or compact mask request")
    if (not request or request["request"] != command or
            samples.get("adam_spi_cmd", [])[:1] != [command] or trace["commands"][2:3] != [command]):
        raise ValueError("Adam command differs between the CP queue, SSI driver and mailbox")
    steps = ["frame_job_callback", "adam_spi_cmd", "adam_spi_start", "adam_spi_header",
             "adam_spi_pin", "adam_spi_data", "adam_spi_stage_irq", "adam_spi_dma",
             "adam_spi_fifo_irq", "adam_spi_status", "adam_spi_result"]
    if ([name for name in cp["first_hits"] if name in steps] != steps or
            cp["hits"]["adam_spi_irq"] < 3 or cp["hits"]["adam_spi_ready"] < 3 or
            cp["hits"]["adam_strobe"] < 3 or samples.get("adam_spi_result", [])[:1] != [0] or
            samples["adam_gpio_event"][:4] != [6, 6, 14, 6] or
            not (trace["adam_pending"] or any(line.startswith("matched frame=") for line in trace.get("sema", [])))):
        raise ValueError("Missing SSI transfer, successful bus receipt or P0.6 launch")


def require_sema(trace, execution):
    """Compare the paired transfer with the isolated stock inference report."""
    require_adam_command(trace)
    if not execution.get("inference"):
        raise ValueError("Expected a completed segmentation execution")
    frame = trace["adam_frame"]["sha256"]
    compact = execution["result_sha256"]
    if (execution["graph"] != 5 or execution["graph_sha256"] != SLOTS[5]["sha256"] or
            execution["list_sha256"] != trace["adam_list_sha256"] or execution["frame_sha256"] != frame or
            execution["ack"] != [*adam_list.COMMAND[:3], 1] or execution["gpio_levels"] != [0]):
        raise ValueError("Segmentation execution differs from the CP request")
    expected = [f"matched frame={frame} result={compact}", "ack=1",
                f"read bytes=2304 sha256={compact}"]
    if trace["sema"][:3] != expected or trace["cp"]["hits"]["adam_gpio_irq"] < 4:
        raise ValueError("Missing matching segmentation completion or compact mask read")
    destination = require_destination(trace, execution, 13, "0x10518840", 2304)
    cp = trace["cp"]
    samples = cp["samples"]
    steps = ["sema_handler", "sema_pointer", "sema_geometry", "sema_valid"]
    if ([k for k in cp["first_hits"] if k in steps] != steps or
            samples["sema_handler"][0][0] != 0 or
            samples["sema_handler"][0][4:] != [trace["adam_frame"]["frame_id"]] or
            samples["sema_pointer"][0][1] != destination or
            samples["sema_geometry"][0][1:3] != [64, 36] or
            samples["sema_valid"][0][:3] != [3, 0xe0219, 1]):
        raise ValueError("Missing valid 64x36 publication for the captured frame")


def require_destination(trace, execution, kind, source, length):
    """Confirm that the callback observed the requested bytes in CP memory."""
    samples = trace["cp"]["samples"]
    for job in samples["adam_command_queue"]:
        if job["type"] != kind or job["callback"] != "0x68ae15" or len(job.get("copies", [])) != 1:
            continue
        data, = job["copies"]
        if data["adam"] != source or data["bytes"] != length:
            continue
        for done in samples.get("adam_job_done", []):
            if (done["id"] == job["id"] and done["target"] == job["callback"] and done["status"] == 0
                    and done.get("destination") == data["cp"]
                    and done.get("result_sha256") == execution["result_sha256"]):
                return int(data["cp"], 16)
    raise ValueError("Missing matching result in CP memory at the successful callback")


def require_scene(trace, execution):
    """Require the next command, its graph 4 execution and the CP readback."""
    frame = trace["adam_frame"]["sha256"]
    digest = execution["result_sha256"]
    command = [0, 0x10496000, 0x4d0, 0]
    samples = trace["cp"]["samples"]
    if (trace["commands"][3:4] != [command] or samples["adam_spi_cmd"][1:2] != [command] or
            samples["adam_spi_result"][1:2] != [0] or trace["cp"]["hits"]["adam_gpio_irq"] < 5 or
            execution["graph"] != 4 or execution["graph_sha256"] != SLOTS[4]["sha256"] or
            not execution["inference"] or execution["frame_sha256"] != frame or
            not any(w["address"] == "0x10496000" and w["bytes"] == 0x4d0 and
                    w["sha256"] == execution["list_sha256"] for w in trace["adam_writes"][8:]) or
            execution["ack"] != [*command[:3], 1] or execution["gpio_levels"] != [1] or
            trace["scene"][:3] != [f"matched frame={frame} result={digest}", "ack=1",
                               f"read bytes=64 sha256={digest}"]):
        raise ValueError("Missing matched scene execution and result read")
    require_destination(trace, execution, 0, "0x104dfcd0", 64)


def require_af_keys(trace):
    """Confirm both key presses and releases reached the firmware after registration."""
    require_power_down(trace)
    cp = trace["cp"]
    for name in ("af_on", "shutter_half"):
        if cp["hits"].get(name + "_irq", 0) < 2 or cp["samples"].get(name + "_level", [])[:2] != [0, 1]:
            raise ValueError(f"No complete {name} press and release at the CP handler")
        if cp["first_hits"].index(name + "_irq") < cp["first_hits"].index("power_down_result"):
            raise ValueError(f"Unexpected {name} interrupt during startup")


def require_frame_clock(trace):
    """Verify image-input IRQ service and native VD_CamOut progress, independent of AF."""
    cp = trace["cp"]
    steps = ["iif_config", "iif_enable", "sgc_arm", "iif_irq", "iif_ack",
             "cam_start_flags", "cam_start_notify", "iif_owner"]
    if [hit for hit in cp["first_hits"] if hit in steps] != steps:
        raise ValueError("Missing or out-of-order IIF start interrupt")
    samples = cp["samples"]
    if (samples["iif_enable"][0] != {"base": "0xf3480000", "mask": "0x1"} or
            samples["cam_start_flags"][0] != "0x10000001" or
            samples["cam_start_notify"][0] != "0x7de465"):
        raise ValueError("Unexpected IIF source or callback")
    if not any(f.get("signal_group") == f["group"] == 0x3d and
               f["mask"] & f["signal"] & 0x40 and 0 < f["delta"] < 33367 and f["status"] == 0
               for f in cp.get("clock", [])):
        raise ValueError("No successful VD_CamOut wait paired with a routed output event")


def require_dfs(trace):
    """Require the native clock transition, fixed-mode message and capture branch in order."""
    target = None
    stage = "request"
    for event, value, *pc in trace["cp"].get("dfs", []):
        if event == "dfs_scu_request":
            target = value & 0xff
            stage = "go"
        elif stage == "go" and event == "dfs_scu_start":
            stage = "readback"
        elif stage == "readback" and event in ("dfs_scu_compare", "dfs_scu_poll"):
            if value["current"] == value["target"] == target:
                stage = "notification"
        elif stage == "notification" and event == "dfs_notify" and value == 4:
            stage = "command"
        elif stage == "command" and event == "dfs_command" and value == 4:
            stage = "handler"
        elif stage == "handler" and event == "dfs_set_fixed":
            stage = "store"
        elif event == "dfs_state_write":
            if stage == "store" and value == 2 and pc == ["0x4fc984"]:
                stage = "capture"
            elif stage == "capture":
                stage = "request"
        elif stage == "capture" and event == "dfs_continue":
            return
    raise ValueError(f"Incomplete DFS transition, waiting for {stage}")


def require_camcore(trace):
    """Require repeated native L0 delivery and check how the paired run ended."""
    cp = trace["cp"]
    if not cp["final_counts"] or "cp_exception" not in trace:
        raise ValueError("CamCore verification requires a stopped trace and its --run")
    steps = ["cam_pig_start_enable", "cam_l0_arm", "cam_pig_ack", "cam_pig_irq",
             "cam_pig_dispatch", "cam_l0_callback", "cam_l0_signal", "cam_l0_poll"]
    if [hit for hit in cp["first_hits"] if hit in steps] != steps:
        raise ValueError("Missing or out-of-order PIG start and L0 callback")
    samples = cp["samples"]
    for name, value in (("cam_l0_arm", {"group": 62, "mask": "0xfffffffe"}),
                        ("cam_l0_signal", {"group": 62, "mask": "0x1"}),
                        ("cam_l0_poll", 0)):
        rows = samples.get(name, [])
        if len(rows) < 2 or any(row != value for row in rows):
            raise ValueError(f"Missing or incorrect repeated L0 event at {name}")
    for name in ("cam_l0_lost", "cam_l2_error", "cam_refresh_limit"):
        if cp["hits"].get(name) != 0:
            raise ValueError(f"CamCore failure or missing probe at {name}")
    if trace["cp_exception"] or trace["cp_link_errors"]:
        raise ValueError("CP exception or link failure during CamCore run")


def require_saip(trace):
    evidence = trace["cp"].get("saip")
    if not evidence or not evidence["final_counts"]:
        raise ValueError("Missing finalized ZPD and SaipDnb probes")
    if not evidence["nonzero_samples"]:
        raise ValueError("No sampled nonzero ZPD paired-line destination at M+0x84")
    if not evidence["matched_job"]:
        raise ValueError("No uninterrupted ZPD and SaipDnb job through successful conversion")


def require_opd_job(trace):
    """Check guest dispatch and one synthetic raw grid, independently of its consumption."""
    steps = ["dfs_continue", "fdt_update", "idt_update", "idt_params_copy",
             "idt_dispatch", "opd_process", "opd_submit", "opd_start_core1", "opd_start_core2"]
    if [hit for hit in trace["cp"]["first_hits"] if hit in steps] != steps:
        raise ValueError("Missing or out-of-order native OPD submission")
    completed = trace.get("opd_completions", [])
    if not completed or completed[0]["completed"] != 1 or completed[0]["sequence"] == 0:
        raise ValueError("No first OPD grid write from a sensor frame")


def require_opd_stream(trace):
    """Require distinct metering data at the guest decoder on the moving input."""
    require_opd_job(trace)
    reads = trace["opd_reads"]
    if len({row["sequence"] for row in reads}) < 2 or len({row["sha256"] for row in reads}) < 2:
        raise ValueError("No distinct sensor frames matched at the native OPD decoder")
    cp = trace["cp"]
    steps = ["opd_grid_decode", "opd_copy", "opd_publish", "ec_seq_changed"]
    if ([hit for hit in cp["first_hits"] if hit in steps] != steps or
            any(cp["hits"].get(hit, 0) < 2 for hit in steps)):
        raise ValueError("Missing native OPD publication or exposure sequence change")


def require_prc(trace):
    """Verify the PRC callback chain and compare actual queued frame descriptors."""
    require_camcore(trace)
    cp = trace["cp"]
    steps = ["prc_start", "prc_submit", "prc_trigger", "prc_irq", "prc_irq_status",
             "prc_callback", "prc_value", "face_sequence", "frame_sync",
             "frame_input", "frame_enqueue", "frame_enqueue_return"]
    if ([hit for hit in cp["first_hits"] if hit in steps] != steps or
            any(cp["hits"][hit] < 2 for hit in steps)):
        raise ValueError("Missing repeated PRC interrupt and native frame submission")
    samples = cp["samples"]
    for name, value in (("prc_irq_status", 2), ("prc_callback", 2), ("prc_value", 2),
                        ("frame_enqueue_return", 1)):
        if samples[name][:2] != [value, value]:
            raise ValueError(f"Unexpected PRC or queue result at {name}")
    writes = trace["prc_completions"][:8]
    frames = samples.get("frame_input", [])[:len(writes)]
    if (len(frames) < 2 or len({row["base"] for row in writes[:len(frames)]}) < 2 or
            len({frame["frame_id"] for frame in frames}) < 2):
        raise ValueError("No rotating PRC buffers and frame IDs")
    last = 0
    for index, (write, frame) in enumerate(zip(writes, frames), 1):
        base = 0x800000000 + int(write["base"], 16)
        planes = [hex(base + off) for off in (0, 0x96000, 0xbb800, 0xc6c00, 0xca800)]
        if (write["completed"] != index or write["sequence"] <= last or
                frame["planes"] != planes or frame["pitch"] != [640, 320, 192, 128, 64] or
                frame["size"] != [[640 >> i, 360 >> i] for i in range(5)]):
            raise ValueError(f"PRC output and native frame {index} disagree")
        last = write["sequence"]


def require_mount(trace):
    """Check both sides of the empty-mount Front exchange in the running CP."""
    cp = trace["cp"]
    steps = ["front_request_irq", "front_request", "front_pin", "front_async",
             "front_record", "front_lens_power", "lens_power_rx", "lens_power_ready"]
    if [hit for hit in cp["first_hits"] if hit in steps] != steps:
        raise ValueError("Incomplete Front request or lens power handshake")
    samples = cp["samples"]
    if (samples.get("front_pin", [])[:1] != [0] or
            samples.get("front_record", [])[:1] != [{"type": 3, "length": 4, "status": 2}] or
            samples.get("front_lens_power", [])[:1] != [0] or
            samples.get("lens_power_rx", [])[:1] != [0] or
            1 not in samples.get("lens_ready", [])):
        raise ValueError("No valid powered-off mount status reaching exposure control")


def require_idt(trace):
    """Verify the CP read the preloaded IDT image and accepted its version."""
    cp = trace["cp"]
    steps = ["idt_address", "idt_version", "idt_init"]
    if (trace.get("idt_sha256") != IDT_DIGEST or
            [hit for hit in cp["first_hits"] if hit in steps] != steps):
        raise ValueError("Missing IDT image or CP version check")
    samples = cp["samples"]
    if (samples.get("idt_address") != ["0x809139000"] or
            samples.get("idt_version") != [{"address": "0x9139000", "header": "0xb03b003d"}] or
            samples.get("idt_init") != [1]):
        raise ValueError("Wrong IDT mapping, header or version result")


def preview_barrier(block, image, base):
    """Decode the same 13 comparisons as CP 0x4fc69c, for the active mask only."""
    program, size, index = unpack_from("<III", block, 0xc)
    command, current, _, target = unpack_from("<4I", block, 0x54)
    state = {"command": hex(command), "current": current, "target": target}
    if not block[8]:
        return state
    if not (index < size and base <= program <= base + len(image) - 2 * size):
        raise ValueError("Preview program outside the pinned CP image")
    mask, = unpack_from("<H", image, program - base + index * 2)
    if not mask & 0x8000:
        raise ValueError("Preview transition has not reached a wait mask")
    requested = unpack_from("<13H", block, 0x18)
    reported = unpack_from("<13H", block, 0x32)
    selected = [i for i in range(13) if mask & (1 << i)]
    state.update(program=hex(program), index=index, mask=hex(mask),
                 channels=[{"channel": i, "requested": hex(requested[i]),
                            "reported": hex(reported[i])} for i in selected],
                 pending=[i for i in selected if requested[i] != reported[i]])
    return state


def opd_sample(read):
    """Read the two SyncOpdController result tails from pinned CP RAM."""
    # 0x91d82c builds the pair. 0x8d2502 selects a result by signed index.
    # The EC memcpy at 0x366b88 copies +0x84c to +0xac1 of its input.
    table, = unpack_from("<I", read(0x14f69f4, 1))
    if table != 0x17410d8:
        return None
    buffers = unpack_from("<II", read(table, 2))
    if buffers != (0x1f3c988, 0x1f3d1f0):
        return None
    selected, = unpack_from("<b", read(0x14f70f0, 1))
    results = []
    for address in buffers:
        tail = read(address + 0x84c, 7)
        results.append({"address": hex(address), "metadata": tail[:16].hex(),
                        "sequence": tail[1], "valid": tail[2],
                        "status": hex(unpack_from("<I", tail, 16)[0])})
    return {"index": selected, "buffers": results}


def capture_sample(read):
    """Snapshot the VD_Root capture descriptor and its selection gates."""
    descriptor = read(0x16126e0, 16)
    flags = read(0x1612b70, 2)
    timing = read(0x1612c00, 4)
    return {"callback": hex(unpack_from("<I", descriptor, 0x30)[0]),
            "busy": unpack_from("<I", descriptor, 0x3c)[0],
            "candidate": flags[2], "marks": [flags[3], flags[5]],
            "countdown": unpack_from("<I", timing)[0], "enabled": timing[13],
            "inhibit": read(0x1a073a4, 1)[3]}


def feed_window(first, counter, require):
    """Distinguish a running source from frames latched before a mode switch."""
    last = counter()
    if require:
        deadline = time.monotonic() + 5
        while last < first + 2:
            if time.monotonic() >= deadline:
                raise ValueError("Fewer than two source frames during the preview sample")
            time.sleep(0.1)
            last = counter()
    return {"first": first, "last": last, "advanced": last - first}


def live_preview(run, require_running_feed=False):
    """Sample RAM and sensor timing without pausing the guest."""
    sys.path.insert(0, str(EMU / "tools"))
    from emu_lib import hmp, hmp_clean_lines
    cmd = (run / "cp/cmd.txt").read_text()
    _, expected, base, _ = IMAGES[-1]
    image = Path(re.search(r"cp-image=([^,]+)", cmd)[1]).read_bytes()
    if sha256(image).hexdigest() != expected:
        raise ValueError("Preview RAM layout requires the 4.00 CP image")
    sock = run / "cp/monitor.sock"

    def read(addr, words):
        lines = hmp_clean_lines(hmp(f"xp /{words}wx 0x{addr:x}", sock))
        values = [int(v, 16) for line in lines for v in line.split()[1:]]
        return pack(f"<{words}I", *values)

    def counter():
        value, = hmp_clean_lines(hmp("qom-get /machine cp-frame-sequence", sock))
        return int(value)

    has_feed = "cp-frame-source=" in cmd
    if require_running_feed and not has_feed:
        raise ValueError("This session was started without --feed")
    first = counter() if has_feed else None
    mask, = hmp_clean_lines(hmp("qom-get /machine cp-frame-events", sock))
    block = read(0x1937d58, 25)
    lens = read(0x18ed744, 16)
    exposure = read(0x1f1b920, 2)
    idt, _, version = unpack_from("<III", read(0x1736130, 3))
    # SyncResMgr resource names come from the table at 0xf328d8.
    rows = {"OPD_CLV": 0x34, "OPD_CAM": 0x35, "FOPD": 0x36, "SA": 0x37, "TOP": 0x39}
    # CP 0x901432 selects one of two sequence/permit pairs. Snapshot
    # 0x1f149f0 + 0xdb1 chooses the pair on each EC calculation.
    pair = 0x1f18c24 if read(0x1f157a0, 1)[1] else 0x1f18c56
    sequence = read(pair & ~3, 1)[pair & 3:]
    latch = read(0x19bbcdc, 1)
    # The 0x93493a worker's shadow descriptor supplies the capture block
    # at +0x64. CP 0x32efee normalizes its +0xf4 byte for EC 0x901642.
    capture, = unpack_from("<I", read(0x1500508, 1))
    if capture != 0x161d230:
        raise ValueError("Preview worker capture descriptor is not initialized")
    return {"frame_events": int(mask), "transition": preview_barrier(block, image, base),
            "transition_words": [hex(w) for w in unpack_from("<25I", block)],
            "lens_state": hex(unpack_from("<I", lens)[0]),
            "lens_substate": hex(unpack_from("<I", lens, 8)[0]),
            "lens_power_ready": read(0x1a041a0, 1)[3],
            "lens_power_requested": lens[0x3a], "lens_power_reported": lens[0x3b],
            "lens_power_retries": unpack_from("<I", read(0x18ed7d8, 1))[0],
            "idt_init": idt, "idt_header": hex(version),
            "idt_sync_state": unpack_from("<I", read(0x19500bc, 1))[0],
            "dfs_state": unpack_from("<I", read(0x1225d5c, 1))[0],
            "dfs_upm_phase": unpack_from("<I", read(0x1970da4, 1))[0],
            "dfs_scu_request": hex(unpack_from("<I", read(0xf1388f54, 1))[0]),
            "dfs_scu_current": unpack_from("<I", read(0xf1388f58, 1))[0],
            "cam_step_enable": read(0x1616f04, 1)[2],
            "idt_resources": {k: read(0x1938cb0 + i * 64, 2)[5] for k, i in rows.items()},
            "capture_queue": capture_sample(read),
            "saip": saip.snapshot(read),
            "opd": opd_sample(read),
            "cam_report": hex(unpack_from("<H", read(0x1612e00, 1))[0]),
            "ec_sequence_address": hex(pair),
            "ec_sequence": sequence[0], "ec_sequence_valid": sequence[1],
            "ec_previous": read(0x1f153c0, 1)[0],
            "ec_changed": read(0x1f149f8, 1)[3],
            "ec_change_latch": latch[0], "ec_wait_count": latch[1],
            "capture_live": read(0x1616fdc, 1)[0],
            "capture_shadow_address": hex(capture + 0xf4),
            "capture_shadow": read(capture + 0xf4, 1)[0],
            "ec_override": read(0x1f1aa1c, 1)[2],
            "ec_snapshot_ready": read(0x1f152ec, 1)[0],
            "ec_ready": read(0x1f1c21c, 1)[0],
            "ec_internal": hex(unpack_from("<H", exposure)[0]),
            "ec_mount_ready": read(0x1f1cb04, 1)[2],
            "ec_request": hex(unpack_from("<H", read(0x1610ddc, 1), 2)[0]),
            "ec_latch": hex(unpack_from("<H", read(0x1f20c94, 1), 2)[0]),
            "ec_report": hex(unpack_from("<H", read(0x1613d98, 1))[0]),
            "ec_hs_count": unpack_from("<H", read(0x1f2063c, 1), 2)[0],
            "fdt_mode": read(0x19500b8, 1)[0],
            "iif_control": [hex(unpack_from("<I", read(0xf3480000 + offset, 1))[0])
                            for offset in (0, 0x10, 0x50)] if has_feed else None,
            "feed_window": feed_window(first, counter, require_running_feed) if has_feed else None,
            "cp_exception": cp_exception(run)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("build")
    preview = actions.add_parser("preview", help="Sample the live CP preview transition over local HMP")
    preview.add_argument("run", type=Path)
    preview.add_argument("--require-running-feed", action="store_true",
                         help="Require two new source ticks during this live sample")
    read = actions.add_parser("report")
    read.add_argument("trace", type=Path)
    read.add_argument("--run", type=Path, help="Matching paired VM run directory")
    read.add_argument("--require-load", action="store_true", help="Fail unless the paired load succeeded")
    read.add_argument("--require-power-down", action="store_true",
                      help="Require successful dictionary registration and CP PowerDown")
    read.add_argument("--require-af-keys", action="store_true",
                      help="Also require CP AF-ON and half-press interrupts with both levels")
    read.add_argument("--require-frame-clock", action="store_true",
                      help="Require IIF interrupt service and a released VD_CamOut wait")
    read.add_argument("--require-dfs", action="store_true",
                      help="Require a matching SCU mode, native fixed notification and capture continuation")
    read.add_argument("--require-camcore", action="store_true",
                      help="Require repeated native L0 delivery without layer errors or a CP stop")
    read.add_argument("--require-bird-command", action="store_true",
                      help="Verify the Bird setting, frame, three slot 7 calls and peak command")
    read.add_argument("--require-mixed", type=Path, metavar="JSON",
                      help="Match the eye and body readbacks of a combined job to its worker report")
    read.add_argument("--require-bird-eye", action="store_true",
                      help="Require a valid Bird eye in the first CP publication after --require-xed")
    read.add_argument("--require-bird-shift", type=Path, metavar="SECOND_JSON",
                      help="Verify the next eye moved by the exact horizontal translation in --require-feed")
    read.add_argument("--require-xed", type=Path, metavar="JSON",
                      help="Verify the first Bird readback and successful CP result callback")
    read.add_argument("--require-detector-command", action="store_true",
                      help="Verify the second wake, frame and detector-list.bin launch after --require-scene")
    read.add_argument("--require-scene", type=Path, metavar="JSON",
                      help="Check graph 4 against a native_scene execution after --require-sema")
    read.add_argument("--require-sema", type=Path, metavar="JSON",
                      help="Check the paired mask transfer against a native_sema execution report")
    read.add_argument("--require-adam-command", action="store_true",
                      help="Require the segmentation list, SSI transfer and launch strobe")
    read.add_argument("--require-adam-frame", action="store_true",
                      help="Require the CP frame copy and a byte-identical image in Adam RAM")
    read.add_argument("--require-wake", action="store_true",
                      help="Require Adam PowerDown and the first frame-triggered GPIO wake")
    read.add_argument("--require-prc", action="store_true",
                      help="Require CamCore, PRC completion and matching native frame descriptors")
    read.add_argument("--require-saip", action="store_true",
                      help="Require a paired-line destination and matching native SaipDnb conversion")
    read.add_argument("--require-opd-job", action="store_true",
                      help="Require native OPD dispatch and a device grid write in --run")
    read.add_argument("--require-opd-stream", action="store_true",
                      help="Require distinct raw grids at CP decode and repeated publication")
    read.add_argument("--require-feed", type=Path, metavar="FILE",
                      help="Require native frame progress and matching first two RGB24 feed frames")
    read.add_argument("--require-mount", action="store_true",
                      help="Require Front async status and native empty-mount readiness")
    read.add_argument("--require-idt", action="store_true",
                      help="Require the 4.00 IDT preload and native version check")
    options = parser.parse_args()
    if options.action == "build":
        build()
    elif options.action == "preview":
        print(json.dumps(live_preview(options.run, options.require_running_feed), indent=2))
    else:
        trace = report(options.trace, options.run)
        if options.require_af_keys:
            require_af_keys(trace)
        elif options.require_power_down:
            require_power_down(trace)
        elif options.require_load:
            require_load(trace)
        if options.require_mixed and not options.require_xed:
            parser.error("--require-mixed requires --require-xed")
        if options.require_bird_shift and not (options.require_bird_eye and options.require_feed):
            parser.error("--require-bird-shift requires --require-bird-eye and --require-feed")
        if options.require_bird_eye and not options.require_xed:
            parser.error("--require-bird-eye requires --require-xed")
        if (options.require_bird_command or options.require_xed) and not options.require_scene:
            parser.error("Bird verification requires --require-scene")
        if options.require_detector_command and not options.require_scene:
            parser.error("--require-detector-command requires --require-scene")
        if options.require_scene and not options.require_sema:
            parser.error("--require-scene requires --require-sema")
        if options.require_sema:
            require_sema(trace, json.loads(options.require_sema.read_text()))
            if options.require_scene:
                require_scene(trace, json.loads(options.require_scene.read_text()))
            if options.require_bird_command or options.require_xed:
                trace["bird"] = bird_list.verify_capture(trace, options.trace)
            if options.require_xed:
                execution = json.loads(options.require_xed.read_text())
                bird_list.require_delivery(trace, execution)
                trace["bird"]["cp_result"] = hex(require_destination(
                    trace, execution, 12, "0xfff0000", 0x520))
                if options.require_mixed:
                    trace["bird"]["mixed"] = bird_list.require_mixed(
                        trace, json.loads(options.require_mixed.read_text()))
                if options.require_bird_eye:
                    trace["bird"]["published"] = bird_list.require_eye(trace)
                if options.require_bird_shift:
                    trace["bird"]["shift"] = bird_list.require_shift(
                        trace, execution, json.loads(options.require_bird_shift.read_text()), options.require_feed)
            if options.require_detector_command:
                trace["detector"] = detector_list.verify_capture(
                    trace, (options.trace / "detector-list.bin").read_bytes())
        elif options.require_adam_command:
            require_adam_command(trace)
        elif options.require_adam_frame:
            require_adam_frame(trace)
        elif options.require_wake:
            require_wake(trace)
        if options.require_frame_clock:
            require_frame_clock(trace)
        if options.require_dfs:
            require_dfs(trace)
        if options.require_prc:
            require_prc(trace)
        elif options.require_camcore:
            require_camcore(trace)
        if options.require_saip:
            require_saip(trace)
        if options.require_opd_stream:
            require_opd_stream(trace)
        elif options.require_opd_job:
            require_opd_job(trace)
        if options.require_feed:
            require_feed(trace, options.require_feed)
        if options.require_mount:
            require_mount(trace)
        if options.require_idt:
            require_idt(trace)
        print(json.dumps(trace, indent=2))
