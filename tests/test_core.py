# -*- coding: utf-8 -*-
"""Core logic tests for BananaDoctor (no real disk access)."""
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bananadoctor as bd


def build_fake_gpt(source_last_usable=2000):
    num, esz, hsz = 128, 128, 92
    hdr = bytearray(512)
    hdr[0:8] = b"EFI PART"
    struct.pack_into("<I", hdr, 8, 0x10000)
    struct.pack_into("<I", hdr, 12, hsz)
    struct.pack_into("<Q", hdr, 24, 1)
    struct.pack_into("<Q", hdr, 32, source_last_usable + 34)
    struct.pack_into("<Q", hdr, 40, 34)
    struct.pack_into("<Q", hdr, 48, source_last_usable)
    hdr[56:72] = uuid.uuid4().bytes_le
    struct.pack_into("<Q", hdr, 72, 2)
    struct.pack_into("<I", hdr, 80, num)
    struct.pack_into("<I", hdr, 84, esz)
    ents = bytearray(num * esz)

    def add(i, first, last, name):
        e = bytearray(esz)
        e[0:16] = b"\x11" * 16
        struct.pack_into("<QQ", e, 32, first, last)
        e[56:56 + len(name) * 2] = name.encode("utf-16-le")
        ents[i * esz:(i + 1) * esz] = e

    add(0, 100, 199, "BANANA-BOOT")
    add(1, 200, 299, "banana-root-a")
    add(2, 300, 399, "banana-root-b")
    add(3, 400, source_last_usable, "banana-data")
    struct.pack_into("<I", hdr, 88, zlib.crc32(bytes(ents)) & 0xFFFFFFFF)
    struct.pack_into("<I", hdr, 16, 0)
    struct.pack_into("<I", hdr, 16, zlib.crc32(bytes(hdr[:hsz])) & 0xFFFFFFFF)

    memory = bytearray((source_last_usable + 34) * 512)
    memory[512:1024] = hdr
    memory[1024:1024 + len(ents)] = ents

    def reader(off, size):
        return bytes(memory[off:off + size])

    return hdr, ents, reader


def verify_header(hdr):
    hsz = struct.unpack_from("<I", hdr, 12)[0]
    stored = struct.unpack_from("<I", hdr, 16)[0]
    tmp = bytearray(hdr[:hsz])
    tmp[16:20] = b"\x00" * 4
    return (zlib.crc32(bytes(tmp)) & 0xFFFFFFFF) == stored, stored


def build_gpt_card(total=4096, header_ent_lba=2, corrupt_lba2=False):
    """Synthetic whole-card GPT memory image.

    Primary header @LBA1, entry array @LBA2, backup entries @ (last_usable+1),
    backup header @ (total-1). Returns (mem, entries_bytes).
    """
    num, esz, hsz = 128, 128, 92
    ent_bytes = num * esz
    ent_sectors = (ent_bytes + 511) // 512
    last_usable = total - 2 - ent_sectors
    b_ent_lba = last_usable + 1
    ents = bytearray(ent_bytes)

    def add(i, first, last, name):
        e = bytearray(esz)
        e[0:16] = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le
        e[16:32] = uuid.uuid4().bytes_le
        struct.pack_into("<QQQ", e, 32, first, last, 0)
        e[56:56 + len(name) * 2] = name.encode("utf-16-le")
        ents[i * esz:(i + 1) * esz] = e

    add(0, 100, 199, "boot")
    add(1, 200, 299, "banana-root-a")
    add(2, 300, 399, "banana-root-b")
    add(3, 400, 1000, "banana-data")
    ecrc = zlib.crc32(bytes(ents)) & 0xFFFFFFFF
    guid = uuid.uuid4().bytes_le

    def hdr(cur, alt, ent_lba):
        h = bytearray(512)
        h[0:8] = b"EFI PART"
        struct.pack_into("<I", h, 8, 0x10000)
        struct.pack_into("<I", h, 12, hsz)
        struct.pack_into("<QQQQ", h, 24, cur, alt, 34, last_usable)
        h[56:72] = guid
        struct.pack_into("<Q", h, 72, ent_lba)
        struct.pack_into("<III", h, 80, num, esz, ecrc)
        struct.pack_into("<I", h, 16, 0)
        struct.pack_into("<I", h, 16, zlib.crc32(bytes(h[:hsz])) & 0xFFFFFFFF)
        return h

    mem = bytearray(total * 512)
    mem[512:1024] = hdr(1, total - 1, header_ent_lba)
    mem[1024:1024 + ent_bytes] = ents
    if corrupt_lba2:
        for k in range(1024, 1024 + ent_bytes):
            mem[k] ^= 0x5A
    mem[b_ent_lba * 512:b_ent_lba * 512 + ent_bytes] = ents
    mem[(total - 1) * 512:total * 512] = hdr(total - 1, 1, b_ent_lba)
    return mem, bytes(ents)


def mem_reader(mem):
    def rd(fd, off, size):
        if off < 0 or off + size > len(mem):
            raise IOError("out of range")
        return bytes(mem[off:off + size])
    return rd


def build_fake_raw_image(path, with_data_part=False, total_sectors=20000,
                         bootloader=True, data_first=1300):
    """Synthetic raw system-region image: 3 system partitions (+ optional data)."""
    num, esz, hsz = 128, 128, 92
    last_usable = total_sectors - 34
    hdr = bytearray(512)
    hdr[0:8] = b"EFI PART"
    struct.pack_into("<I", hdr, 8, 0x10000)
    struct.pack_into("<I", hdr, 12, hsz)
    struct.pack_into("<Q", hdr, 24, 1)
    struct.pack_into("<Q", hdr, 32, total_sectors - 1)
    struct.pack_into("<Q", hdr, 40, 34)
    struct.pack_into("<Q", hdr, 48, last_usable)
    hdr[56:72] = uuid.uuid4().bytes_le
    struct.pack_into("<Q", hdr, 72, 2)
    struct.pack_into("<I", hdr, 80, num)
    struct.pack_into("<I", hdr, 84, esz)
    ents = bytearray(num * esz)

    def add(i, first, last, name):
        e = bytearray(esz)
        e[0:16] = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le if name == "boot" \
            else uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
        struct.pack_into("<QQ", e, 32, first, last)
        e[56:56 + len(name) * 2] = name.encode("utf-16-le")
        ents[i * esz:(i + 1) * esz] = e

    add(0, 1000, 1099, "boot")
    add(1, 1100, 1199, "banana-root-a")
    add(2, 1200, 1299, "banana-root-b")
    if with_data_part:
        add(3, data_first, data_first + 999, "banana-data")
    struct.pack_into("<I", hdr, 88, zlib.crc32(bytes(ents)) & 0xFFFFFFFF)
    struct.pack_into("<I", hdr, 16, 0)
    struct.pack_into("<I", hdr, 16, zlib.crc32(bytes(hdr[:hsz])) & 0xFFFFFFFF)

    data = bytearray(total_sectors * 512)
    data[512:1024] = hdr
    data[1024:1024 + len(ents)] = ents
    if bootloader:
        data[64 * 512:64 * 512 + 4] = b"RKNS"
        data[16384 * 512:16384 * 512 + 4] = b"\xd0\x0d\xfe\xed"
    with open(path, "wb") as f:
        f.write(data)
    return path


class TestGpt(unittest.TestCase):
    def test_parse_gpt_reader(self):
        _, _, reader = build_fake_gpt()
        gpt = bd.parse_gpt_reader(reader)
        self.assertEqual(len(gpt["parts"]), 4)
        self.assertEqual(bd.find_part(gpt, "banana-data"), 3)
        self.assertEqual(bd.gpt_entries_sectors(gpt), 32)

    def test_entries_crc_detects_corruption(self):
        hdr, ents, _ = build_fake_gpt()
        bad = bytearray((2000 + 34) * 512)
        bad[512:1024] = hdr
        bad[1024:1024 + len(ents)] = ents
        bad[1024 + 200] ^= 0xFF

        def bad_reader(off, size):
            return bytes(bad[off:off + size])

        with self.assertRaises(RuntimeError):
            bd.parse_gpt_reader(bad_reader)


class TestRepairRawImage(unittest.TestCase):
    def setUp(self):
        fd, self.tmp = tempfile.mkstemp(suffix=".img")
        os.close(fd)
        build_fake_raw_image(self.tmp)

    def tearDown(self):
        try:
            os.remove(self.tmp)
        except OSError:
            pass

    def test_inspect_raw_image(self):
        info = bd.inspect_raw_image(self.tmp)
        self.assertEqual(info["data_first_lba"], 1300)
        self.assertEqual(info["payload_bytes"], 1300 * 512)
        self.assertTrue(info["has_bootloader"])
        self.assertEqual([p["name"] for p in info["partitions"]],
                         ["boot", "banana-root-a", "banana-root-b"])

    def test_inspect_rejects_missing_bootloader(self):
        bad = self.tmp + ".noboot.img"
        try:
            build_fake_raw_image(bad, bootloader=False)
            with self.assertRaises(RuntimeError) as cm:
                bd.inspect_raw_image(bad)
            self.assertIn("引导程序", str(cm.exception))
        finally:
            if os.path.exists(bad):
                os.remove(bad)

    def test_inspect_rejects_non_banana_gpt(self):
        bad = self.tmp + ".other.img"
        try:
            total = 20000
            hdr = bytearray(512)
            hdr[0:8] = b"EFI PART"
            struct.pack_into("<I", hdr, 12, 92)
            struct.pack_into("<Q", hdr, 24, 1)
            struct.pack_into("<Q", hdr, 48, total - 34)
            hdr[56:72] = uuid.uuid4().bytes_le
            struct.pack_into("<Q", hdr, 72, 2)
            struct.pack_into("<I", hdr, 80, 128)
            struct.pack_into("<I", hdr, 84, 128)
            ents = bytearray(128 * 128)
            e = bytearray(128)
            e[0:16] = b"\x11" * 16
            struct.pack_into("<QQ", e, 32, 1000, 1099)
            e[56:56 + 8] = "boot".encode("utf-16-le")
            ents[0:128] = e
            struct.pack_into("<I", hdr, 88, zlib.crc32(bytes(ents)) & 0xFFFFFFFF)
            struct.pack_into("<I", hdr, 16, zlib.crc32(bytes(hdr[:92])) & 0xFFFFFFFF)
            data = bytearray(total * 512)
            data[512:1024] = hdr
            data[1024:1024 + 128 * 128] = ents
            data[64 * 512:64 * 512 + 4] = b"RKNS"
            data[16384 * 512:16384 * 512 + 4] = b"\xd0\x0d\xfe\xed"
            with open(bad, "wb") as f:
                f.write(data)
            with self.assertRaises(RuntimeError) as cm:
                bd.inspect_raw_image(bad)
            self.assertIn("BananaOS", str(cm.exception))
        finally:
            if os.path.exists(bad):
                os.remove(bad)

    def test_inspect_rejects_random_file(self):
        bad = self.tmp + ".txt"
        try:
            with open(bad, "wb") as f:
                f.write(b"hello" * 100)
            with self.assertRaises(RuntimeError):
                bd.inspect_raw_image(bad)
        finally:
            if os.path.exists(bad):
                os.remove(bad)

    def test_build_repair_gpt_creates_data_partition(self):
        info = bd.inspect_raw_image(self.tmp)
        target_total = 5000
        guid = uuid.uuid4().bytes_le
        ad = bd.build_repair_gpt(info["gpt"], target_total, guid, 1300)
        self.assertEqual(ad["data_part_no"], 4)
        self.assertTrue(ad["data_created"])
        self.assertEqual(ad["last_usable"], target_total - 34)
        self.assertEqual(struct.unpack_from("<Q", ad["entries"], 3 * 128 + 32)[0], 1300)
        self.assertEqual(struct.unpack_from("<Q", ad["entries"], 3 * 128 + 40)[0], target_total - 34)
        self.assertEqual(ad["entries"][3 * 128:3 * 128 + 16], bd.DATA_TYPE_GUID)
        self.assertEqual(bd.DATA_TYPE_GUID,
                         uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le)
        self.assertEqual(ad["entries"][3 * 128:3 * 128 + 16],
                         ad["entries"][0:16])
        name = ad["entries"][3 * 128 + 56:3 * 128 + 128].decode("utf-16-le").split("\x00")[0]
        self.assertEqual(name, "banana-data")
        ok, _ = verify_header(ad["primary"])
        self.assertTrue(ok, "primary header CRC invalid")
        ok, _ = verify_header(ad["backup"])
        self.assertTrue(ok, "backup header CRC invalid")
        self.assertEqual(ad["primary"][56:72], guid)
        self.assertEqual(ad["backup"][56:72], guid)
        self.assertEqual(ad["entries"][0:16], info["gpt"]["entries"][0:16])

    def test_build_repair_gpt_resizes_existing_data(self):
        with_data = self.tmp + ".data.img"
        try:
            build_fake_raw_image(with_data, with_data_part=True)
            info = bd.inspect_raw_image(with_data)
            self.assertEqual(info["data_first_lba"], 1300)
            ad = bd.build_repair_gpt(info["gpt"], 6000, uuid.uuid4().bytes_le, 1300)
            self.assertFalse(ad["data_created"])
            self.assertEqual(ad["data_part_no"], 4)
            self.assertEqual(struct.unpack_from("<Q", ad["entries"], 3 * 128 + 40)[0], 6000 - 34)
        finally:
            if os.path.exists(with_data):
                os.remove(with_data)

    def test_build_repair_gpt_rejects_too_small_target(self):
        info = bd.inspect_raw_image(self.tmp)
        with self.assertRaises(RuntimeError):
            bd.build_repair_gpt(info["gpt"], 1400, uuid.uuid4().bytes_le, 1300)

    def test_existing_exfat_data_detection(self):
        dst = {"partitions": [{"fs": "exfat", "offset": 1300 * 512, "label": "BANANA"}]}
        self.assertTrue(bd._existing_exfat_data(dst, 1300))
        self.assertFalse(bd._existing_exfat_data(
            {"partitions": [{"fs": "exfat", "offset": 1300 * 512}]}, 999))
        self.assertFalse(bd._existing_exfat_data(
            {"partitions": [{"fs": "ntfs", "offset": 1300 * 512}]}, 1300))
        self.assertFalse(bd._existing_exfat_data({"partitions": []}, 1300))
        self.assertFalse(bd._existing_exfat_data({}, 1300))

    def test_api_raw_info(self):
        res = bd.api_raw_info(self.tmp)
        self.assertTrue(res["ok"])
        self.assertEqual(res["info"]["payload_mb"], round(1300 * 512 / 1048576.0, 1))
        self.assertEqual(len(res["info"]["partitions"]), 3)
        self.assertFalse(bd.api_raw_info("")["ok"])

    def test_api_start_repair_rejects_non_removable(self):
        disks = [{"number": 1, "model": "HDD", "size": 10 ** 12, "system": False, "boot": False,
                  "removable": False, "partitions": []}]
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=disks):
            res = bd.api_start({"kind": "repair", "dst": 1, "path": self.tmp})
        self.assertFalse(res["ok"])
        self.assertIn("USB/SD", res["error"])

    def test_api_start_repair_rejects_system_disk(self):
        disks = [{"number": 0, "model": "SSD", "size": 10 ** 12, "system": True, "boot": True,
                  "removable": True, "partitions": []}]
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=disks):
            res = bd.api_start({"kind": "repair", "dst": 0, "path": self.tmp})
        self.assertFalse(res["ok"])
        self.assertIn("系统盘", res["error"])

    def test_api_start_repair_rejects_too_small_card(self):
        disks = [{"number": 3, "model": "TF", "size": (1300 + 2048 + 30) * 512,
                  "system": False, "boot": False, "removable": True, "partitions": []}]
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=disks):
            res = bd.api_start({"kind": "repair", "dst": 3, "path": self.tmp})
        self.assertFalse(res["ok"])
        self.assertIn("容量太小", res["error"])

    def test_api_start_repair_rejects_missing_path(self):
        disks = [{"number": 3, "model": "TF", "size": 32 * 1024 ** 3,
                  "system": False, "boot": False, "removable": True, "partitions": []}]
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=disks):
            res = bd.api_start({"kind": "repair", "dst": 3, "path": ""})
        self.assertFalse(res["ok"])
        self.assertIn("原始系统镜像", res["error"])

    def test_api_start_runs_repair_job(self):
        disks = [{"number": 3, "model": "TF", "size": 64 * 1024 ** 3,
                  "system": False, "boot": False, "removable": True, "partitions": []}]
        captured = {}

        def fake_repair(job, path, dst, fmt):
            captured.update(path=path, dst=dst["number"], fmt=fmt)
            return {"mode": "repair", "target_disk": dst["number"], "data_preserved": True,
                    "data_part_no": 4}

        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=disks), \
             mock.patch.object(bd, "op_repair", side_effect=fake_repair):
            try:
                res = bd.api_start({"kind": "repair", "dst": 3, "path": self.tmp, "format": True})
                self.assertTrue(res["ok"])
                self.assertEqual(res["job"]["kind"], "repair")
                for _ in range(100):
                    if bd.JOB is not None and bd.JOB.state != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(bd.JOB.state, "done")
                self.assertEqual(captured["dst"], 3)
                self.assertTrue(captured["fmt"])
                self.assertEqual(os.path.normcase(captured["path"]),
                                 os.path.normcase(os.path.abspath(self.tmp)))
            finally:
                bd.JOB = None


class TestDiskpartErrors(unittest.TestCase):
    def test_benign_online_message_is_not_an_error(self):
        out = (
            "Microsoft DiskPart 版本 10.0.28000.1896\r\n"
            "磁盘 3 现在是所选磁盘。\r\n"
            "已成功清除磁盘属性。\r\n"
            "虚拟磁盘服务错误:\r\n"
            "该磁盘已联机。\r\n"
            "DiskPart 成功地清除了磁盘。\r\n"
        )
        self.assertFalse(bd._dp_has_error(out))

    def test_benign_english_message_is_not_an_error(self):
        out = "Virtual Disk Service error:\nThe disk is already online.\nDiskPart succeeded in cleaning the disk.\n"
        self.assertFalse(bd._dp_has_error(out))

    def test_real_errors_are_still_detected(self):
        self.assertTrue(bd._dp_has_error("虚拟磁盘服务错误:\r\n该磁盘受写保护。\r\n"))
        self.assertTrue(bd._dp_has_error("Virtual Disk Service error:\nThe disk is write-protected.\n"))
        self.assertTrue(bd._dp_has_error("拒绝访问。"))
        self.assertTrue(bd._dp_has_error("DiskPart 在处理错误时遇到错误。"))
        self.assertFalse(bd._dp_has_error("DiskPart 成功地清除了磁盘。"))


class TestDiskState(unittest.TestCase):
    class FakeJob:
        def __init__(self):
            self.cancel_event = threading.Event()
            self.logs = []

        def log(self, msg):
            self.logs.append(msg)

        def progress(self, **kw):
            pass

    def test_disk_attr_parses_get_disk_output(self):
        with mock.patch.object(bd, "run_powershell", return_value="1,0\r\n"):
            self.assertEqual(bd._disk_attr(3), (True, False))
        with mock.patch.object(bd, "run_powershell", return_value="0,1\n"):
            self.assertEqual(bd._disk_attr(3), (False, True))
        with mock.patch.object(bd, "run_powershell", side_effect=RuntimeError("x")):
            self.assertEqual(bd._disk_attr(3), (None, None))

    def test_ensure_online_raises_when_still_offline(self):
        with mock.patch.object(bd, "_disk_attr", return_value=(True, False)), \
             mock.patch.object(bd, "_diskpart", return_value="虚拟磁盘服务错误:\r\n找不到对象。\r\n"), \
             mock.patch.object(bd, "run_powershell", side_effect=RuntimeError("denied")), \
             mock.patch.object(bd.time, "sleep", return_value=None):
            with self.assertRaises(RuntimeError) as cm:
                bd._ensure_disk_online(2, self.FakeJob())
        self.assertIn("脱机", str(cm.exception))


class TestWriteOrdering(unittest.TestCase):
    """The payload's own primary GPT must not reach the disk before the adapted one."""

    class FakeJob:
        def __init__(self):
            self.cancel_event = threading.Event()
            self.logs = []

        def log(self, msg):
            self.logs.append(msg)

        def progress(self, **kw):
            pass

    def test_mask_primary_gpt(self):
        end = bd.GPT_PRIMARY_AREA_END
        self.assertEqual(end, 34 * 512)
        data = bytes((i % 251) for i in range(256 * 1024))
        m = bd._mask_primary_gpt(0, data)
        self.assertEqual(m[:512], data[:512])
        self.assertEqual(m[512:end], b"\x00" * (end - 512))
        self.assertEqual(m[end:], data[end:])
        self.assertEqual(bd._mask_primary_gpt(1024 * 1024, b"z" * 4096), b"z" * 4096)
        off = end - 1024
        p = bd._mask_primary_gpt(off, b"q" * 4096)
        self.assertEqual(p[:1024], b"\x00" * 1024)
        self.assertEqual(p[1024:], b"q" * 3072)

    def test_verify_region_ignores_primary_gpt_area(self):
        job = self.FakeJob()
        a = bytearray(b"A" * (32768 * 512))
        a[16384 * 512:16384 * 512 + 4] = b"\xd0\x0d\xfe\xed"
        b = bytearray(a)
        b[512:bd.GPT_PRIMARY_AREA_END] = b"\x00" * (bd.GPT_PRIMARY_AREA_END - 512)
        b[440:444] = b"\x78\x77\xc1\x4e"
        with mock.patch.object(bd, "read_exact_at", return_value=bytes(b)):
            bd.verify_region_bytes(job, bytes(a), 1, "引导区")
        self.assertTrue(any("逐字节校验一致" in l for l in job.logs))
        b[1024 * 1024] ^= 0xFF
        with mock.patch.object(bd, "read_exact_at", return_value=bytes(b)):
            with self.assertRaises(RuntimeError) as cm:
                bd.verify_region_bytes(job, bytes(a), 1, "引导区")
        self.assertIn("0x100000", str(cm.exception))

    def test_write_image_payload_masks_gpt(self):
        tmp = tempfile.mktemp(suffix=".img")
        payload = bytes((i % 251) for i in range(96 * 1024))
        with open(tmp, "wb") as f:
            f.write(payload)
        writes = []

        def fake_write(fd, off, data):
            writes.append((off, bytes(data)))

        try:
            job = self.FakeJob()
            with mock.patch.object(bd, "write_exact_at", side_effect=fake_write):
                bd._write_image_payload(job, tmp, 1, len(payload), 0, 100,
                                        dst_label="目标卡 3", src_offset=0)
        finally:
            os.remove(tmp)
        dest = bytearray(len(payload))
        for off, data in writes:
            dest[off:off + len(data)] = data
        end = bd.GPT_PRIMARY_AREA_END
        self.assertEqual(dest[:512], payload[:512])
        self.assertEqual(bytes(dest[512:end]), b"\x00" * (end - 512))
        self.assertEqual(bytes(dest[end:]), payload[end:])

    def test_write_retry_reopens_disk(self):
        job = self.FakeJob()
        calls = {"n": 0}

        def fake_write(fd, off, data):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError(9, "Bad file descriptor")

        def fake_reopen(fd, n, write):
            return 99

        with mock.patch.object(bd, "write_exact_at", side_effect=fake_write), \
             mock.patch.object(bd, "_reopen_disk", side_effect=fake_reopen), \
             mock.patch.object(bd.time, "sleep", return_value=None):
            _, fd = bd._io_with_retry(job, 2, 3, True, "写入目标卡 3",
                                      lambda f: bd.write_exact_at(f, 0, b"x"))
        self.assertEqual(fd, 99)
        self.assertEqual(calls["n"], 2)


class TestPrimaryGptHeader(unittest.TestCase):
    TOTAL = 4096

    def test_analyze_healthy(self):
        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=2)
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertIsNone(rep["issue"])
        self.assertFalse(rep["fixable"])
        self.assertTrue(rep["primary"]["valid"])
        self.assertTrue(rep["backup"]["valid"])
        self.assertEqual(rep["primary"]["ent_lba"], 2)
        self.assertEqual(rep["ent_at_header_lba_crc"], rep["expected_crc"])
        self.assertIn("正常", rep["message"])

    def test_analyze_detects_wrong_entry_pointer(self):
        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=18733)
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertEqual(rep["issue"], "ent_lba")
        self.assertTrue(rep["fixable"])
        self.assertEqual(rep["fix_lba"], 2)
        self.assertEqual(rep["primary"]["ent_lba"], 18733)
        self.assertTrue(rep["primary"]["crc_ok"])
        self.assertIsNone(rep["ent_at_header_lba_crc"])
        self.assertEqual(rep["ent_at_lba2_crc"], rep["expected_crc"])
        self.assertTrue(rep["backup"]["valid"])
        self.assertIn("18733", rep["message"])
        self.assertIn("LBA 2", rep["message"])

    def test_fixed_header_changes_only_pointer_and_crc(self):
        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=18733)
        raw = bytes(mem[512:1024])
        fixed = bd.build_fixed_primary_header(raw, 2)
        self.assertEqual(len(fixed), 512)
        self.assertEqual(struct.unpack_from("<Q", fixed, 72)[0], 2)
        ok, _ = verify_header(fixed)
        self.assertTrue(ok)
        diff = [i for i in range(512) if raw[i] != fixed[i]]
        for i in diff:
            self.assertTrue(16 <= i < 20 or 72 <= i < 80, i)
        mem[512:1024] = fixed
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertIsNone(rep["issue"])

    def test_unfixable_when_lba2_entries_corrupt(self):
        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=18733, corrupt_lba2=True)
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertEqual(rep["issue"], "other")
        self.assertFalse(rep["fixable"])
        self.assertIsNone(rep["fix_lba"])

    def test_bad_signature_or_header_crc_not_fixable(self):
        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=2)
        mem[512:520] = b"XXXXXXXX"
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertFalse(rep["fixable"])
        self.assertIn("签名", rep["message"])

        mem, _ = build_gpt_card(self.TOTAL, header_ent_lba=18733)
        mem[512 + 60] ^= 0xFF           # break header CRC (inside 92-byte header)
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, self.TOTAL)
        self.assertFalse(rep["fixable"])
        self.assertIn("CRC", rep["message"])

    def test_build_fixed_header_rejects_garbage(self):
        with self.assertRaises(RuntimeError):
            bd.build_fixed_primary_header(b"x" * 512, 2)
        mem, _ = build_gpt_card(self.TOTAL)
        with self.assertRaises(RuntimeError):
            bd.build_fixed_primary_header(bytes(mem[512:1024]), 0)

    def _run_op(self, mem, total):
        writes = []

        def fake_write(fd, off, data):
            writes.append((off, bytes(data)))
            mem[off:off + len(data)] = data

        job = bd.Job("gptfix", "t")
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "open_disk", return_value=9999), \
             mock.patch.object(bd, "disk_length_bytes", return_value=total * 512), \
             mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)), \
             mock.patch.object(bd, "write_exact_at", side_effect=fake_write), \
             mock.patch.object(bd.os, "close"), mock.patch.object(bd.os, "fsync"):
            res = bd.op_fix_primary_gpt(job, {"number": 3, "model": "TF", "size": total * 512})
        return res, writes, job

    def test_op_fix_writes_only_lba1(self):
        total = self.TOTAL
        mem, ents = build_gpt_card(total, header_ent_lba=18733)
        backup_before = bytes(mem[(total - 1) * 512:])
        ents_before = bytes(mem[1024:1024 + len(ents)])
        res, writes, job = self._run_op(mem, total)
        self.assertTrue(res["changed"])
        self.assertEqual(res["old_ent_lba"], 18733)
        self.assertEqual(res["new_ent_lba"], 2)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][0], 512)
        self.assertEqual(len(writes[0][1]), 512)
        self.assertEqual(struct.unpack_from("<Q", mem, 512 + 72)[0], 2)
        ok, _ = verify_header(bytes(mem[512:1024]))
        self.assertTrue(ok)
        self.assertEqual(bytes(mem[(total - 1) * 512:]), backup_before)
        self.assertEqual(bytes(mem[1024:1024 + len(ents)]), ents_before)
        with mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)):
            rep = bd.analyze_primary_gpt(None, total)
        self.assertIsNone(rep["issue"])
        self.assertTrue(any("逐字节" in l or "回读校验通过" in l for l in job.logs))

    def test_op_fix_healthy_card_is_noop(self):
        total = self.TOTAL
        mem, _ = build_gpt_card(total, header_ent_lba=2)
        snapshot = bytes(mem)
        res, writes, job = self._run_op(mem, total)
        self.assertFalse(res["changed"])
        self.assertEqual(writes, [])
        self.assertEqual(bytes(mem), snapshot)

    def test_op_fix_unfixable_raises_without_write(self):
        total = self.TOTAL
        mem, _ = build_gpt_card(total, header_ent_lba=18733, corrupt_lba2=True)
        snapshot = bytes(mem)
        with self.assertRaises(RuntimeError):
            self._run_op(mem, total)
        self.assertEqual(bytes(mem), snapshot)

    def test_api_gpt_check(self):
        total = self.TOTAL
        mem, _ = build_gpt_card(total, header_ent_lba=18733)
        disk = {"number": 3, "model": "TF", "size": total * 512, "system": False,
                "boot": False, "removable": True, "partitions": []}
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=[disk]), \
             mock.patch.object(bd, "open_disk", return_value=9999), \
             mock.patch.object(bd, "disk_length_bytes", return_value=total * 512), \
             mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)), \
             mock.patch.object(bd.os, "close"):
            res = bd.api_gpt_check(3)
        self.assertTrue(res["ok"])
        self.assertTrue(res["report"]["fixable"])
        self.assertEqual(res["report"]["disk"], 3)
        self.assertEqual(res["report"]["ent_at_lba2_crc"], res["report"]["expected_crc"])

        with mock.patch.object(bd, "is_admin", return_value=False):
            res = bd.api_gpt_check(3)
        self.assertFalse(res["ok"])
        self.assertIn("管理员", res["error"])

        sysdisk = dict(disk, number=0, system=True, boot=True)
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=[sysdisk]):
            res = bd.api_gpt_check(0)
        self.assertFalse(res["ok"])
        self.assertIn("系统盘", res["error"])

        fixed_disk = dict(disk, removable=False)
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=[fixed_disk]):
            res = bd.api_gpt_check(3)
        self.assertFalse(res["ok"])
        self.assertIn("USB/SD", res["error"])
        self.assertFalse(bd.api_gpt_check(77)["ok"])

    def test_api_start_gptfix_runs_job(self):
        total = self.TOTAL
        mem, _ = build_gpt_card(total, header_ent_lba=18733)
        disk = {"number": 3, "model": "TF", "size": total * 512, "system": False,
                "boot": False, "removable": True, "partitions": []}
        captured = {}

        def fake_fix(job, dst):
            captured["dst"] = dst["number"]
            return {"mode": "gptfix", "changed": True, "old_ent_lba": 18733, "new_ent_lba": 2}

        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=[disk]), \
             mock.patch.object(bd, "open_disk", return_value=9999), \
             mock.patch.object(bd, "disk_length_bytes", return_value=total * 512), \
             mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)), \
             mock.patch.object(bd.os, "close"), \
             mock.patch.object(bd, "op_fix_primary_gpt", side_effect=fake_fix):
            try:
                res = bd.api_start({"kind": "gptfix", "dst": 3})
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["job"]["kind"], "gptfix")
                for _ in range(100):
                    if bd.JOB is not None and bd.JOB.state != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(bd.JOB.state, "done")
                self.assertEqual(captured["dst"], 3)
                self.assertTrue(bd.JOB.result["changed"])
            finally:
                bd.JOB = None

    def test_api_start_gptfix_rejects_healthy_card(self):
        total = self.TOTAL
        mem, _ = build_gpt_card(total, header_ent_lba=2)
        disk = {"number": 3, "model": "TF", "size": total * 512, "system": False,
                "boot": False, "removable": True, "partitions": []}
        with mock.patch.object(bd, "is_admin", return_value=True), \
             mock.patch.object(bd, "list_disks", return_value=[disk]), \
             mock.patch.object(bd, "open_disk", return_value=9999), \
             mock.patch.object(bd, "disk_length_bytes", return_value=total * 512), \
             mock.patch.object(bd, "read_exact_at", side_effect=mem_reader(mem)), \
             mock.patch.object(bd.os, "close"):
            res = bd.api_start({"kind": "gptfix", "dst": 3})
        self.assertFalse(res["ok"])
        self.assertIn("无需修复", res["error"])
        self.assertIsNone(bd.JOB)


class TestDoctorSurface(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(bd.APP_NAME, "BananaDoctor")
        self.assertEqual(bd.VERSION, "1.1.0")
        self.assertEqual(bd.DEFAULT_PORT, 47622)

    def test_page_is_repair_only(self):
        page = bd.HTML_PAGE
        self.assertIn("BananaDoctor", page)
        self.assertIn("修复系统卡", page)
        self.assertIn('id="rpStart"', page)
        self.assertIn("/api/raw_info", page)
        self.assertIn("修复主 GPT 头", page)
        self.assertIn('id="gfStart"', page)
        self.assertIn("/api/gpt_check", page)
        for gone in ("BananaClone", "card2card", "toimage", "fromimage", "/api/image_info"):
            self.assertNotIn(gone, page)

    def test_page_script_ids_exist(self):
        import re
        page = bd.HTML_PAGE
        js = re.findall(r"<script>(.*?)</script>", page, re.S)[0]
        used = set(re.findall(r"\$\('([^']+)'\)", js))
        present = set(re.findall(r'id="([^"]+)"', page))
        self.assertEqual(used - present, set())
        self.assertIn("tab-gptfix", present)

    def test_html_page_is_python_string_safe(self):
        # HTML_PAGE is embedded as a raw triple-quoted string; ensure it parses
        self.assertTrue(bd.HTML_PAGE.lstrip().startswith("<!DOCTYPE html>"))
        self.assertTrue(bd.HTML_PAGE.rstrip().endswith("</html>"))

    def test_only_repair_kind_allowed(self):
        tmp = tempfile.mktemp(suffix=".img")
        build_fake_raw_image(tmp)
        disks = [{"number": 3, "model": "TF", "size": 64 * 1024 ** 3,
                  "system": False, "boot": False, "removable": True, "partitions": []}]
        try:
            for kind in ("card2card", "toimage", "fromimage", "", None, "flash"):
                with mock.patch.object(bd, "is_admin", return_value=True), \
                     mock.patch.object(bd, "list_disks", return_value=disks):
                    res = bd.api_start({"kind": kind, "dst": 3, "path": tmp})
                self.assertFalse(res["ok"], kind)
                self.assertIn("未知任务类型", res["error"])
                self.assertIsNone(bd.JOB)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def test_handler_routes(self):
        import http.server
        import urllib.request

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bd.Handler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port, timeout=3) as r:
                self.assertEqual(json.loads(r.read().decode("utf-8")),
                                 {"ok": True, "app": "BananaDoctor", "version": "1.1.0"})
            for path, code in (("/api/image_info", 404), ("/api/nope", 404)):
                try:
                    urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=3)
                    raised = False
                except urllib.error.HTTPError as e:
                    raised = (e.code == code)
                self.assertTrue(raised, path)
            with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=3) as r:
                self.assertIn("BananaDoctor", r.read().decode("utf-8"))
            with mock.patch.object(bd, "is_admin", return_value=False):
                with urllib.request.urlopen("http://127.0.0.1:%d/api/gpt_check?dst=3" % port, timeout=3) as r:
                    j = json.loads(r.read().decode("utf-8"))
                self.assertFalse(j["ok"])
                self.assertIn("管理员", j["error"])
        finally:
            server.shutdown()
            server.server_close()

    def test_disk_selector_only_removable(self):
        with open(bd.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("def api_disks", src)
        self.assertIn("api_raw_info", src)
        self.assertNotIn("api_image_info", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
