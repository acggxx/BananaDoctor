#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BananaDoctor - system-card repair tool for BananaOS handhelds.

Repairs a TF card from a raw system-region image (e.g. a DiskGenius .img
backup of a working BananaOS card):

  1. writes idbloader (RKNS) + u-boot FIT (d00dfeed) + boot + root-a / root-b,
  2. reads the first 16 MB back and compares it byte-for-byte,
  3. rebuilds the GPT with a banana-data partition filling the rest of the card,
  4. keeps an existing usable exFAT data partition (unless "format" is ticked)
     or formats a fresh empty exFAT volume (label BANANA).

Windows only.  Needs administrator rights for raw disk access.
"""

import base64
import ctypes
import json
import os
import re as _re
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
import webbrowser
import zlib
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

APP_NAME = "BananaDoctor"
VERSION = "1.1.0"
DEFAULT_PORT = 47622

SECTOR = 512
CHUNK = 256 * 1024
DATA_PART_NAME = "banana-data"
DATA_LABEL = "BANANA"

CREATE_NO_WINDOW = 0x08000000


# --------------------------------------------------------------------------
# English message translation (UI language via X-Banana-Lang header)
# --------------------------------------------------------------------------

_EN_EXACT = {
    # phases / titles / statuses
    "准备中": "Preparing",
    "准备中…": "Preparing…",
    "清理目标卡分区表": "Cleaning target partition table",
    "正在写入引导与系统区": "Writing bootloader and system area",
    "校验引导程序": "Verifying bootloader",
    "重建分区表（新增/扩展 banana-data）": "Rebuilding partition table (new/extend banana-data)",
    "刷新分区表": "Refreshing partition table",
    "扩展数据分区（占满剩余容量）": "Extending data partition (fill remaining space)",
    "格式化数据分区（exFAT）": "Formatting data partition (exFAT)",
    "完成": "Done",
    "读取主/备 GPT 并检查": "Reading primary/backup GPT and checking",
    "写入修正后的主 GPT 头（LBA 1）": "Writing fixed primary GPT header (LBA 1)",
    "回读校验": "Read-back verification",
    "已取消": "Cancelled",
    "失败": "Failed",
    "修复系统卡 · 原始镜像": "Repair System Card · raw image",
    "修复主 GPT 头 · 轻量": "Fix Primary GPT Header · light",
    # static runtime messages
    "引导程序检查：idbloader（RKNS）与 u-boot FIT（d00dfeed）均存在":
        "Bootloader check: idbloader (RKNS) and u-boot FIT (d00dfeed) both present",
    "已勾选强制格式化：数据分区将重新格式化为 exFAT，原有数据会被清除":
        "Force format selected: the data partition will be reformatted as exFAT; existing data will be erased",
    "原有数据分区内容已保留，文件系统仍为 exFAT":
        "Existing data partition contents kept; filesystem remains exFAT",
    "提示：修复后暂未识别到 exFAT 卷，如无法访问请重新插拔读卡器":
        "Note: no exFAT volume detected yet after repair; replug the reader if the volume is not accessible",
    "首次清理未成功，检查磁盘状态后重试…":
        "First clean did not succeed; checking disk state and retrying…",
    "警告：分区表已扩展到整卡，但文件系统扩展未确认成功，可在 Windows 磁盘管理中检查":
        "Warning: the partition table was extended to the whole card, but the filesystem extension was not confirmed; check in Windows Disk Management",
    "读取原始镜像文件失败": "Failed to read the raw image file",
    "读取镜像文件失败（文件被截断？）": "Failed to read the image file (truncated?)",
    "需要管理员权限": "Administrator rights required",
    "主 GPT 头无需修复，未写入任何数据。": "The primary GPT header does not need repair; nothing was written.",
    "全部完成": "All done",
    "任务已取消": "Task cancelled",
    "无法自动修复": "cannot be fixed automatically",
    "未知错误": "unknown error",
    "未知任务类型": "Unknown task type",
    "请先选择原始镜像文件": "Select a raw image file first",
    "请先选择原始系统镜像文件（.img）": "Select a raw system image file (.img) first",
    "不能选择系统盘作为目标卡": "A system disk cannot be used as the target card",
    "目标卡必须是 USB/SD 读卡器中的外置存储卡（不支持内置磁盘）":
        "The target must be a removable card in a USB/SD reader (internal disks are not supported)",
    "需要管理员权限，请点击右上角“以管理员身份重启”":
        "Administrator rights required; click “Restart as Administrator” at the top right",
    "已有任务正在运行，请等待完成或先取消":
        "A task is already running; wait for it to finish or cancel it first",
    "当前没有可自动修复的主 GPT 头问题":
        "No automatically fixable primary GPT header issue at present",
    "没有正在运行的任务": "No running task",
    "无法请求管理员权限": "Unable to request administrator rights",
    "目标卡容量太小，无法容纳数据分区（至少需要 1MB 数据空间）":
        "Target card is too small for the data partition (at least 1 MB of data space is required)",
    "目标卡容量太小，无法容纳系统区与数据分区（数据区至少需要 1 MB 空间）":
        "Target card is too small for the system area and data partition (at least 1 MB of data space is required)",
    "未找到 GPT 分区表（该磁盘可能不是 GPT 格式）":
        "No GPT partition table found (this disk may not use GPT)",
    "无效的 GPT 头（缺少 EFI PART 签名）": "Invalid GPT header (missing EFI PART signature)",
    # GPT diagnosis messages
    "LBA 1 未找到 GPT 头签名（EFI PART），不在本功能修复范围内，未做任何修改。":
        "No GPT header signature (EFI PART) at LBA 1; this is outside what this tool can fix, so nothing was modified.",
    "主 GPT 头（LBA 1）自身 CRC 校验失败，不在本功能修复范围内，未做任何修改。":
        "The primary GPT header (LBA 1) itself fails its CRC check; this is outside what this tool can fix, so nothing was modified.",
}

_EN_RULES = [
    # generic prefixes
    (r"^错误：(.*)$", lambda m: "Error: " + _en_msg(m.group(1))),
    (r"^诊断：(.*)$", lambda m: "Diagnosis: " + _en_msg(m.group(1))),
    (r"^失败：(.*)$", lambda m: "Failed: " + _en_msg(m.group(1))),
    (r"^PowerShell 执行失败: (.*)$", r"PowerShell failed: \1"),
    # disk / gpt errors
    (r"^找不到磁盘 (\S+)（可能已被拔出）$", r"Disk \1 not found (it may have been unplugged)"),
    (r"^无法以写入方式打开磁盘 (\d+)：(.*?)。请确认以管理员身份运行，并关闭 DiskGenius、资源管理器窗口等占用该卡的软件。$",
     r"Cannot open disk \1 for writing: \2. Run as Administrator and close apps using the card (DiskGenius, Explorer windows, etc.)."),
    (r"^无法打开磁盘 (\d+)：(.*)$", r"Cannot open disk \1: \2"),
    (r"^读取失败：偏移 (\d+) 处提前到达磁盘末尾$", r"Read failed: reached end of disk early at offset \1"),
    (r"^写入失败：偏移 (\d+)（设备拒绝写入）$", r"Write failed at offset \1 (device refused the write)"),
    (r"^GPT 头损坏（header size=(\d+)）$", r"Corrupt GPT header (header size=\1)"),
    (r"^不支持的 GPT 参数（entries=(\d+), size=(\d+)）$", r"Unsupported GPT parameters (entries=\1, size=\2)"),
    (r"^GPT 分区表校验失败（CRC 不匹配，已尝试 LBA (.*)）$", r"GPT partition array CRC check failed (tried LBA \1)"),
    (r"^GPT 中未找到 (.*?) 分区$", r"Partition \1 not found in the GPT"),
    (r"^GPT 分区表已满，无法新建 (.*?) 分区$", r"GPT partition table is full; cannot create partition \1"),
    (r"^GPT 头长度异常（(\d+)）$", r"Unusual GPT header size (\1)"),
    (r"^无效的分区表位置（LBA (.*)）$", r"Invalid partition array location (LBA \1)"),
    (r"^原始镜像文件不存在：(.*)$", r"Raw image file does not exist: \1"),
    (r"^不是有效的系统区镜像（文件只有 ([\d.]+) MB，至少需要 ([\d.]+) MB）$",
     r"Not a valid system-area image (file is only \1 MB, at least \2 MB required)"),
    (r"^原始镜像文件不完整（需要至少 ([\d.]+) MB，文件只有 ([\d.]+) MB）$",
     r"Incomplete raw image file (at least \1 MB required, file has only \2 MB)"),
    (r"^这不是 BananaOS 系统区镜像（缺少 boot / banana-root 分区，现有分区：(.*)）$",
     r"Not a BananaOS system-area image (missing boot / banana-root partitions; found: \1)"),
    (r"^镜像中未找到完整引导程序（idbloader：(.*?)，u-boot FIT：(.*?)），无法用于修复$",
     lambda m: "Complete bootloader not found in the image (idbloader: %s, u-boot FIT: %s); cannot be used for repair" % (
         {"存在": "present", "缺失": "missing"}.get(m.group(1), m.group(1)),
         {"存在": "present", "缺失": "missing"}.get(m.group(2), m.group(2)))),
    (r"^原始镜像文件不完整：系统区需要 ([\d.]+) MB，文件只有 ([\d.]+) MB$",
     r"Incomplete raw image file: system area needs \1 MB, file has only \2 MB"),
    (r"^(.+?)校验失败：目标卡与源数据不一致（首个差异偏移 0x([0-9a-f]+)）$",
     lambda m: "%s verification failed: target card differs from the source data (first difference at offset 0x%s)" % (
         _en_frag(m.group(1)), m.group(2))),
    (r"^(.+?)前 ([\d.]+) MB 已逐字节校验一致（含 idbloader 与 u-boot FIT；GPT 主表区将在随后重建）$",
     lambda m: "%s first %s MB verified byte-for-byte (includes idbloader and u-boot FIT; the primary GPT table is rebuilt afterwards)" % (
         _en_frag(m.group(1)), m.group(2))),
    (r"^(.+?)前 ([\d.]+) MB 已逐字节校验一致$",
     lambda m: "%s first %s MB verified byte-for-byte" % (_en_frag(m.group(1)), m.group(2))),
    (r"^读取镜像文件失败（文件被截断？）$", r"Failed to read the image file (truncated?)"),
    (r"^写入(.+?) 失败（偏移 ([\d.]+) GB，已写入 ([\d.]+) / ([\d.]+) GB）：(.*)\n可能原因：目标卡实际容量小于标称值（虚标/扩容卡）、卡已损坏，或读卡器/USB 松动。请更换目标卡或读卡器后重试。$",
     lambda m: "Write to %s failed (at %.3f GB, written %.2f / %.2f GB): %s\nPossible causes: the target card's real capacity is smaller than advertised (fake/expanded card), the card is faulty, or the reader/USB connection is loose. Try another card or reader." % (
         _en_frag(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)), m.group(5))),
    # GPT diagnosis (dynamic)
    (r"^主 GPT 头正常：分区表项指针 LBA (\d+) 指向的分区表 CRC 校验通过，无需修复。$",
     r"Primary GPT header OK: the partition array CRC at pointer LBA \1 passes; no repair needed."),
    (r"^主 GPT 头异常：分区表项指针指向 LBA (\d+)（该处不是有效分区表，CRC 不匹配）；有效分区表位于 LBA 2 且 CRC 校验通过，可一键修正。$",
     r"Primary GPT header issue: the entry-array pointer points to LBA \1 (not a valid array, CRC mismatch); the valid array is at LBA 2 and passes CRC, so it can be fixed in one click."),
    (r"^主 GPT 头指向 LBA (\d+) 的分区表 CRC 不匹配（期望 (0x[0-9a-f]+)，实际 (.*?)），且 LBA 2 的分区表也无效，不在本功能修复范围内，未做任何修改；请改用「修复系统卡」。$",
     lambda m: "Primary GPT header points to LBA %s, whose partition array CRC does not match (expected %s, got %s), and the LBA 2 array is also invalid; this is outside what this tool can fix, so nothing was modified. Use “Repair System Card” instead." % (
         m.group(1), m.group(2), m.group(3).replace("无法读取", "unreadable"))),
    (r"^已写入主 GPT 头，但回读校验未通过：(.*)$", lambda m: "Primary GPT header written, but read-back verification failed: " + _en_msg(m.group(1))),
    # job logs
    (r"^目标卡 (\d+) 处于只读状态，正在清除只读属性…$", r"Target card \1 is read-only; clearing the read-only attribute…"),
    (r"^目标卡 (\d+) 处于脱机状态，正在尝试联机…$", r"Target card \1 is offline; trying to bring it online…"),
    (r"^Set-Disk 联机失败：(.*)$", r"Set-Disk online failed: \1"),
    (r"^目标卡 (\d+) 处于脱机状态且无法自动联机。\n请在「磁盘管理」中右键该磁盘选择「联机」，或拔下读卡器重新插好后再试；若该卡正被 DiskGenius 等工具占用，请先关闭。\n(.*)$",
     r"Target card \1 is offline and could not be brought online automatically.\nRight-click the disk in Disk Management and choose Online, or unplug and replug the reader; close DiskGenius or other tools using the card first.\n\2"),
    (r"^无法清理目标卡 (\d+) 的分区表（请关闭 DiskGenius / 资源管理器窗口，确认磁盘为「联机」状态后重试）：\n(.*)$",
     r"Cannot clean the partition table of target card \1 (close DiskGenius / Explorer windows, confirm the disk is Online, then retry):\n\2"),
    (r"^已清除目标卡 (\d+) 的分区表$", r"Cleared the partition table of target card \1"),
    (r"^(.*?)异常（(.*?)），重新打开磁盘后重试（第 (\d+)/3 次）…$",
     r"Reopening the disk and retrying after %s error (%s) (attempt \3/3)…"),
    (r"^已刷新磁盘 (\d+) 的分区表$", r"Refreshed the partition table of disk \1"),
    (r"^格式化数据分区 (\d+)：(.*)$", r"Formatting data partition \1: \2"),
    (r"^数据分区已格式化为 exFAT（卷标 (.*?)），占满剩余空间$",
     r"Data partition formatted as exFAT (label \1), filling the remaining space"),
    (r"^数据分区格式化失败（系统区已写入成功）：(.*)$",
     r"Data partition format failed (the system area was written successfully): \1"),
    (r"^扩展数据分区文件系统：(.*)$", r"Extending the data partition filesystem: \1"),
    (r"^(.+?) 分区：([\d.]+) MB → ([\d.]+) MB（占满目标卡剩余空间）$",
     r"\1 partition: \2 MB → \3 MB (fills the target card's remaining space)"),
    (r"^(.+?) 分区：(新建|重建) ([\d.]+) MB（LBA (\d+)\.\.(\d+)，占满目标卡剩余容量）$",
     lambda m: "%s partition: %s %s MB (LBA %s..%s, fills the remaining card capacity)" % (
         m.group(1), {"新建": "new", "重建": "rebuilt"}.get(m.group(2), m.group(2)), m.group(3), m.group(4), m.group(5))),
    (r"^目标卡容量太小，无法容纳系统区与数据分区（至少需要 ([\d.]+) MB）$",
     r"Target card is too small for the system area and data partition (at least \1 MB required)"),
    (r"^修复源：(.*?)（([\d.]+) MB，其中系统区 ([\d.]+) MB；分区：(.*?)）$",
     r"Repair source: \1 (\2 MB, system area \3 MB; partitions: \4)"),
    (r"^目标卡：磁盘 (\d+) (.*?) ([\d.]+) GB（轻量修复主 GPT 头，仅写 LBA 1 一个扇区）$",
     lambda m: "Target card: disk %s %s %s GB (light primary GPT header fix, writes only the single LBA 1 sector)" % (
         m.group(1), m.group(2).replace("TF 卡", "TF card"), m.group(3))),
    (r"^目标卡：磁盘 (\d+) (.*?) ([\d.]+) GB$",
     lambda m: "Target card: disk %s %s %s GB" % (m.group(1), m.group(2).replace("TF 卡", "TF card"), m.group(3))),
    (r"^目标卡在 LBA (\d+) 处已有可用的 exFAT 数据分区，将保留卡上数据（不格式化）$",
     r"Target card already has a usable exFAT data partition at LBA \1; existing data will be kept (not formatted)"),
    (r"^将新建 (.*?) 分区（LBA (\d+) 起）并格式化为 exFAT（卷标 (.*?)）$",
     r"A new \1 partition will be created (starting at LBA \2) and formatted as exFAT (label \3)"),
    (r"^数据分区已占满目标卡剩余容量（([\d.]+) MB），无需扩展$",
     r"The data partition already fills the target card's remaining capacity (\1 MB); no extension needed"),
    (r"^修复完成：系统区已写入并通过引导区逐字节校验，(.*?) 分区已占满目标卡剩余容量（原有数据已保留）$",
     r"Repair complete: system area written and verified byte-for-byte; the \1 partition fills the target card's remaining capacity (existing data kept)"),
    (r"^修复完成：系统区已写入并通过引导区逐字节校验，(.*?) 分区已占满目标卡剩余容量（已格式化为空 exFAT，卷标 (.*?)）$",
     r"Repair complete: system area written and verified byte-for-byte; the \1 partition fills the target card's remaining capacity (formatted as empty exFAT, label \2)"),
    (r"^主 GPT 头（LBA 1）：签名 (.*?)，头 CRC (.*?)，分区表项指针 LBA (.*?)，表项 CRC (0x[0-9a-fA-F]+)$",
     lambda m: "Primary GPT header (LBA 1): signature %s, header CRC %s, entry pointer LBA %s, array CRC %s" % (
         {"OK": "OK", "缺失": "missing"}.get(m.group(1), m.group(1)),
         {"通过": "pass", "失败": "fail"}.get(m.group(2), m.group(2)),
         m.group(3), m.group(4))),
    (r"^备份 GPT 头（LBA (.*?)）：(有效|无效)，分区表位于 LBA (.*?)，分区表 CRC 校验 (通过|失败)$",
     lambda m: "Backup GPT header (LBA %s): %s, array at LBA %s, array CRC %s" % (
         m.group(1), {"有效": "valid", "无效": "invalid"}.get(m.group(2), m.group(2)),
         m.group(3), {"通过": "pass", "失败": "fail"}.get(m.group(4), m.group(4)))),
    (r"^注意：主 GPT 头的入口指针与备份 GPT 头的入口指针相同（均指向 LBA (.*?)）$",
     r"Note: the primary and backup GPT headers record the same entry-array pointer (both point to LBA \1)"),
    (r"^有效分区表位于 LBA (\d+)（标准主分区表位置），将把分区表项指针从 LBA (\d+) 修正为 LBA (\d+)，并重算头 CRC$",
     r"The valid partition array is at LBA \1 (the standard location); the entry pointer will be changed from LBA \2 to LBA \3 and the header CRC recomputed"),
    (r"^回读校验通过：主 GPT 头 CRC 正确，分区表项指针 LBA (\d+) → 分区表 CRC 校验通过；分区表内容、备份 GPT 与所有分区数据均未改动$",
     r"Read-back OK: primary GPT header CRC is correct, entry pointer LBA \1 → array CRC passes; array contents, backup GPT and all partition data are untouched"),
]


def _en_frag(s):
    s = (s or "").strip()
    for zh, en in (("引导区", "Boot area"), ("写入", "Write "), ("清理数据区起始扇区", "Clean data-area start sectors"),
                   ("目标卡", "target card")):
        if s == zh:
            return en
    if s.startswith("写入目标卡 "):
        return "Writing to target card " + s[len("写入目标卡 "):]
    return s


def _en_msg(s):
    if not isinstance(s, str) or not s:
        return s
    if s in _EN_EXACT:
        return _EN_EXACT[s]
    for pat, repl in _EN_RULES:
        m = _re.match(pat, s, _re.S)
        if m:
            if callable(repl):
                return repl(m)
            return m.expand(repl)
    return s


def _tr(s, lang):
    return _en_msg(s) if lang == "en" else s


def _tr_log(line, lang):
    if lang != "en" or not isinstance(line, str):
        return line
    m = _re.match(r"^(\[\d\d:\d\d:\d\d\] )(.*)$", line, _re.S)
    if not m:
        return _en_msg(line)
    return m.group(1) + _en_msg(m.group(2))


def _localize(res, lang):
    if lang != "en" or not isinstance(res, dict):
        return res
    if isinstance(res.get("error"), str):
        res["error"] = _en_msg(res["error"])
    rep = res.get("report")
    if isinstance(rep, dict) and isinstance(rep.get("message"), str):
        rep["message"] = _en_msg(rep["message"])
    return res


# --------------------------------------------------------------------------
# Basic helpers
# --------------------------------------------------------------------------

class Cancelled(Exception):
    pass


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _decode_console(data: bytes) -> str:
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def _run_hidden(args, timeout=120):
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
        startupinfo=si,
    )


def run_powershell(script: str, timeout=60) -> str:
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    r = _run_hidden(
        ["powershell.exe", "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
        timeout=timeout,
    )
    out = _decode_console(r.stdout)
    if r.returncode != 0:
        err = _decode_console(r.stderr)
        raise RuntimeError("PowerShell 执行失败: " + (err or out).strip()[:500])
    return out


# --------------------------------------------------------------------------
# Disk enumeration (PowerShell Get-Disk / Get-Partition / Get-Volume)
# --------------------------------------------------------------------------

_PS_LIST_DISKS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$vols = @{}
foreach ($v in (Get-Volume -ErrorAction SilentlyContinue)) {
  $dl = [string]$v.DriveLetter
  if ($dl -match '^[A-Za-z]$') { $vols[$dl.ToUpper()] = $v }
}
$partsByDisk = @{}
foreach ($p in (Get-Partition -ErrorAction SilentlyContinue | Sort-Object DiskNumber, PartitionNumber)) {
  $dl = [string]$p.DriveLetter
  $vol = $null
  if ($dl -match '^[A-Za-z]$') { $vol = $vols[$dl.ToUpper()] }
  $obj = [pscustomobject]@{
    number = [int]$p.PartitionNumber
    letter = if ($dl -match '^[A-Za-z]$') { $dl.ToUpper() } else { '' }
    offset = [int64]$p.Offset
    size   = [int64]$p.Size
    label  = if ($vol) { [string]$vol.FileSystemLabel } else { '' }
    fs     = if ($vol) { [string]$vol.FileSystem } else { '' }
  }
  if (-not $partsByDisk.ContainsKey($p.DiskNumber)) { $partsByDisk[$p.DiskNumber] = New-Object System.Collections.ArrayList }
  [void]$partsByDisk[$p.DiskNumber].Add($obj)
}
$out = @()
foreach ($d in (Get-Disk | Sort-Object Number)) {
  $parts = @()
  if ($partsByDisk.ContainsKey($d.Number)) { $parts = @($partsByDisk[$d.Number]) }
  $out += [pscustomobject]@{
    number     = [int]$d.Number
    model      = [string]$d.FriendlyName
    size       = [int64]$d.Size
    bus        = [string]$d.BusType
    health     = [string]$d.HealthStatus
    system     = [bool]$d.IsSystem
    boot       = [bool]$d.IsBoot
    offline    = ([string]$d.OperationalStatus -eq 'Offline')
    style      = [string]$d.PartitionStyle
    partitions = $parts
  }
}
ConvertTo-Json -InputObject $out -Depth 5 -Compress
"""


def list_disks():
    raw = run_powershell(_PS_LIST_DISKS).strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        data = [data]
    disks = []
    for d in data:
        d["size"] = int(d.get("size") or 0)
        d["number"] = int(d.get("number"))
        parts = d.get("partitions") or []
        if isinstance(parts, dict):
            parts = [parts]
        for p in parts:
            p["number"] = int(p.get("number") or 0)
            p["offset"] = int(p.get("offset") or 0)
            p["size"] = int(p.get("size") or 0)
            p["letter"] = (p.get("letter") or "").strip()
            p["label"] = (p.get("label") or "").strip()
            p["fs"] = (p.get("fs") or "").strip()
        d["partitions"] = parts
        d["system"] = bool(d.get("system"))
        d["boot"] = bool(d.get("boot"))
        d["removable"] = str(d.get("bus") or "") in ("USB", "SD", "MMC")
        d["selectable"] = (d["removable"] and (not d["system"]) and (not d["boot"])
                           and d["size"] >= 16 * 1024 * 1024)
        disks.append(d)
    return disks


def find_disk_info(disks, number):
    for d in disks:
        if int(d["number"]) == int(number):
            return d
    raise RuntimeError("找不到磁盘 %s（可能已被拔出）" % number)


# --------------------------------------------------------------------------
# Raw disk I/O
# --------------------------------------------------------------------------

def _disk_path(n: int) -> str:
    return r"\\.\PhysicalDrive%d" % int(n)


def open_disk(n: int, write: bool) -> int:
    flags = os.O_BINARY | (os.O_RDWR if write else os.O_RDONLY)
    last_err = None
    for attempt in range(6):
        try:
            return os.open(_disk_path(n), flags)
        except OSError as e:
            last_err = e
            time.sleep(0.5)
    if write:
        raise RuntimeError(
            "无法以写入方式打开磁盘 %d：%s。请确认以管理员身份运行，"
            "并关闭 DiskGenius、资源管理器窗口等占用该卡的软件。" % (n, last_err)
        )
    raise RuntimeError("无法打开磁盘 %d：%s" % (n, last_err))


def read_exact_at(fd: int, offset: int, size: int) -> bytes:
    os.lseek(fd, offset, 0)
    out = bytearray()
    while len(out) < size:
        chunk = os.read(fd, min(1024 * 1024, size - len(out)))
        if not chunk:
            raise IOError("读取失败：偏移 %d 处提前到达磁盘末尾" % (offset + len(out)))
        out += chunk
    return bytes(out)


def write_exact_at(fd: int, offset: int, data) -> None:
    os.lseek(fd, offset, 0)
    view = memoryview(data)
    done = 0
    while done < len(view):
        n = os.write(fd, view[done:done + CHUNK])
        if n <= 0:
            raise IOError("写入失败：偏移 %d（设备拒绝写入）" % (offset + done))
        done += n


def _io_err(e: OSError) -> str:
    wn = getattr(e, "winerror", None)
    if wn:
        return "[WinError %d] %s" % (wn, e.strerror or str(e))
    return str(e)


def disk_length_bytes(fd: int):
    """Actual capacity (bytes) reported by the device behind an open disk handle."""
    try:
        import msvcrt
        handle = msvcrt.get_osfhandle(fd)
        k32 = ctypes.windll.kernel32
        k32.DeviceIoControl.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        k32.DeviceIoControl.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(8)
        ret = ctypes.c_uint32(0)
        # IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
        ok = k32.DeviceIoControl(ctypes.c_void_p(handle), 0x0007405C, None, 0,
                                 buf, 8, ctypes.byref(ret), None)
        if not ok:
            return None
        return int(ctypes.c_int64.from_buffer(buf).value)
    except Exception:
        return None


def _raw_capacity(n: int):
    """Open disk n read-only and query the device's real length in bytes."""
    try:
        fd = open_disk(n, write=False)
    except Exception:
        return None
    try:
        return disk_length_bytes(fd)
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


# --------------------------------------------------------------------------
# GPT parsing / adaptation
# --------------------------------------------------------------------------

def parse_gpt_reader(reader) -> dict:
    """reader(offset, size) -> bytes, offsets relative to start of disk."""
    hdr = reader(SECTOR, SECTOR)
    if hdr[:8] != b"EFI PART":
        raise RuntimeError("未找到 GPT 分区表（该磁盘可能不是 GPT 格式）")
    hsz = struct.unpack_from("<I", hdr, 12)[0]
    if hsz < 92 or hsz > SECTOR:
        raise RuntimeError("GPT 头损坏（header size=%d）" % hsz)
    ent_lba = struct.unpack_from("<Q", hdr, 72)[0]
    num = struct.unpack_from("<I", hdr, 80)[0]
    esz = struct.unpack_from("<I", hdr, 84)[0]
    if not (1 <= num <= 512 and 128 <= esz <= 2048):
        raise RuntimeError("不支持的 GPT 参数（entries=%d, size=%d）" % (num, esz))
    total = num * esz
    ent_crc = struct.unpack_from("<I", hdr, 88)[0]
    alt_lba = struct.unpack_from("<Q", hdr, 32)[0]
    ent_sectors = (total + SECTOR - 1) // SECTOR
    # Some factory BananaOS cards have a header whose partition_entry_lba field
    # points elsewhere while the real entries (matching entries CRC) sit at
    # LBA 2.  Try header field, canonical LBA 2 and the backup array.
    candidates = [("header", ent_lba), ("lba2", 2), ("backup", alt_lba - ent_sectors)]
    ent_data = None
    used_lba = None
    seen = set()
    for _label, lba in candidates:
        if lba <= 0 or lba in seen:
            continue
        seen.add(lba)
        if lba == ent_lba:
            try:
                blk = reader(lba * SECTOR, total)
            except Exception:
                continue
        else:
            try:
                blk = reader(lba * SECTOR, total)
            except Exception:
                continue
        if (zlib.crc32(blk) & 0xFFFFFFFF) == ent_crc:
            ent_data = blk
            used_lba = lba
            break
    if ent_data is None:
        raise RuntimeError("GPT 分区表校验失败（CRC 不匹配，已尝试 LBA %s）" %
                           ", ".join(str(x) for x in sorted(seen)))
    parts = []
    for i in range(num):
        e = ent_data[i * esz:(i + 1) * esz]
        if e[:16] == b"\x00" * 16:
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        name = e[56:128].decode("utf-16-le", "ignore").split("\x00")[0]
        parts.append({
            "index": i,
            "number": i + 1,
            "first_lba": first,
            "last_lba": last,
            "name": name,
        })
    return {
        "header": hdr,
        "entries": ent_data,
        "ent_lba": 2,              # normalized primary entries location on write
        "src_ent_lba": used_lba,
        "num": num,
        "esz": esz,
        "hsz": hsz,
        "last_usable": struct.unpack_from("<Q", hdr, 48)[0],
        "parts": parts,
    }


def parse_gpt_disk(fd: int) -> dict:
    return parse_gpt_reader(lambda off, size: read_exact_at(fd, off, size))


def find_part(gpt: dict, name: str):
    low = name.lower()
    for i, p in enumerate(gpt["parts"]):
        if p["name"].lower() == low:
            return i
    return None


def gpt_entries_sectors(gpt: dict) -> int:
    return (gpt["num"] * gpt["esz"] + SECTOR - 1) // SECTOR


def _assemble_gpt(gpt: dict, entries: bytearray, target_total: int,
                  new_guid: bytes) -> dict:
    """Build primary/backup GPT headers and padded entries for target_total."""
    hdr = bytearray(gpt["header"])
    hsz = gpt["hsz"]
    ent_sectors = gpt_entries_sectors(gpt)
    last_usable = target_total - 2 - ent_sectors
    b_ent_lba = last_usable + 1

    # Primary header (always normalize primary entries to LBA 2)
    struct.pack_into("<I", hdr, 88, zlib.crc32(entries) & 0xFFFFFFFF)
    struct.pack_into("<Q", hdr, 72, 2)
    struct.pack_into("<Q", hdr, 24, 1)
    struct.pack_into("<Q", hdr, 32, target_total - 1)
    struct.pack_into("<Q", hdr, 48, last_usable)
    hdr[56:72] = new_guid
    struct.pack_into("<I", hdr, 16, 0)
    struct.pack_into("<I", hdr, 16, zlib.crc32(bytes(hdr[:hsz])) & 0xFFFFFFFF)

    # Backup header
    bhdr = bytearray(hdr)
    struct.pack_into("<Q", bhdr, 24, target_total - 1)
    struct.pack_into("<Q", bhdr, 32, 1)
    struct.pack_into("<Q", bhdr, 72, b_ent_lba)
    struct.pack_into("<I", bhdr, 16, 0)
    struct.pack_into("<I", bhdr, 16, zlib.crc32(bytes(bhdr[:hsz])) & 0xFFFFFFFF)

    ent_write = bytes(entries)
    padded = ent_sectors * SECTOR
    if len(ent_write) < padded:
        ent_write += b"\x00" * (padded - len(ent_write))
    return {
        "primary": bytes(hdr),
        "backup": bytes(bhdr),
        "entries": ent_write,
        "ent_lba": 2,
        "b_ent_lba": b_ent_lba,
        "last_usable": last_usable,
        "target_total": target_total,
    }


def adapt_gpt(gpt: dict, target_total: int, new_guid: bytes,
              extend_data: bool, data_idx: int, log_fn=None) -> dict:
    """Return primary header, backup header, entries bytes, locations.

    extend_data=True always stretches the data partition (banana-data) to the
    last usable LBA of the target disk, so different TF card sizes work.
    """
    entries = bytearray(gpt["entries"])
    esz = gpt["esz"]
    ent_sectors = gpt_entries_sectors(gpt)
    last_usable = target_total - 2 - ent_sectors

    if extend_data:
        if data_idx is None:
            raise RuntimeError("GPT 中未找到 %s 分区" % DATA_PART_NAME)
        part = gpt["parts"][data_idx]
        if part["first_lba"] <= 0 or last_usable < part["first_lba"] + 2048:
            raise RuntimeError("目标卡容量太小，无法容纳数据分区（至少需要 1MB 数据空间）")
        struct.pack_into("<Q", entries, part["index"] * esz + 40, last_usable)
        if log_fn:
            old_mb = (part["last_lba"] - part["first_lba"] + 1) * SECTOR / 1048576.0
            new_mb = (last_usable - part["first_lba"] + 1) * SECTOR / 1048576.0
            log_fn("%s 分区：%.1f MB → %.1f MB（占满目标卡剩余空间）" % (
                DATA_PART_NAME, old_mb, new_mb))

    return _assemble_gpt(gpt, entries, target_total, new_guid)


DATA_TYPE_GUID = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le


def build_repair_gpt(gpt: dict, target_total: int, new_guid: bytes,
                     data_first: int, log_fn=None) -> dict:
    """Rebuild GPT for a repaired card: keep the system partitions from gpt and
    add / resize banana-data from data_first to the last usable LBA."""
    esz = gpt["esz"]
    num = gpt["num"]
    entries = bytearray(gpt["entries"])
    ent_sectors = gpt_entries_sectors(gpt)
    last_usable = target_total - 2 - ent_sectors
    if data_first <= 0 or last_usable < data_first + 2048:
        raise RuntimeError("目标卡容量太小，无法容纳系统区与数据分区（数据区至少需要 1 MB 空间）")
    idx = find_part(gpt, DATA_PART_NAME)
    if idx is not None:
        slot = gpt["parts"][idx]["index"]
        struct.pack_into("<QQ", entries, slot * esz + 32, data_first, last_usable)
        created = False
    else:
        slot = None
        for i in range(num):
            if entries[i * esz:i * esz + 16] == b"\x00" * 16:
                slot = i
                break
        if slot is None:
            raise RuntimeError("GPT 分区表已满，无法新建 %s 分区" % DATA_PART_NAME)
        e = bytearray(esz)
        e[0:16] = DATA_TYPE_GUID
        e[16:32] = uuid.uuid4().bytes_le
        struct.pack_into("<QQQ", e, 32, data_first, last_usable, 0)
        nm = DATA_PART_NAME.encode("utf-16-le")
        e[56:56 + len(nm)] = nm[:72]
        entries[slot * esz:(slot + 1) * esz] = e
        created = True
    if log_fn:
        mb = (last_usable - data_first + 1) * SECTOR / 1048576.0
        log_fn("%s 分区：%s %.1f MB（LBA %d..%d，占满目标卡剩余容量）" % (
            DATA_PART_NAME, "新建" if created else "重建", mb, data_first, last_usable))
    res = _assemble_gpt(gpt, entries, target_total, new_guid)
    res["data_part_no"] = slot + 1
    res["data_created"] = created
    res["data_first_lba"] = data_first
    res["data_last_lba"] = last_usable
    return res


def write_adapted_gpt(fd: int, adapted: dict) -> None:
    write_exact_at(fd, SECTOR, adapted["primary"])
    write_exact_at(fd, adapted["ent_lba"] * SECTOR, adapted["entries"])
    write_exact_at(fd, adapted["b_ent_lba"] * SECTOR, adapted["entries"])
    write_exact_at(fd, (adapted["target_total"] - 1) * SECTOR, adapted["backup"])


# --------------------------------------------------------------------------
# Primary GPT header diagnosis / lightweight fix
# --------------------------------------------------------------------------

GPT_HEADER_SIG = b"EFI PART"


def _gpt_header_probe(fd: int, lba: int) -> dict:
    """Read and validate the GPT header at lba. Never raises for bad data."""
    info = {"lba": lba, "sig_ok": False, "crc_ok": False, "valid": False}
    try:
        raw = read_exact_at(fd, lba * SECTOR, SECTOR)
    except Exception as e:
        info["error"] = str(e)
        return info
    if len(raw) < SECTOR or raw[:8] != GPT_HEADER_SIG:
        return info
    info["sig_ok"] = True
    hsz = struct.unpack_from("<I", raw, 12)[0]
    if not (92 <= hsz <= SECTOR):
        info["error"] = "header size=%d" % hsz
        return info
    stored = struct.unpack_from("<I", raw, 16)[0]
    chk = bytearray(raw[:hsz])
    chk[16:20] = b"\x00\x00\x00\x00"
    info["hsz"] = hsz
    info["crc_ok"] = (zlib.crc32(bytes(chk)) & 0xFFFFFFFF) == stored
    info["cur_lba"] = struct.unpack_from("<Q", raw, 24)[0]
    info["backup_lba"] = struct.unpack_from("<Q", raw, 32)[0]
    info["first_usable"] = struct.unpack_from("<Q", raw, 40)[0]
    info["last_usable"] = struct.unpack_from("<Q", raw, 48)[0]
    info["ent_lba"] = struct.unpack_from("<Q", raw, 72)[0]
    info["num"] = struct.unpack_from("<I", raw, 80)[0]
    info["esz"] = struct.unpack_from("<I", raw, 84)[0]
    info["ent_crc"] = struct.unpack_from("<I", raw, 88)[0]
    if not (1 <= info["num"] <= 512 and 128 <= info["esz"] <= 2048):
        info["error"] = "entries=%d size=%d" % (info["num"], info["esz"])
        return info
    info["valid"] = bool(info["crc_ok"])
    return info


def _gpt_entries_crc_at(fd: int, lba: int, total_bytes: int):
    """CRC32 of the GPT entry array at lba, or None if unreadable/out of range."""
    if lba is None or int(lba) <= 0 or total_bytes <= 0 or total_bytes > 4 * 1024 * 1024:
        return None
    try:
        blk = read_exact_at(fd, int(lba) * SECTOR, total_bytes)
    except Exception:
        return None
    if len(blk) != total_bytes:
        return None
    return zlib.crc32(blk) & 0xFFFFFFFF


def analyze_primary_gpt(fd: int, total_sectors: int) -> dict:
    """Read-only diagnosis of the primary GPT header's entry-array pointer.

    Health criterion: primary header signature + header CRC valid and the entry
    array at header.partition_entry_lba matches header.partition_array_crc.
    Fixable case: the header itself is valid but its entry pointer leads to an
    invalid array, while the canonical array at LBA 2 matches the stored CRC.
    """
    total_sectors = int(total_sectors)
    rep = {
        "total_sectors": total_sectors,
        "primary": None,
        "backup": None,
        "expected_crc": None,
        "ent_at_header_lba_crc": None,
        "ent_at_lba2_crc": None,
        "backup_entries_lba": None,
        "backup_entries_crc": None,
        "issue": "other",          # None (healthy) / "ent_lba" / "other"
        "fixable": False,
        "fix_lba": None,
        "message": "",
    }
    fields = ("lba", "sig_ok", "crc_ok", "valid", "ent_lba", "ent_crc", "first_usable",
              "last_usable", "backup_lba", "num", "esz", "error")
    hdr = _gpt_header_probe(fd, 1)
    rep["primary"] = {k: hdr.get(k) for k in fields if k in hdr}
    back = _gpt_header_probe(fd, total_sectors - 1) if total_sectors > 34 else {}
    rep["backup"] = {k: back.get(k) for k in fields if k in back}

    if not hdr["sig_ok"]:
        rep["message"] = "LBA 1 未找到 GPT 头签名（EFI PART），不在本功能修复范围内，未做任何修改。"
        return rep
    if not hdr.get("crc_ok"):
        rep["message"] = "主 GPT 头（LBA 1）自身 CRC 校验失败，不在本功能修复范围内，未做任何修改。"
        return rep

    expected = hdr["ent_crc"]
    total_bytes = hdr["num"] * hdr["esz"]
    rep["expected_crc"] = expected
    cur_crc = _gpt_entries_crc_at(fd, hdr["ent_lba"], total_bytes)
    lba2_crc = _gpt_entries_crc_at(fd, 2, total_bytes)
    b_ent_lba = back.get("ent_lba") if back.get("sig_ok") else None
    b_ent_crc = _gpt_entries_crc_at(fd, b_ent_lba, total_bytes) if b_ent_lba else None
    rep["ent_at_header_lba_crc"] = cur_crc
    rep["ent_at_lba2_crc"] = lba2_crc
    rep["backup_entries_lba"] = b_ent_lba
    rep["backup_entries_crc"] = b_ent_crc

    if cur_crc == expected:
        rep["issue"] = None
        rep["message"] = ("主 GPT 头正常：分区表项指针 LBA %d 指向的分区表 CRC 校验通过，无需修复。"
                          % hdr["ent_lba"])
        return rep

    if lba2_crc == expected:
        rep["issue"] = "ent_lba"
        rep["fixable"] = True
        rep["fix_lba"] = 2
        rep["message"] = ("主 GPT 头异常：分区表项指针指向 LBA %d（该处不是有效分区表，CRC 不匹配）；"
                          "有效分区表位于 LBA 2 且 CRC 校验通过，可一键修正。" % hdr["ent_lba"])
    else:
        rep["message"] = ("主 GPT 头指向 LBA %d 的分区表 CRC 不匹配（期望 0x%08x，实际 %s），"
                          "且 LBA 2 的分区表也无效，不在本功能修复范围内，未做任何修改；"
                          "请改用「修复系统卡」。"
                          % (hdr["ent_lba"], expected,
                             ("0x%08x" % cur_crc) if cur_crc is not None else "无法读取"))
    return rep


def build_fixed_primary_header(raw: bytes, ent_lba: int) -> bytes:
    """Copy of a 512-byte GPT header with partition_entry_lba fixed + CRC recomputed.

    Only offsets 72..79 (entry array LBA) and 16..19 (header CRC) change.
    """
    if len(raw) < SECTOR or raw[:8] != GPT_HEADER_SIG:
        raise RuntimeError("无效的 GPT 头（缺少 EFI PART 签名）")
    hdr = bytearray(raw[:SECTOR])
    hsz = struct.unpack_from("<I", hdr, 12)[0]
    if not (92 <= hsz <= SECTOR):
        raise RuntimeError("GPT 头长度异常（%d）" % hsz)
    if int(ent_lba) <= 0:
        raise RuntimeError("无效的分区表位置（LBA %s）" % ent_lba)
    struct.pack_into("<Q", hdr, 72, int(ent_lba))
    struct.pack_into("<I", hdr, 16, 0)
    struct.pack_into("<I", hdr, 16, zlib.crc32(bytes(hdr[:hsz])) & 0xFFFFFFFF)
    return bytes(hdr)


def _disk_total_sectors(fd: int, fallback_size: int) -> int:
    cap = disk_length_bytes(fd)
    if cap and cap // SECTOR > 0:
        return cap // SECTOR
    return int(fallback_size) // SECTOR


# --------------------------------------------------------------------------
# diskpart helpers
# --------------------------------------------------------------------------

def _diskpart(lines, timeout=180) -> str:
    fd, path = tempfile.mkstemp(prefix="bnc_dp_", suffix=".txt")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(("\r\n".join(lines) + "\r\n").encode("ascii"))
        r = _run_hidden(["diskpart", "/s", path], timeout=timeout)
        out = _decode_console(r.stdout + r.stderr)
        return out
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


_DP_ERROR_WORDS = ("错误", "失败", "error", "failed", "denied", "无法", "拒绝")

# Some diskpart commands on removable disks are harmless no-ops but still print a
# "Virtual Disk Service error" block (the `noerr` flag does not always suppress it).
# e.g. `online disk noerr` on an already-online card prints "该磁盘已联机".
_DP_BENIGN_REASONS = (
    "该磁盘已联机",
    "该磁盘已经联机",
    "already online",
    "disk is already online",
    "the disk is already online",
)


def _dp_has_error(out: str) -> bool:
    """Return True only for real diskpart failures (ignores benign no-op messages)."""
    lines = [ln.strip() for ln in out.splitlines()]
    for i, ln in enumerate(lines):
        if not ln:
            continue
        low = ln.lower()
        if not any(w in low for w in _DP_ERROR_WORDS):
            continue
        # A VDS error header ("虚拟磁盘服务错误:" / "Virtual Disk Service error:") is
        # followed by the reason on the next non-empty line; skip benign reasons.
        nxt = ""
        for j in range(i + 1, len(lines)):
            if lines[j]:
                nxt = lines[j].lower()
                break
        if any(r in nxt for r in _DP_BENIGN_REASONS):
            continue
        return True
    return False


def _clean_dp_output(out: str) -> str:
    lines = [ln.rstrip() for ln in out.splitlines()]
    lines = [ln for ln in lines if ln.strip() and not ln.startswith("-")]
    return "\n".join(lines)


def _disk_head_cleared(n: int) -> bool:
    """Physical check: no MBR signature and no GPT header left at the start of disk n."""
    for attempt in range(5):
        try:
            fd = open_disk(n, write=False)
            try:
                data = read_exact_at(fd, 0, 2 * SECTOR)
            finally:
                os.close(fd)
            return data[510:512] != b"\x55\xaa" and b"EFI PART" not in data[SECTOR:2 * SECTOR]
        except Exception:
            time.sleep(0.4)
    return False


def _disk_attr(n: int):
    """Return (is_offline, is_readonly) from Get-Disk, or (None, None) if unknown."""
    try:
        out = run_powershell(
            "$ErrorActionPreference='SilentlyContinue';"
            "$d=Get-Disk -Number %d;" % n +
            "if ($d) { Write-Output ('{0},{1}' -f [int]$d.IsOffline, [int]$d.IsReadOnly) }",
            timeout=30)
    except Exception:
        return None, None
    for ln in out.splitlines():
        parts = ln.strip().split(",")
        if len(parts) == 2 and parts[0] in ("0", "1") and parts[1] in ("0", "1"):
            return parts[0] == "1", parts[1] == "1"
    return None, None


def _ensure_disk_online(n: int, job):
    """Bring an offline / read-only disk back to a usable state before writing."""
    off, ro = _disk_attr(n)
    if off is None:
        return
    if ro:
        job.log("目标卡 %d 处于只读状态，正在清除只读属性…" % n)
        _diskpart([f"select disk {n}", "attributes disk clear readonly noerr"], timeout=60)
        time.sleep(0.3)
    if not off:
        return
    job.log("目标卡 %d 处于脱机状态，正在尝试联机…" % n)
    out = _diskpart([f"select disk {n}", "online disk noerr"], timeout=60)
    time.sleep(0.6)
    off2, _ = _disk_attr(n)
    if off2:
        # DiskPart cannot always bring a removable/SD-backed disk online; PowerShell can.
        try:
            run_powershell(
                "$ErrorActionPreference='Stop';"
                "Set-Disk -Number %d -IsOffline $false" % n, timeout=60)
        except Exception as e:
            job.log("Set-Disk 联机失败：%s" % str(e)[:200])
        time.sleep(0.6)
        off3, _ = _disk_attr(n)
        if off3:
            raise RuntimeError(
                "目标卡 %d 处于脱机状态且无法自动联机。\n"
                "请在「磁盘管理」中右键该磁盘选择「联机」，或拔下读卡器重新插好后再试；"
                "若该卡正被 DiskGenius 等工具占用，请先关闭。\n%s"
                % (n, _clean_dp_output(out)[-200:]))


def wipe_target(n: int, job):
    out = _diskpart([f"select disk {n}", "clean"], timeout=120)
    if _dp_has_error(out) and not _disk_head_cleared(n):
        # Retry step by step; each step may report a harmless VDS message, so the
        # final decision is made from the real on-disk state, not from the text.
        job.log("首次清理未成功，检查磁盘状态后重试…")
        _ensure_disk_online(n, job)
        _diskpart([f"select disk {n}", "attributes disk clear readonly noerr"], timeout=90)
        time.sleep(0.4)
        out2 = _diskpart([f"select disk {n}", "clean"], timeout=120)
        if _dp_has_error(out2) and not _disk_head_cleared(n):
            raise RuntimeError(
                "无法清理目标卡 %d 的分区表（请关闭 DiskGenius / 资源管理器窗口，"
                "确认磁盘为「联机」状态后重试）：\n%s"
                % (n, _clean_dp_output(out2))
            )
    job.log("已清除目标卡 %d 的分区表" % n)
    # Give Windows a moment to finish dismounting the old volumes before we write.
    time.sleep(1.0)


def _reopen_disk(fd: int, n: int, write: bool) -> int:
    """Close a stale raw-disk handle and open a fresh one (after USB re-enumeration)."""
    try:
        os.close(fd)
    except Exception:
        pass
    time.sleep(1.0)
    return open_disk(n, write)


def _io_with_retry(job, fd: int, disk_no, write: bool, label: str, fn):
    """Run fn(fd) (a raw-disk read/write); on transient errors reopen the disk and retry."""
    last = None
    for attempt in range(4):
        try:
            return fn(fd), fd
        except OSError as e:
            last = e
            if disk_no is None or attempt >= 3:
                break
            job.log("%s异常（%s），重新打开磁盘后重试（第 %d/3 次）…" % (
                label, _io_err(e), attempt + 1))
            fd = _reopen_disk(fd, disk_no, write)
    raise last


def rescan_disk(n: int, job=None):
    out = _diskpart([f"select disk {n}", "rescan"], timeout=90)
    if job:
        job.log("已刷新磁盘 %d 的分区表" % n)
    time.sleep(1.2)
    return out


def _volume_matches(disk_no: int, part_no: int, want_fs=None, want_label=None) -> bool:
    try:
        d = find_disk_info(list_disks(), disk_no)
    except Exception:
        return False
    for p in d["partitions"]:
        if int(p["number"]) == int(part_no):
            ok = True
            if want_fs and p["fs"].lower() != want_fs.lower():
                ok = False
            if want_label and p["label"].upper() != want_label.upper():
                ok = False
            return ok
    return False


def format_data_partition(n: int, part_no: int, job):
    """Format banana-data as exFAT label BANANA (system clone target)."""
    last_out = ""
    for attempt in range(3):
        out = _diskpart([
            f"select disk {n}",
            f"select partition {part_no}",
            f"format fs=exfat label={DATA_LABEL} quick",
        ], timeout=240)
        last_out = _clean_dp_output(out)
        job.log("格式化数据分区 %d：%s" % (part_no, last_out.replace("\n", " ")[:200]))
        time.sleep(1.2)
        if _volume_matches(n, part_no, want_fs="exfat", want_label=DATA_LABEL):
            job.log("数据分区已格式化为 exFAT（卷标 %s），占满剩余空间" % DATA_LABEL)
            return
        _diskpart([f"select disk {n}", "rescan"], timeout=90)
        time.sleep(1.8)
        if _volume_matches(n, part_no, want_fs="exfat", want_label=DATA_LABEL):
            return
    raise RuntimeError("数据分区格式化失败（系统区已写入成功）：%s" % last_out)


def extend_data_partition(n: int, part_no: int, job):
    """Grow exFAT filesystem into the enlarged data partition (full clone)."""
    for attempt in range(3):
        out = _diskpart([
            f"select disk {n}",
            f"select partition {part_no}",
            "extend",
        ], timeout=240)
        text = _clean_dp_output(out)
        job.log("扩展数据分区文件系统：%s" % text.replace("\n", " ")[:200])
        time.sleep(1.2)
        if not _dp_has_error(out):
            # double-check with PowerShell Resize-Partition if volume still smaller
            if _volume_fills_partition(n, part_no, job):
                return
        _diskpart([f"select disk {n}", "rescan"], timeout=90)
        time.sleep(1.5)
    if not _volume_fills_partition(n, part_no, job):
        try:
            run_powershell(
                "$ErrorActionPreference='SilentlyContinue';"
                f"$p=Get-Partition -DiskNumber {n} -PartitionNumber {part_no};"
                f"Resize-Partition -DiskNumber {n} -PartitionNumber {part_no} -Size $p.Size",
                timeout=240,
            )
        except Exception:
            pass
        time.sleep(1.0)
        if not _volume_fills_partition(n, part_no, job):
            job.log("警告：分区表已扩展到整卡，但文件系统扩展未确认成功，可在 Windows 磁盘管理中检查")


def _volume_fills_partition(n: int, part_no: int, job=None) -> bool:
    try:
        d = find_disk_info(list_disks(), n)
    except Exception:
        return False
    for p in d["partitions"]:
        if int(p["number"]) == int(part_no):
            if p["size"] > 0 and p["fs"]:
                return True
    return False




RAW_IMG_MIN_SECTORS = 20000


def inspect_raw_image(path: str) -> dict:
    """Inspect a raw system-region image (e.g. a DiskGenius .img backup).

    Such an image only covers the system region (GPT + idbloader + u-boot +
    boot + banana-root-a/b) and does not contain a banana-data partition.
    """
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise RuntimeError("原始镜像文件不存在：%s" % path)
    fsize = os.path.getsize(path)
    if fsize < RAW_IMG_MIN_SECTORS * SECTOR:
        raise RuntimeError("不是有效的系统区镜像（文件只有 %.1f MB，至少需要 %.1f MB）" % (
            fsize / 1048576.0, RAW_IMG_MIN_SECTORS * SECTOR / 1048576.0))

    def rd(off, size):
        if off + size > fsize:
            raise RuntimeError("原始镜像文件不完整（需要至少 %.1f MB，文件只有 %.1f MB）" % (
                (off + size) / 1048576.0, fsize / 1048576.0))
        with open(path, "rb") as f:
            f.seek(off)
            b = f.read(size)
        if len(b) != size:
            raise RuntimeError("读取原始镜像文件失败")
        return b

    gpt = parse_gpt_reader(rd)
    names = [p["name"] for p in gpt["parts"]]
    low = {n.lower() for n in names}
    roots = [n for n in low if n.startswith("banana-root")]
    if "boot" not in low or not roots:
        raise RuntimeError("这不是 BananaOS 系统区镜像（缺少 boot / banana-root 分区，现有分区：%s）" % (
            "、".join(names) or "无"))
    id_ok = rd(64 * SECTOR, 4) == b"RKNS"
    fit_ok = rd(16384 * SECTOR, 4) == b"\xd0\x0d\xfe\xed"
    if not id_ok or not fit_ok:
        raise RuntimeError("镜像中未找到完整引导程序（idbloader：%s，u-boot FIT：%s），无法用于修复" % (
            "存在" if id_ok else "缺失", "存在" if fit_ok else "缺失"))
    data_parts = [p for p in gpt["parts"] if p["name"].lower() == DATA_PART_NAME]
    if data_parts:
        data_first = data_parts[0]["first_lba"]
    else:
        data_first = max(p["last_lba"] for p in gpt["parts"]) + 1
    if data_first * SECTOR > fsize:
        raise RuntimeError("原始镜像文件不完整：系统区需要 %.1f MB，文件只有 %.1f MB" % (
            data_first * SECTOR / 1048576.0, fsize / 1048576.0))
    parts = [{
        "number": p["number"],
        "name": p["name"],
        "first_lba": p["first_lba"],
        "last_lba": p["last_lba"],
        "size_mb": round((p["last_lba"] - p["first_lba"] + 1) * SECTOR / 1048576.0, 1),
    } for p in gpt["parts"]]
    return {
        "path": path,
        "size": fsize,
        "total_sectors": fsize // SECTOR,
        "gpt": gpt,
        "partitions": parts,
        "data_first_lba": data_first,
        "payload_sectors": data_first,
        "payload_bytes": data_first * SECTOR,
        "has_bootloader": True,
    }


GPT_PRIMARY_AREA_END = 34 * SECTOR   # MBR + primary GPT header + 128x128 entry array


def _mask_primary_gpt(dst_offset: int, data: bytes) -> bytes:
    """Zero the primary GPT area inside a raw payload chunk.

    Windows enumerates and mounts partitions as soon as a valid GPT appears on
    the target disk.  Writing the payload's GPT first made volumes appear while
    the card was still being written, which invalidated the raw disk handle
    ([Errno 9] Bad file descriptor) or blocked further writes.  The adapted GPT
    is written only after the whole payload has been transferred.
    """
    start = dst_offset
    end = dst_offset + len(data)
    lo = max(start, SECTOR)
    hi = min(end, GPT_PRIMARY_AREA_END)
    if lo >= hi:
        return data
    buf = bytearray(data)
    buf[lo - start:hi - start] = b"\x00" * (hi - lo)
    return bytes(buf)


# Bytes of the first 16 MB that are not compared byte-for-byte:
#   440..444        MBR disk signature (Windows assigns its own on the target)
#   LBA 1..33       primary GPT header + entries (zeroed during the copy and
#                   replaced by the adapted GPT afterwards)
VERIFY_SKIP_RANGES = ((440, 444), (SECTOR, GPT_PRIMARY_AREA_END))


def _filtered_region(data: bytes, length: int) -> bytes:
    out = bytearray()
    pos = 0
    for lo, hi in VERIFY_SKIP_RANGES:
        lo2, hi2 = max(0, min(lo, length)), max(0, min(hi, length))
        if lo2 > pos:
            out += data[pos:lo2]
        pos = max(pos, hi2)
    if pos < length:
        out += data[pos:length]
    return bytes(out)


def _original_offset(length: int, idx: int) -> int:
    pos = 0
    for lo, hi in VERIFY_SKIP_RANGES:
        lo2, hi2 = max(0, min(lo, length)), max(0, min(hi, length))
        if lo2 > pos:
            seg = lo2 - pos
            if idx < seg:
                return pos + idx
            idx -= seg
        pos = max(pos, hi2)
    return pos + idx


def verify_region_bytes(job: "Job", a: bytes, dst_fd: int, what: str = "引导区"):
    b = read_exact_at(dst_fd, 0, len(a))
    ea = _filtered_region(a, len(a))
    eb = _filtered_region(b, len(a))
    if ea != eb:
        i = next(i for i in range(len(ea)) if ea[i] != eb[i])
        diff = _original_offset(len(a), i)
        raise RuntimeError("%s校验失败：目标卡与源数据不一致（首个差异偏移 0x%x）" % (what, diff))
    if len(a) >= 16384 * SECTOR + 4 and a[16384 * SECTOR:16384 * SECTOR + 4] == b"\xd0\x0d\xfe\xed":
        job.log("%s前 %.0f MB 已逐字节校验一致（含 idbloader 与 u-boot FIT；GPT 主表区将在随后重建）" % (
            what, len(a) / 1048576.0))
    else:
        job.log("%s前 %.0f MB 已逐字节校验一致" % (what, len(a) / 1048576.0))


# --------------------------------------------------------------------------
# Job engine
# --------------------------------------------------------------------------

class Job:
    def __init__(self, kind: str, title: str, meta=None):
        self.kind = kind
        self.title = title
        self.meta = meta or {}
        self.state = "running"          # running / done / error / cancelled
        self.phase = "准备中"
        self.percent = 0.0
        self.done = 0
        self.total = 0
        self.speed = 0.0
        self.eta = None
        self.logs = []
        self.error = None
        self.result = None
        self.cancel_event = threading.Event()
        self.lock = threading.Lock()
        self.started = time.time()
        self.finished = None

    def log(self, msg: str):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        with self.lock:
            self.logs.append(line)
            if len(self.logs) > 600:
                del self.logs[:100]
        try:
            print(line, flush=True)
        except Exception:
            pass

    def progress(self, phase=None, pct=None, done=None, total=None, speed=None, eta=None):
        with self.lock:
            if phase is not None:
                self.phase = phase
            if pct is not None:
                self.percent = max(0.0, min(100.0, float(pct)))
            if done is not None:
                self.done = int(done)
            if total is not None:
                self.total = int(total)
            if speed is not None:
                self.speed = float(speed)
            if eta is not None:
                self.eta = float(eta)

    def snapshot(self, lang: str = "zh") -> dict:
        with self.lock:
            return {
                "kind": self.kind,
                "title": _tr(self.title, lang),
                "state": self.state,
                "phase": _tr(self.phase, lang),
                "percent": round(self.percent, 2),
                "done": self.done,
                "total": self.total,
                "speed": round(self.speed, 1),
                "eta": None if self.eta is None else round(self.eta, 1),
                "logs": [_tr_log(l, lang) for l in self.logs],
                "error": _tr(self.error, lang),
                "result": self.result,
                "meta": self.meta,
                "elapsed": round((self.finished or time.time()) - self.started, 1),
            }


JOB = None
JOB_LOCK = threading.Lock()


def _write_image_payload(job: Job, img_path: str, dst_fd: int, payload_bytes: int,
                         pct0: float, pct1: float, dst_label: str = "目标卡",
                         dst_disk=None, src_offset: int = 0):
    """Write the image payload to dst_fd; returns dst_fd (may be a freshly reopened handle)."""
    done = 0
    t0 = time.time()
    last = 0.0
    with open(img_path, "rb", buffering=0) as f:
        f.seek(src_offset)
        while done < payload_bytes:
            if job.cancel_event.is_set():
                raise Cancelled()
            n = min(CHUNK, payload_bytes - done)
            data = f.read(n)
            if len(data) < n:
                data += f.read(n - len(data))
            if len(data) != n:
                raise RuntimeError("读取镜像文件失败（文件被截断？）")
            data = _mask_primary_gpt(done, data)
            try:
                _, dst_fd = _io_with_retry(
                    job, dst_fd, dst_disk, True, "写入%s" % dst_label,
                    lambda fd: write_exact_at(fd, done, data))
            except OSError as e:
                raise RuntimeError(
                    "写入%s 失败（偏移 %.3f GB，已写入 %.2f / %.2f GB）：%s\n"
                    "可能原因：目标卡实际容量小于标称值（虚标/扩容卡）、卡已损坏，或读卡器/USB 松动。"
                    "请更换目标卡或读卡器后重试。"
                    % (dst_label, done / 1073741824.0, done / 1073741824.0,
                       payload_bytes / 1073741824.0, _io_err(e)))
            done += n
            now = time.time()
            if now - last >= 0.12 or done == payload_bytes:
                el = max(now - t0, 1e-6)
                speed = done / el
                eta = (payload_bytes - done) / speed if speed > 0 else 0
                job.progress(pct=pct0 + (pct1 - pct0) * done / payload_bytes,
                             done=done, total=payload_bytes, speed=speed, eta=eta)
                last = now
    return dst_fd



def _find_exfat_data_part(dst: dict, data_first: int):
    """Return the partition dict of an exFAT volume starting at data_first, if any."""
    for p in dst.get("partitions") or []:
        try:
            if (p.get("fs") or "").lower() == "exfat" and int(p.get("offset", -1)) == data_first * SECTOR:
                return p
        except Exception:
            continue
    return None


def _existing_exfat_data(dst: dict, data_first: int) -> bool:
    """True if the target card already has an exFAT volume starting at data_first."""
    return _find_exfat_data_part(dst, data_first) is not None


def op_repair(job: Job, img_path: str, dst: dict, format_data: bool = False):
    """Repair a card from a raw system-region image (.img).

    Writes idbloader / u-boot / boot / root-a / root-b, rebuilds the GPT with
    a banana-data partition filling the rest of the card, keeps an existing
    usable exFAT data partition (unless format_data=True) or formats a new one.
    """
    if not is_admin():
        raise RuntimeError("需要管理员权限")
    img_path = os.path.abspath(img_path)
    dst_n = dst["number"]
    dst_total = dst["size"] // SECTOR
    info = inspect_raw_image(img_path)
    gpt = info["gpt"]
    data_first = info["data_first_lba"]
    payload_sectors = info["payload_sectors"]
    payload_bytes = info["payload_bytes"]

    job.log("修复源：%s（%.1f MB，其中系统区 %.1f MB；分区：%s）" % (
        os.path.basename(img_path), info["size"] / 1048576.0, payload_bytes / 1048576.0,
        "、".join("%s(%.0f MB)" % (p["name"], p["size_mb"]) for p in info["partitions"])))
    job.log("引导程序检查：idbloader（RKNS）与 u-boot FIT（d00dfeed）均存在")
    job.log("目标卡：磁盘 %d %s %.2f GB" % (dst_n, dst.get("model") or "TF 卡",
                                       dst["size"] / 1073741824.0))

    existing_part = _find_exfat_data_part(dst, data_first)
    existing = existing_part is not None
    keep_data = (not format_data) and existing
    if keep_data:
        job.log("目标卡在 LBA %d 处已有可用的 exFAT 数据分区，将保留卡上数据（不格式化）" % data_first)
    elif format_data and existing:
        job.log("已勾选强制格式化：数据分区将重新格式化为 exFAT，原有数据会被清除")
    else:
        job.log("将新建 %s 分区（LBA %d 起）并格式化为 exFAT（卷标 %s）" % (
            DATA_PART_NAME, data_first, DATA_LABEL))

    job.progress(phase="清理目标卡分区表", pct=8)
    wipe_target(dst_n, job)
    dst_fd = open_disk(dst_n, write=True)
    try:
        job.progress(phase="正在写入引导与系统区", pct=10)
        dst_fd = _write_image_payload(job, img_path, dst_fd, payload_bytes, 10, 42,
                                      dst_label="目标卡 %d" % dst_n, dst_disk=dst_n,
                                      src_offset=0)
        if not keep_data:
            # The raw image carries a backup GPT at the end of its system region
            # (inside the new data partition); clear that area before formatting.
            _, dst_fd = _io_with_retry(
                job, dst_fd, dst_n, True, "清理数据区起始扇区",
                lambda f: write_exact_at(f, data_first * SECTOR, b"\x00" * (64 * SECTOR)))
        job.progress(phase="校验引导程序", pct=43)
        boot_len = min(payload_sectors, 32768) * SECTOR
        with open(img_path, "rb") as f:
            src_boot = f.read(boot_len)
        verify_region_bytes(job, src_boot, dst_fd, "引导区")
        job.progress(phase="重建分区表（新增/扩展 banana-data）", pct=45)
        adapted = build_repair_gpt(gpt, dst_total, uuid.uuid4().bytes_le, data_first,
                                   log_fn=job.log)
        write_adapted_gpt(dst_fd, adapted)
        os.close(dst_fd)
        dst_fd = None
    finally:
        if dst_fd is not None:
            os.close(dst_fd)

    job.progress(phase="刷新分区表", pct=47)
    rescan_disk(dst_n, job)
    part_no = adapted["data_part_no"]
    if keep_data:
        new_bytes = (adapted["last_usable"] - data_first + 1) * SECTOR
        old_bytes = int(existing_part.get("size") or 0)
        if old_bytes >= new_bytes - 1024 * 1024:
            job.log("数据分区已占满目标卡剩余容量（%.1f MB），无需扩展" % (new_bytes / 1048576.0))
        else:
            job.progress(phase="扩展数据分区（占满剩余容量）", pct=96)
            extend_data_partition(dst_n, part_no, job)
            time.sleep(1.0)
        if _volume_matches(dst_n, part_no, want_fs="exfat"):
            job.log("原有数据分区内容已保留，文件系统仍为 exFAT")
        else:
            job.log("提示：修复后暂未识别到 exFAT 卷，如无法访问请重新插拔读卡器")
    else:
        job.progress(phase="格式化数据分区（exFAT）", pct=60)
        format_data_partition(dst_n, part_no, job)
    job.progress(phase="完成", pct=100)
    job.log("修复完成：系统区已写入并通过引导区逐字节校验，%s 分区已占满目标卡剩余容量%s" % (
        DATA_PART_NAME, "（原有数据已保留）" if keep_data else "（已格式化为空 exFAT，卷标 %s）" % DATA_LABEL))
    return {"mode": "repair", "target_disk": dst_n, "data_preserved": keep_data,
            "data_part_no": part_no}


def op_fix_primary_gpt(job: Job, dst: dict):
    """Fix a wrong partition_entry_lba pointer in the primary GPT header.

    Writes only LBA 1 (one sector). Entry arrays, backup GPT, partitions and
    data are left untouched; the result is verified by re-reading the disk.
    """
    if not is_admin():
        raise RuntimeError("需要管理员权限")
    n = dst["number"]
    job.log("目标卡：磁盘 %d %s %.2f GB（轻量修复主 GPT 头，仅写 LBA 1 一个扇区）" % (
        n, dst.get("model") or "TF 卡", float(dst.get("size") or 0) / 1073741824.0))
    job.progress(phase="读取主/备 GPT 并检查", pct=15)
    new = old = None
    fd = open_disk(n, write=True)
    try:
        total = _disk_total_sectors(fd, dst.get("size") or 0)
        rep = analyze_primary_gpt(fd, total)
        p = rep["primary"] or {}
        b = rep["backup"] or {}
        job.log("主 GPT 头（LBA 1）：签名 %s，头 CRC %s，分区表项指针 LBA %s，表项 CRC 0x%08x" % (
            "OK" if p.get("sig_ok") else "缺失", "通过" if p.get("crc_ok") else "失败",
            p.get("ent_lba"), p.get("ent_crc") or 0))
        if rep["backup_entries_lba"]:
            job.log("备份 GPT 头（LBA %s）：%s，分区表位于 LBA %s，分区表 CRC 校验 %s" % (
                b.get("lba", total - 1), "有效" if b.get("valid") else "无效",
                rep["backup_entries_lba"],
                "通过" if rep["backup_entries_crc"] == rep["expected_crc"] else "失败"))
        if rep["backup_entries_lba"] == p.get("ent_lba"):
            job.log("注意：主 GPT 头的入口指针与备份 GPT 头的入口指针相同（均指向 LBA %s）" % p.get("ent_lba"))
        job.log("诊断：%s" % rep["message"])
        if rep["issue"] is None:
            job.log("主 GPT 头无需修复，未写入任何数据。")
            return {"mode": "gptfix", "changed": False, "issue": None, "disk": n}
        if not rep["fixable"]:
            raise RuntimeError(rep["message"])

        old = int(p["ent_lba"])
        new = int(rep["fix_lba"])
        job.log("有效分区表位于 LBA %d（标准主分区表位置），将把分区表项指针从 LBA %d 修正为 LBA %d，并重算头 CRC" % (
            new, old, new))
        raw = read_exact_at(fd, SECTOR, SECTOR)
        fixed = build_fixed_primary_header(raw, new)
        job.progress(phase="写入修正后的主 GPT 头（LBA 1）", pct=55)
        write_exact_at(fd, SECTOR, fixed)
        try:
            os.fsync(fd)
        except Exception:
            pass
    finally:
        os.close(fd)

    job.progress(phase="回读校验", pct=80)
    vfd = open_disk(n, write=False)
    try:
        rep2 = analyze_primary_gpt(vfd, total)
    finally:
        os.close(vfd)
    p2 = rep2["primary"] or {}
    if rep2["issue"] is not None or int(p2.get("ent_lba") or -1) != new:
        raise RuntimeError("已写入主 GPT 头，但回读校验未通过：%s" % (rep2["message"] or "未知错误"))
    job.log("回读校验通过：主 GPT 头 CRC 正确，分区表项指针 LBA %d → 分区表 CRC 校验通过；"
            "分区表内容、备份 GPT 与所有分区数据均未改动" % new)
    job.progress(phase="完成", pct=100)
    return {"mode": "gptfix", "changed": True, "issue": "ent_lba", "disk": n,
            "old_ent_lba": old, "new_ent_lba": new,
            "backup_ok": bool((rep2["backup"] or {}).get("valid"))}


def _run_job(job: Job, fn):
    try:
        res = fn(job)
        with job.lock:
            job.state = "done"
            job.percent = 100.0
            job.phase = "完成"
            job.finished = time.time()
            job.result = res
        job.log("全部完成")
    except Cancelled:
        with job.lock:
            job.state = "cancelled"
            job.phase = "已取消"
            job.finished = time.time()
        job.log("任务已取消")
    except Exception as e:
        with job.lock:
            job.state = "error"
            job.phase = "失败"
            job.error = str(e)
            job.finished = time.time()
        job.log("错误：" + str(e))
        traceback.print_exc()



# --------------------------------------------------------------------------
# Native file dialogs (comdlg32)
# --------------------------------------------------------------------------

class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]



def choose_file(mode: str = "open", initial: str = "") -> str:
    """Native open dialog for raw system images. Returns chosen path or ''."""
    try:
        comdlg32 = ctypes.windll.comdlg32
        user32 = ctypes.windll.user32
        func = comdlg32.GetOpenFileNameW
        func.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
        func.restype = wintypes.BOOL

        buf = ctypes.create_unicode_buffer(2048)
        if initial:
            buf.value = initial
        flt = "原始系统镜像 (*.img;*.ima;*.bin)\x00*.img;*.ima;*.bin\x00所有文件 (*.*)\x00*.*\x00\x00"
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = user32.GetForegroundWindow()
        ofn.lpstrFilter = flt
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = len(buf)
        ofn.lpstrTitle = "选择原始系统镜像（DiskGenius 备份的 .img）"
        ofn.lpstrDefExt = "img"
        OFN_EXPLORER = 0x00080000
        OFN_PATHMUSTEXIST = 0x00000800
        OFN_FILEMUSTEXIST = 0x00001000
        OFN_NOCHANGEDIR = 0x00000008
        ofn.Flags = OFN_EXPLORER | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_FILEMUSTEXIST
        if not func(ctypes.byref(ofn)):
            return ""
        return buf.value
    except Exception:
        traceback.print_exc()
        return ""


# --------------------------------------------------------------------------
# HTTP API
# --------------------------------------------------------------------------

def _defaults():
    return {}


def api_disks():
    try:
        disks = list_disks()
        return {"ok": True, "admin": is_admin(), "disks": disks, "defaults": _defaults()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def api_raw_info(path):
    try:
        if not path:
            return {"ok": False, "error": "请先选择原始镜像文件"}
        info = inspect_raw_image(os.path.abspath(path))
        return {"ok": True, "info": {
            "path": info["path"],
            "mode_name": "原始系统镜像（仅系统区）",
            "size": info["size"],
            "size_mb": round(info["size"] / 1048576.0, 1),
            "payload_mb": round(info["payload_bytes"] / 1048576.0, 1),
            "data_first_lba": info["data_first_lba"],
            "has_bootloader": info["has_bootloader"],
            "partitions": info["partitions"],
        }}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _resolve_card_target(dst_no) -> dict:
    disks = list_disks()
    dst = find_disk_info(disks, dst_no)
    if dst["system"] or dst["boot"]:
        raise RuntimeError("不能选择系统盘作为目标卡")
    if not dst.get("removable"):
        raise RuntimeError("目标卡必须是 USB/SD 读卡器中的外置存储卡（不支持内置磁盘）")
    return dst


def api_gpt_check(dst_no):
    """Read-only diagnosis of the primary GPT header on a target card."""
    try:
        if not is_admin():
            return {"ok": False, "error": "需要管理员权限，请点击右上角“以管理员身份重启”"}
        dst = _resolve_card_target(dst_no)
        fd = open_disk(dst["number"], write=False)
        try:
            total = _disk_total_sectors(fd, dst.get("size") or 0)
            rep = analyze_primary_gpt(fd, total)
        finally:
            os.close(fd)
        rep["disk"] = dst["number"]
        rep["model"] = dst.get("model") or ""
        rep["size"] = int(dst.get("size") or 0)
        return {"ok": True, "report": rep}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def api_start(data: dict):
    global JOB
    try:
        if not is_admin():
            return {"ok": False, "error": "需要管理员权限，请点击右上角“以管理员身份重启”"}
        with JOB_LOCK:
            if JOB is not None and JOB.state == "running":
                return {"ok": False, "error": "已有任务正在运行，请等待完成或先取消"}
            kind = data.get("kind")
            if kind == "gptfix":
                dst = _resolve_card_target(int(data.get("dst")))
                fd = open_disk(dst["number"], write=False)
                try:
                    total = _disk_total_sectors(fd, dst.get("size") or 0)
                    rep = analyze_primary_gpt(fd, total)
                finally:
                    os.close(fd)
                if not rep["fixable"]:
                    raise RuntimeError(rep["message"] or "当前没有可自动修复的主 GPT 头问题")
                job = Job(kind, "修复主 GPT 头 · 轻量",
                          {"dst": dst["number"],
                           "old_ent_lba": (rep["primary"] or {}).get("ent_lba"),
                           "new_ent_lba": rep["fix_lba"]})
                fn = lambda j: op_fix_primary_gpt(j, dst)
                JOB = job
                t = threading.Thread(target=_run_job, args=(job, fn), daemon=True)
                t.start()
                return {"ok": True, "job": job.snapshot()}
            if kind != "repair":
                raise RuntimeError("未知任务类型")
            disks = list_disks()
            dst_n = int(data.get("dst"))
            path = (data.get("path") or "").strip()
            if not path:
                raise RuntimeError("请先选择原始系统镜像文件（.img）")
            path = os.path.abspath(path)
            raw = inspect_raw_image(path)
            dst = find_disk_info(disks, dst_n)
            if dst["system"] or dst["boot"]:
                raise RuntimeError("不能选择系统盘作为目标卡")
            if not dst.get("removable"):
                raise RuntimeError("目标卡必须是 USB/SD 读卡器中的外置存储卡（不支持内置磁盘）")
            dst_total = dst["size"] // SECTOR
            ent_sectors = gpt_entries_sectors(raw["gpt"])
            last_usable = dst_total - 2 - ent_sectors
            if last_usable < raw["data_first_lba"] + 2048:
                raise RuntimeError(
                    "目标卡容量太小，无法容纳系统区与数据分区（至少需要 %.1f MB）" % (
                        (raw["data_first_lba"] + 2048 + ent_sectors + 2) * SECTOR / 1048576.0))
            fmt = bool(data.get("format"))
            job = Job(kind, "修复系统卡 · 原始镜像",
                      {"dst": dst["number"], "path": path, "format": fmt})
            fn = lambda j: op_repair(j, path, dst, fmt)

            JOB = job
            t = threading.Thread(target=_run_job, args=(job, fn), daemon=True)
            t.start()
            return {"ok": True, "job": job.snapshot()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


class Handler(BaseHTTPRequestHandler):
    server_version = APP_NAME + "/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def _lang(self):
        v = (self.headers.get("X-Banana-Lang") or "").strip().lower()
        return "en" if v.startswith("en") else "zh"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 1024 * 1024))
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        p = urlparse(self.path)
        lang = self._lang()
        if p.path in ("/", "/index.html"):
            self._send(200, HTML_PAGE, "text/html; charset=utf-8")
        elif p.path == "/api/ping":
            self._send(200, {"ok": True, "app": APP_NAME, "version": VERSION})
        elif p.path == "/api/disks":
            self._send(200, _localize(api_disks(), lang))
        elif p.path == "/api/job":
            snap = JOB.snapshot(lang) if JOB is not None else None
            self._send(200, {"ok": True, "job": snap, "admin": is_admin()})
        elif p.path == "/api/raw_info":
            qs = parse_qs(p.query)
            self._send(200, _localize(api_raw_info((qs.get("path") or [""])[0]), lang))
        elif p.path == "/api/gpt_check":
            qs = parse_qs(p.query)
            try:
                dst_n = int((qs.get("dst") or ["0"])[0])
            except Exception:
                dst_n = -1
            self._send(200, _localize(api_gpt_check(dst_n), lang))
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        p = urlparse(self.path)
        data = self._read_json()
        lang = self._lang()
        if p.path == "/api/start":
            self._send(200, _localize(api_start(data), lang))
        elif p.path == "/api/job/cancel":
            if JOB is not None and JOB.state == "running":
                JOB.cancel_event.set()
                return self._send(200, {"ok": True})
            self._send(200, _localize({"ok": False, "error": "没有正在运行的任务"}, lang))
        elif p.path == "/api/browse":
            path = choose_file("open", (data.get("initial") or "").strip())
            self._send(200, {"ok": bool(path), "path": path, "cancelled": not path})
        elif p.path == "/api/exit":
            self._send(200, {"ok": True})
            threading.Timer(0.35, lambda: os._exit(0)).start()
        elif p.path == "/api/elevate":
            self._send(200, _localize(_elevate(), lang))
        else:
            self._send(404, {"ok": False, "error": "not found"})


def _elevate():
    if is_admin():
        return {"ok": True, "already": True}
    try:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = ""
        else:
            exe = sys.executable
            params = '"%s"' % os.path.abspath(sys.argv[0])
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params or None, None, 1)
        if r <= 32:
            return {"ok": False, "error": "无法请求管理员权限"}
        threading.Timer(0.6, lambda: os._exit(0)).start()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Frontend (single page, no external assets)
# --------------------------------------------------------------------------

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BananaDoctor · 系统卡修复工具</title>
<style>
:root{
  --bg:#f5f2e9; --panel:#ffffff; --ink:#1d2330; --muted:#707689; --faint:#9aa0b0;
  --line:#e8e2d4; --line2:#f0ece1;
  --gold:#f0b429; --gold-deep:#b97b00; --gold-soft:#fff5d6; --gold-line:#f3d98a;
  --green:#17835a; --green-soft:#e7f6ee; --green-line:#a9e0c5;
  --red:#cc3d3d; --red-soft:#fdeeee; --red-line:#f2bcbc;
  --blue:#2b6cb0; --blue-soft:#ecf3fb;
  --radius:20px; --shadow:0 12px 34px rgba(40,35,15,.07),0 2px 6px rgba(40,35,15,.05);
}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{
  font-family:"Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI","Microsoft YaHei",system-ui,sans-serif;
  color:var(--ink); font-size:15px; line-height:1.55;
  background:
    radial-gradient(1100px 460px at 88% -12%, #ffe8a3 0%, rgba(255,232,163,0) 62%),
    radial-gradient(900px 480px at -8% 108%, #dff0e2 0%, rgba(223,240,226,0) 58%),
    var(--bg);
  min-height:100vh;
}
.wrap{max-width:1080px;margin:0 auto;padding:26px 22px 46px}
header{display:flex;align-items:center;justify-content:space-between;gap:18px;margin-bottom:22px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:14px}
.logo{width:58px;height:58px;border-radius:19px;display:grid;place-items:center;
  background:linear-gradient(150deg,#ffd75e,#f2a71b 72%);box-shadow:0 9px 22px rgba(226,158,10,.32)}
.brand h1{font-size:25px;margin:0;letter-spacing:-.4px;font-weight:800}
.brand .sub{color:var(--muted);font-size:13px;margin-top:2px}
.head-right{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.badge{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;
  padding:6px 12px;border-radius:999px;border:1px solid transparent;white-space:nowrap}
.badge.ok{background:var(--green-soft);color:var(--green);border-color:var(--green-line)}
.badge.bad{background:var(--red-soft);color:var(--red);border-color:var(--red-line)}
.btn{border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:12px;
  padding:9px 16px;font-size:14px;font-weight:600;cursor:pointer;font-family:inherit;
  display:inline-flex;align-items:center;justify-content:center;gap:7px;transition:.16s;white-space:nowrap}
.btn:hover:not(:disabled){border-color:#cdc4ae;background:#fcfaf4;transform:translateY(-1px)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.btn.primary{background:linear-gradient(150deg,#ffcf55,#f0aa1f);border-color:#e0a01a;color:#2a2004;
  box-shadow:0 6px 16px rgba(226,160,20,.26)}
.btn.primary:hover:not(:disabled){filter:brightness(1.03);background:linear-gradient(150deg,#ffd463,#f3ae25)}
.btn.danger{background:var(--red);border-color:var(--red);color:#fff;box-shadow:0 6px 16px rgba(204,61,61,.22)}
.btn.danger:hover:not(:disabled){background:#b93636;border-color:#b93636}
.btn.ghost{background:transparent}
.btn.sm{padding:6px 12px;font-size:13px;border-radius:10px}
.btn.big{padding:14px 30px;font-size:16px;border-radius:15px;min-width:190px}

.banner{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  background:var(--red-soft);border:1px solid var(--red-line);color:#8f2929;border-radius:14px;
  padding:11px 16px;margin-bottom:16px;font-size:14px}
.hidden{display:none !important}

.tabs{display:inline-flex;background:#ece7d9;border-radius:16px;padding:5px;gap:4px;margin-bottom:18px;flex-wrap:wrap}
.tab-btn{border:none;background:transparent;border-radius:12px;padding:10px 22px;font-size:14.5px;font-weight:700;
  color:#6f6a57;cursor:pointer;font-family:inherit;transition:.16s;display:flex;align-items:center;gap:8px}
.tab-btn:hover{color:var(--ink)}
.tab-btn.active{background:#fff;color:var(--ink);box-shadow:0 3px 10px rgba(50,40,10,.1)}
.tab-btn .num{width:20px;height:20px;border-radius:50%;background:rgba(0,0,0,.07);display:grid;place-items:center;
  font-size:11.5px;font-weight:800}
.tab-btn.active .num{background:var(--gold);color:#2a2004}

section.tab{display:none;animation:fade .22s ease}
section.tab.active{display:block}
@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}

.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:780px){.grid2{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:18px 18px 17px;
  box-shadow:var(--shadow)}
.panel.target{border-color:#f1cdcd;background:linear-gradient(180deg,#fffafa,#fff 70px)}
.panel-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:11px;gap:8px}
.panel-title{display:flex;align-items:center;gap:9px;font-weight:800;font-size:15.5px}
.step-dot{width:24px;height:24px;border-radius:8px;background:var(--gold-soft);color:var(--gold-deep);
  display:grid;place-items:center;font-size:12.5px;font-weight:800;border:1px solid var(--gold-line)}
.panel.target .step-dot{background:var(--red-soft);color:var(--red);border-color:var(--red-line)}
.hint{font-size:12.5px;color:var(--muted)}

select.disk-select{width:100%;appearance:none;-webkit-appearance:none;border:1.5px solid var(--line);border-radius:13px;
  padding:11px 40px 11px 14px;font-size:14.5px;font-weight:600;font-family:inherit;color:var(--ink);
  background:#fff url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%236b7280' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'><polyline points='6 9 12 15 18 9'/></svg>") no-repeat right 14px center;
  cursor:pointer;transition:.15s}
select.disk-select:hover{border-color:#d6cbb2}
select.disk-select:focus{outline:none;border-color:var(--gold);box-shadow:0 0 0 4px rgba(240,180,41,.18)}
select.disk-select:disabled{background-color:#f6f4ee;color:var(--muted);cursor:not-allowed}
.disk-info{margin-top:12px;border:1px solid var(--line2);background:#fbf9f3;border-radius:14px;padding:12px 13px;min-height:96px}
.di-top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.di-model{font-weight:700;font-size:14.5px;word-break:break-all}
.di-sub{font-size:12.5px;color:var(--muted);margin-top:2px}
.role{font-size:11.5px;font-weight:700;padding:3px 9px;border-radius:999px;white-space:nowrap;flex:none}
.role.src{background:var(--green-soft);color:var(--green);border:1px solid var(--green-line)}
.role.dst{background:var(--red-soft);color:var(--red);border:1px solid var(--red-line)}
.parts{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.part{display:inline-flex;align-items:center;gap:5px;background:#fff;border:1px solid var(--line);
  border-radius:9px;padding:3px 8px;font-size:12px;color:#4b5060}
.part b{color:var(--gold-deep);font-weight:800}
.part em{font-style:normal;color:var(--muted);font-size:11.5px}
.part i{font-style:normal;color:var(--blue);font-size:11px;font-weight:600}
.empty{color:var(--faint);font-size:13.5px;display:flex;align-items:center;justify-content:center;height:70px}

.modes{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:16px}
@media (max-width:680px){.modes{grid-template-columns:1fr}}
.mode-card{position:relative;display:flex;gap:12px;align-items:flex-start;border:1.5px solid var(--line);
  border-radius:16px;padding:14px 15px;cursor:pointer;background:#fff;transition:.16s;user-select:none}
.mode-card:hover{border-color:#d8cdb2;background:#fdfbf6}
.mode-card input{position:absolute;opacity:0;pointer-events:none}
.mode-radio{width:19px;height:19px;border-radius:50%;border:2px solid #cfc6b2;flex:none;margin-top:2px;
  display:grid;place-items:center;transition:.15s;background:#fff}
.mode-radio::after{content:"";width:9px;height:9px;border-radius:50%;background:var(--gold);transform:scale(0);transition:.15s}
.mode-card.checked{border-color:var(--gold);background:var(--gold-soft);box-shadow:0 0 0 3px rgba(240,180,41,.14)}
.mode-card.checked .mode-radio{border-color:var(--gold-deep)}
.mode-card.checked .mode-radio::after{transform:scale(1)}
.mode-title{font-weight:800;font-size:14.5px;display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.mode-desc{font-size:12.8px;color:var(--muted);margin-top:3px;line-height:1.55}
.pill{font-size:11px;font-weight:700;padding:1px 8px;border-radius:999px;background:var(--gold);color:#2a2004}
.pill.green{background:var(--green-soft);color:var(--green);border:1px solid var(--green-line)}
.warnbox{display:flex;gap:10px;align-items:flex-start;background:#fffaf0;border:1px solid var(--gold-line);
  border-radius:14px;padding:11px 14px;font-size:13px;color:#6b5312;margin-top:16px}
.warnbox.red{background:var(--red-soft);border-color:var(--red-line);color:#8c2d2d}
.warnbox svg{flex:none;margin-top:1px}

.field{margin-top:14px}
.field label{display:block;font-size:13px;font-weight:700;color:#4b5060;margin-bottom:6px}
.path-row{display:flex;gap:8px}
.path-row input{flex:1;min-width:0;border:1.5px solid var(--line);border-radius:13px;padding:11px 13px;
  font-size:13.5px;font-family:Consolas,"Cascadia Mono",monospace;color:var(--ink);background:#fff;outline:none;transition:.15s}
.path-row input:focus{border-color:var(--gold);box-shadow:0 0 0 4px rgba(240,180,41,.16)}
.path-row input:disabled{background:#f6f4ee;color:var(--muted)}
.img-info{margin-top:11px;border:1px solid var(--line2);background:#fbf9f3;border-radius:14px;padding:12px 14px;font-size:13px;min-height:52px}
.img-info .kv{display:flex;flex-wrap:wrap;gap:6px 18px}
.img-info .kv div{display:flex;gap:6px}
.img-info .kv span{color:var(--muted)}
.img-info .kv b{font-weight:700}
.img-info .err{color:var(--red);font-size:13px}
.action-bar{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-top:18px;
  background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:15px 18px;box-shadow:var(--shadow);flex-wrap:wrap}
.action-note{font-size:13px;color:var(--muted);max-width:560px}
.action-note b{color:var(--ink)}
footer{margin-top:26px;text-align:center;color:var(--faint);font-size:12.5px;line-height:1.8}

/* modals */
.modal{position:fixed;inset:0;z-index:50;background:rgba(26,24,16,.46);backdrop-filter:blur(5px);
  display:flex;align-items:center;justify-content:center;padding:20px}
.dialog{width:min(520px,100%);background:#fff;border-radius:22px;box-shadow:0 30px 80px rgba(0,0,0,.25);
  padding:22px 22px 18px;animation:pop .2s ease;max-height:92vh;display:flex;flex-direction:column}
.dialog.wide{width:min(680px,100%)}
@keyframes pop{from{opacity:0;transform:translateY(8px) scale(.985)}to{opacity:1;transform:none}}
.dialog-head{display:flex;gap:13px;align-items:flex-start}
.dialog-icon{width:42px;height:42px;border-radius:14px;flex:none;display:grid;place-items:center;font-size:20px;font-weight:800}
.dialog-icon.warn{background:var(--red-soft);color:var(--red)}
.dialog-icon.run{background:var(--gold-soft);color:var(--gold-deep)}
.dialog-icon.ok{background:var(--green-soft);color:var(--green)}
.dialog-icon.err{background:var(--red-soft);color:var(--red)}
.dialog h2{font-size:18px;margin:0;font-weight:800}
.dialog .muted{color:var(--muted);font-size:13px;margin:3px 0 0}
.dialog-body{margin:15px 0 4px;font-size:14px;line-height:1.7;color:#3b4152}
.dialog-body .big-warn{background:var(--red-soft);border:1px solid var(--red-line);color:#8c2d2d;
  border-radius:13px;padding:11px 14px;font-weight:700;margin:10px 0;font-size:14px}
.summary{background:#fbf8f0;border:1px solid var(--line);border-radius:14px;padding:11px 14px;margin:10px 0;font-size:13.5px}
.summary .row{display:flex;justify-content:space-between;gap:12px;padding:3px 0}
.summary .row span{color:var(--muted)}
.summary .row b{text-align:right;word-break:break-all}
.check{display:flex;align-items:flex-start;gap:9px;font-size:13.5px;font-weight:600;cursor:pointer;
  margin-top:12px;user-select:none}
.check input{width:17px;height:17px;margin-top:1px;accent-color:var(--red)}
.dialog-foot{display:flex;justify-content:flex-end;gap:10px;margin-top:16px;flex-wrap:wrap}
.run-pct{margin-left:auto;font-size:26px;font-weight:800;letter-spacing:-.5px;color:var(--gold-deep);font-variant-numeric:tabular-nums}
.run-pct.ok{color:var(--green)}
.run-pct.err{color:var(--red)}
.bar{height:12px;border-radius:999px;background:#efe9db;overflow:hidden;margin-top:14px}
.bar>div{height:100%;width:0%;border-radius:999px;background:linear-gradient(90deg,#ffd15c,#f0a51a);
  transition:width .22s ease;position:relative;overflow:hidden}
.bar>div::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(255,255,255,.45),transparent);
  animation:shine 1.4s linear infinite}
.bar.done>div::after,.bar.err>div::after{animation:none}
.bar.done>div{background:linear-gradient(90deg,#27a871,#17835a)}
.bar.err>div{background:var(--red)}
@keyframes shine{from{transform:translateX(-100%)}to{transform:translateX(100%)}}
.stats{display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums}
.stats b{color:var(--ink)}
.log{margin:12px 0 0;background:#101725;color:#cbd5e1;border-radius:14px;padding:12px 14px;font-size:12.2px;
  line-height:1.65;font-family:Consolas,"Cascadia Mono","Microsoft YaHei UI",monospace;height:176px;overflow:auto;white-space:pre-wrap;word-break:break-word}
.log .errline{color:#fca5a5}
.result-banner{margin-top:12px;border-radius:13px;padding:10px 14px;font-size:13.5px;font-weight:600;display:none}
.result-banner.ok{display:block;background:var(--green-soft);border:1px solid var(--green-line);color:var(--green)}
.result-banner.err{display:block;background:var(--red-soft);border:1px solid var(--red-line);color:#8c2d2d;white-space:pre-wrap}
.spin{animation:spin 1.1s linear infinite;display:inline-block}
@keyframes spin{to{transform:rotate(360deg)}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">
        <svg width="36" height="36" viewBox="0 0 64 64" fill="none">
          <path d="M14 20c1 18 13 30 32 31 2.2.1 3 2.4 1.3 3.8C43 58.6 37.7 60 32 60 18.7 60 8 49.3 8 36c0-6.2 2.4-12.2 6-14.5z" fill="#2a2004" opacity=".88"/>
          <path d="M21 18c7-6 18-8 28-5 2 .6 2 3.4-.1 3.9-9.8 2.3-19 7.5-25.7 15.7C18 38 16 32 16 28c1.5-4 3-7.3 5-10z" fill="#fff8e1" opacity=".55"/>
          <path d="M17 15l4-6" stroke="#2a2004" stroke-width="4.5" stroke-linecap="round" opacity=".88"/>
        </svg>
      </div>
      <div>
        <h1>BananaDoctor</h1>
        <div class="sub"><span data-en="System card repair tool · Repair system card · Primary GPT header rescue">系统卡修复工具 · 修复系统卡 · 主 GPT 头急救</span>　<span id="verLabel"></span></div>
      </div>
    </div>
    <div class="head-right">
      <span id="adminBadge" class="badge ok">检测权限中…</span>
      <button class="btn sm" id="refreshBtn" title="重新扫描磁盘" data-en-title="Rescan disks" data-en="Refresh disks">刷新磁盘</button>
      <button class="btn sm ghost" id="exitBtn" data-en="Exit">退出程序</button>
      <button class="btn sm ghost" id="langBtn" title="切换界面语言 / Switch UI language">English</button>
    </div>
  </header>

  <div id="adminBanner" class="banner hidden">
    <span data-en="Not running as Administrator; physical disks cannot be read or written.">当前没有管理员权限，无法读写物理磁盘。</span>
    <button class="btn sm danger" id="elevateBtn" data-en="Restart as Administrator">以管理员身份重启</button>
  </div>

  <div class="tabs" id="modeTabs">
    <button class="tab-btn active" data-tab="tab-repair"><span class="num">1</span><span data-en="Repair System Card">修复系统卡</span></button>
    <button class="tab-btn" data-tab="tab-gptfix"><span class="num">2</span><span data-en="Fix Primary GPT Header">修复主 GPT 头</span></button>
  </div>

  <section class="tab active" id="tab-repair">
    <div class="grid2">
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title"><span class="step-dot">1</span><span data-en="Raw system image">原始系统镜像</span></div>
          <span class="hint" data-en=".img (system area backed up with DiskGenius)">.img（DiskGenius 备份的系统区）</span>
        </div>
        <div class="path-row">
          <input type="text" id="rpPath" placeholder="选择或填写原始系统镜像，例如 D:\banana-rgds-plus.img" data-en-ph="Select or enter the raw system image, e.g. D:\banana-rgds-plus.img" spellcheck="false">
          <button class="btn" id="rpBrowse" data-en="Browse…">浏览…</button>
        </div>
        <div class="img-info" id="rpInfo">选择原始镜像后显示分区与引导检查结果。</div>
      </div>
      <div class="panel target">
        <div class="panel-head">
          <div class="panel-title"><span class="step-dot">2</span><span data-en="Target card (to be repaired)">目标卡（将被修复）</span></div>
          <span class="hint" data-en="The card to repair">待修复的卡</span>
        </div>
        <select id="rpDst" class="disk-select"></select>
        <div class="disk-info" id="rpDstInfo"></div>
      </div>
    </div>

    <label class="check" style="margin:2px 2px 12px;display:inline-flex">
      <input type="checkbox" id="rpFormat">
      <span data-en-html="Also format the data partition (<b>erases existing saves / games on the card</b>)">同时格式化数据分区（<b>清空卡上已有的存档 / 游戏</b>）</span>
    </label>
    <div class="warnbox">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v5"/><circle cx="12" cy="16.5" r=".6" fill="currentColor"/></svg>
      <span data-en-html="For TF cards that no longer boot after DiskGenius restored the system area, whose partition table lacks <b>banana-data</b>, or whose slim-image restore failed midway: writes bootloader + boot + root-a/b, rebuilds the GPT and creates a <b>banana-data</b> partition filling the remaining capacity, then verifies the boot area byte-for-byte.<br>When &quot;Also format&quot; is unticked: if the card already has a usable exFAT data partition, its <b>saves/games are kept</b> and it is extended to full capacity; otherwise a new empty exFAT partition is created and formatted (label BANANA).">用于修复被 DiskGenius 还原系统区后无法开机、分区表缺少 <b>banana-data</b>、或在精简镜像恢复中途失败的 TF 卡：写入引导 + boot + root-a/b，重建 GPT 并补建 <b>banana-data</b> 分区占满剩余容量，逐字节校验引导区。<br>未勾选「同时格式化」时：若卡上已有可用的 exFAT 数据分区则<b>保留其中的存档/游戏</b>并扩展到满容量；否则自动新建并格式化为空 exFAT（卷标 BANANA）。</span>
    </div>

    <div class="action-bar">
      <div class="action-note" id="rpNote">选择原始系统镜像和目标卡后开始修复。</div>
      <button class="btn primary big" id="rpStart" data-en="Start Repair">开始修复</button>
    </div>
  </section>

  <section class="tab" id="tab-gptfix">
    <div class="panel target">
      <div class="panel-head">
        <div class="panel-title"><span class="step-dot">1</span><span data-en="Target card (black screen / unbootable card)">目标卡（黑屏 / 无法启动的卡）</span></div>
        <span class="hint" data-en="Check first (read-only, does not modify the card)">先检测（只读，不修改卡）</span>
      </div>
      <select id="gfDst" class="disk-select"></select>
      <div class="disk-info" id="gfDstInfo"></div>
      <div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap">
        <button class="btn" id="gfCheck" data-en="Re-check GPT">重新检测 GPT</button>
      </div>
    </div>

    <div class="panel" style="margin-top:16px">
      <div class="panel-head">
        <div class="panel-title"><span class="step-dot">2</span><span data-en="Primary GPT header check result">主 GPT 头检测结果</span></div>
        <span class="hint" data-en="Primary GPT header / entry pointer / backup GPT">主 GPT 头 / 分区表项指针 / 备份 GPT</span>
      </div>
      <div class="img-info" id="gfResult" style="margin-top:0">选择目标卡后点击“重新检测 GPT”。</div>
    </div>

    <div class="warnbox">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v5"/><circle cx="12" cy="16.5" r=".6" fill="currentColor"/></svg>
      <span data-en-html="Applies when partitions, volumes and files look normal on a PC (Windows falls back to the backup GPT when the primary header is bad), but the card <b>black-screens and will not boot</b> in the handheld; often seen after a partition/clone tool rewrote the partition table.<br>This feature only checks and fixes the <b>partition entry pointer</b> in the primary GPT header (LBA 1), recomputing the header CRC when needed, and <b>writes only the single LBA 1 sector</b>; it never modifies partition contents, never formats and never touches partitions or data, and verifies the result by reading it back.">适用症状：在电脑上分区、卷和文件都正常（Windows 主 GPT 头失效时会自动改用备份 GPT），但插回掌机<b>黑屏无法启动</b>；常见于被分区 / 克隆工具改写过分区表之后。<br>
      本功能只检查并修正主 GPT 头（LBA 1）里的<b>分区表项指针</b>（需要时重算头 CRC），<b>只写 LBA 1 这一个扇区</b>；不修改分区表内容、不格式化、不动任何分区与数据，写入后自动回读校验。</span>
    </div>

    <div class="action-bar">
      <div class="action-note" id="gfNote">先检测；仅当检测到“主 GPT 头指针错误且 LBA 2 分区表有效”时可一键修复。</div>
      <button class="btn primary big" id="gfStart" disabled data-en="One-click Fix Primary GPT Header">一键修复主 GPT 头</button>
    </div>
  </section>

  <footer>
    <span data-en="BananaDoctor v1.1.0 · Windows only · Administrator rights required · Keep the card reader connected during operations">BananaDoctor v1.1.0 · 仅支持 Windows · 需要管理员权限 · 请在操作过程中保持读卡器连接稳定</span><br>
    <span data-en="Repair System Card = write idbloader + u-boot + boot + banana-root-a/b from a raw system-area image (.img), rebuild the GPT and create banana-data to fill the remaining capacity · the boot area is verified byte-for-byte after writing">修复系统卡 = 用原始系统区镜像（.img）写入 idbloader + u-boot + boot + banana-root-a/b，重建 GPT 并补建 banana-data 占满剩余容量 · 引导区写入后逐字节校验</span><br>
    <span data-en="Fix Primary GPT Header = fix the partition entry pointer in the primary GPT header (writes only the single LBA 1 sector), leaving partition contents and data untouched">修复主 GPT 头 = 修正主 GPT 头中的分区表项指针（只写 LBA 1 一个扇区），不改分区表内容与数据</span>
  </footer>
</div>

<!-- confirmation modal -->
<div id="confirmModal" class="modal hidden">
  <div class="dialog">
    <div class="dialog-head">
      <div class="dialog-icon warn">!</div>
      <div>
        <h2 id="confirmTitle">确认操作</h2>
        <p class="muted" id="confirmSub"></p>
      </div>
    </div>
    <div class="dialog-body" id="confirmBody"></div>
    <label class="check"><input type="checkbox" id="confirmCheck"><span id="confirmCheckText">我已确认，明白目标磁盘上的所有数据将被清除且无法恢复</span></label>
    <div class="dialog-foot">
      <button class="btn ghost" id="confirmCancel" data-en="Cancel">取消</button>
      <button class="btn danger" id="confirmOk" disabled>确认执行</button>
    </div>
  </div>
</div>

<!-- run modal -->
<div id="runModal" class="modal hidden">
  <div class="dialog wide">
    <div class="dialog-head">
      <div class="dialog-icon run" id="runIcon"><span class="spin">◐</span></div>
      <div style="min-width:0">
        <h2 id="runTitle">正在执行</h2>
        <p class="muted" id="runPhase">准备中…</p>
      </div>
      <div class="run-pct" id="runPct">0%</div>
    </div>
    <div class="bar" id="runBarWrap"><div id="runBar"></div></div>
    <div class="stats">
      <span id="runSize"></span>
      <span id="runSpeed"></span>
      <span id="runEta"></span>
      <span id="runElapsed"></span>
    </div>
    <div class="result-banner" id="runResult"></div>
    <pre class="log" id="runLog"></pre>
    <div class="dialog-foot">
      <button class="btn ghost" id="runCancel" data-en="Cancel task">取消任务</button>
      <button class="btn primary" id="runClose" disabled data-en="Close">关闭</button>
    </div>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const LANG_KEY = 'bananadoctor.lang';
let LANG = (function(){
  try { const v = localStorage.getItem(LANG_KEY); if (v === 'zh' || v === 'en') return v; } catch(e){}
  return /^zh/i.test(navigator.language || '') ? 'zh' : 'en';
})();
function T(zh, en){ return LANG === 'en' ? en : zh; }
const _origFetch = window.fetch.bind(window);
window.fetch = function(u, o){
  o = Object.assign({}, o || {});
  const h = new Headers(o.headers || {});
  h.set('X-Banana-Lang', LANG);
  o.headers = h;
  return _origFetch(u, o);
};
let DISKS = [];
let ADMIN = false;
let JOB = null;
let POLL_TIMER = null;
let LAST_LOG_LEN = 0;
let JOB_LOGS_LEN = -1;
let CONFIRM_CB = null;
let RAW_INFO = null;
let GPT_REPORT = null;
let GPT_REPORT_DISK = null;

let SEL = { rpDst: null, gfDst: null };

function fmtSize(b){
  b = Number(b || 0);
  if (b >= 1073741824) return (b / 1073741824).toFixed(2) + ' GB';
  if (b >= 1048576) return (b / 1048576).toFixed(1) + ' MB';
  if (b >= 1024) return (b / 1024).toFixed(1) + ' KB';
  return b + ' B';
}
function fmtSpeed(bps){
  bps = Number(bps || 0);
  if (bps >= 1048576) return (bps / 1048576).toFixed(1) + ' MB/s';
  if (bps >= 1024) return (bps / 1024).toFixed(0) + ' KB/s';
  return Math.round(bps) + ' B/s';
}
function fmtEta(s){
  if (s == null || !isFinite(s)) return '--';
  s = Math.round(s);
  if (s < 60) return s + T(' 秒', 's');
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return m + T(' 分 ', 'm ') + String(r).padStart(2, '0') + T(' 秒', 's');
  return Math.floor(m / 60) + T(' 小时 ', 'h ') + (m % 60) + T(' 分', 'm');
}
function selectableDisks(){ return DISKS.filter(d => d.selectable); }
function diskByNo(n){ return DISKS.find(d => String(d.number) === String(n)); }

/* ---------- disk selectors ---------- */
function fillSelect(el, list, value){
  el.innerHTML = '';
  if (!list.length){
    const o = document.createElement('option');
    o.value = ''; o.textContent = T('未检测到可用磁盘', 'No disks detected');
    el.appendChild(o); return;
  }
  list.forEach(d => {
    const o = document.createElement('option');
    o.value = d.number;
    o.textContent = T('磁盘 ', 'Disk ') + d.number + ' · ' + d.model + ' · ' + fmtSize(d.size) + (d.bus ? ' · ' + d.bus : '');
    if (String(d.number) === String(value)) o.selected = true;
    el.appendChild(o);
  });
}

function diskInfoHtml(d, role){
  if (!d) return '<div class="empty">' + T('请选择磁盘', 'Select a disk') + '</div>';
  const parts = (d.partitions || []).map(p => {
    const label = p.label || p.fs || T('分区', 'Partition');
    return '<span class="part"><b>#' + p.number + '</b> ' + esc(label) +
      ' <em>' + fmtSize(p.size) + '</em>' + (p.letter ? ' <i>' + esc(p.letter) + ':</i>' : '') + '</span>';
  }).join('');
  return '<div class="di-top"><div><div class="di-model">' + esc(d.model) + '</div>' +
    '<div class="di-sub">' + T('磁盘 ', 'Disk ') + d.number + ' · ' + fmtSize(d.size) + (d.bus ? ' · ' + esc(d.bus) : '') +
    (d.offline ? T(' · 脱机', ' · offline') : '') + '</div></div>' +
    '<span class="role ' + role + '">' + T(role === 'src' ? '读取源' : '写入目标', role === 'src' ? 'Source' : 'Target') + '</span></div>' +
    '<div class="parts">' + (parts || '<span class="hint">' + T('无分区信息', 'No partition info') + '</span>') + '</div>';
}

function normalizeSelectors(){
  const nos = selectableDisks().map(d => d.number);
  if (!nos.length){ SEL.rpDst = null; SEL.gfDst = null; return; }
  if (!nos.includes(Number(SEL.rpDst))) SEL.rpDst = nos[0];
  if (!nos.includes(Number(SEL.gfDst))) SEL.gfDst = nos[0];
}

function renderAll(){
  normalizeSelectors();
  const avail = selectableDisks();
  fillSelect($('rpDst'), avail, SEL.rpDst);
  $('rpDstInfo').innerHTML = diskInfoHtml(diskByNo(SEL.rpDst), 'dst');
  fillSelect($('gfDst'), avail, SEL.gfDst);
  $('gfDstInfo').innerHTML = diskInfoHtml(diskByNo(SEL.gfDst), 'dst');
  updateAll();
}

function updateAll(){
  // repair (raw system image)
  const rd = diskByNo(SEL.rpDst);
  const rawPath = $('rpPath').value.trim();
  const fmt = $('rpFormat').checked;
  $('rpStart').disabled = !(rawPath && rd) || (JOB && JOB.state === 'running');
  if (rawPath && rd && RAW_INFO){
    $('rpNote').innerHTML = T(
      '将把系统区 <b>' + fmtSize(RAW_INFO.payload_mb * 1048576) + '</b> 写入磁盘 <b>' + rd.number +
      '</b>，重建 GPT 并' + (RAW_INFO.data_first_lba ? '补建/扩展 <b>banana-data</b> 占满剩余容量' : '重建数据分区') + '；' +
      (fmt ? '<b>数据分区将被强制格式化（清空）。</b>' : '若卡上已有可用 exFAT 数据分区会保留数据，否则自动新建并格式化。'),
      'Write the <b>' + fmtSize(RAW_INFO.payload_mb * 1048576) + '</b> system area to disk <b>' + rd.number +
      '</b>, rebuild the GPT and ' + (RAW_INFO.data_first_lba ? 'create/extend <b>banana-data</b> to fill the remaining space' : 'rebuild the data partition') + '; ' +
      (fmt ? '<b>the data partition will be force-formatted (erased).</b>' : 'an existing usable exFAT data partition keeps its data; otherwise one is created and formatted.')
    );
  } else if (rawPath && rd){
    $('rpNote').textContent = T('检查原始镜像中…', 'Checking the raw image…');
  } else {
    $('rpNote').textContent = T('选择原始系统镜像和目标卡后开始修复。', 'Choose a raw system image and a target card to start the repair.');
  }
  // primary GPT header fix
  const gd = diskByNo(SEL.gfDst);
  const greps = (GPT_REPORT && gd && GPT_REPORT_DISK === Number(gd.number)) ? GPT_REPORT : null;
  const gRunning = !!(JOB && JOB.state === 'running');
  $('gfStart').disabled = !(gd && greps && greps.fixable) || gRunning;
  if (!gd){
    $('gfNote').textContent = T('请选择目标卡后再检测。', 'Select a target card, then run the check.');
  } else if (!greps){
    $('gfNote').textContent = T('正在读取 GPT，或尚未检测。', 'Reading the GPT, or not checked yet.');
  } else if (greps.issue === null){
    $('gfNote').innerHTML = T('<b style="color:var(--green)">主 GPT 头正常</b>，无需修复。', '<b style="color:var(--green)">Primary GPT header OK</b>; no repair needed.');
  } else if (greps.fixable){
    $('gfNote').innerHTML = T(
      '发现主 GPT 头分区表项指针错误（LBA ' + esc((greps.primary || {}).ent_lba) + ' → LBA ' + esc(greps.fix_lba) + '）。点击右侧按钮<b>只修正该指针</b>，仅写入 LBA 1 一个扇区。',
      'The primary GPT header entry-array pointer is wrong (LBA ' + esc((greps.primary || {}).ent_lba) + ' → LBA ' + esc(greps.fix_lba) + '). The button <b>fixes only that pointer</b> and writes only the single LBA 1 sector.'
    );
  } else {
    $('gfNote').innerHTML = '<b style="color:var(--red)">' + esc(greps.message || T('无法自动修复', 'cannot be fixed automatically')) + '</b>';
  }
}

$('rpDst').addEventListener('change', e => { SEL.rpDst = Number(e.target.value); renderAll(); });
$('gfDst').addEventListener('change', e => {
  SEL.gfDst = Number(e.target.value);
  GPT_REPORT = null; GPT_REPORT_DISK = null;
  renderAll(); fetchGptCheck();
});
$('gfCheck').addEventListener('click', () => fetchGptCheck());
$('rpPath').addEventListener('input', () => { renderRawInfo(null); debounceRawInfo(); });
$('rpFormat').addEventListener('change', () => updateAll());

let rawInfoTimer = null;
function debounceRawInfo(){
  clearTimeout(rawInfoTimer);
  rawInfoTimer = setTimeout(fetchRawInfo, 420);
}
function renderRawInfo(info){
  RAW_INFO = info;
  if (!info){
    $('rpInfo').textContent = T('选择原始镜像后显示分区与引导检查结果。', 'Select a raw image to see its partitions and bootloader check.');
    return;
  }
  const parts = (info.partitions || []).map(p =>
    '<span class="part"><b>' + esc(p.name) + '</b> <em>' + fmtSize(p.size_mb * 1048576) + '</em></span>').join('');
  $('rpInfo').innerHTML = '<div class="kv">' +
    '<div><span>' + T('类型', 'Type') + '</span><b>' + esc(T('原始系统镜像（仅系统区）', 'Raw system image (system area only)')) + '</b></div>' +
    '<div><span>' + T('文件大小', 'File size') + '</span><b>' + fmtSize(info.size) + '</b></div>' +
    '<div><span>' + T('系统区', 'System area') + '</span><b>' + info.payload_mb + ' MB</b></div>' +
    '<div><span>' + T('引导程序', 'Bootloader') + '</span><b style="color:var(--green)">✓ idbloader + u-boot FIT</b></div>' +
    '</div><div class="parts" style="margin-top:8px">' + parts +
    '<span class="part"><b>banana-data</b> <em>' + T('剩余容量（修复时新建/扩展）', 'remaining space (created/extended on repair)') + '</em></span></div>';
}
async function fetchRawInfo(){
  const path = $('rpPath').value.trim();
  if (!path){ renderRawInfo(null); updateAll(); return; }
  try {
    const r = await fetch('/api/raw_info?path=' + encodeURIComponent(path));
    const j = await r.json();
    if (!j.ok){ RAW_INFO = null; $('rpInfo').innerHTML = '<div class="err">' + esc(j.error || T('无法读取原始镜像', 'Cannot read the raw image')) + '</div>'; }
    else { renderRawInfo(j.info); }
  } catch(e){ RAW_INFO = null; $('rpInfo').innerHTML = '<div class="err">' + T('读取原始镜像信息失败', 'Failed to read the raw image info') + '</div>'; }
  updateAll();
}

/* ---------- primary GPT header check / fix ---------- */
function activeTabId(){
  const b = document.querySelector('#modeTabs .tab-btn.active');
  return b ? b.dataset.tab : 'tab-repair';
}
document.querySelectorAll('#modeTabs .tab-btn').forEach(b => {
  b.addEventListener('click', () => {
    document.querySelectorAll('#modeTabs .tab-btn').forEach(x => x.classList.toggle('active', x === b));
    document.querySelectorAll('section.tab').forEach(s => s.classList.toggle('active', s.id === b.dataset.tab));
    if (b.dataset.tab === 'tab-gptfix') fetchGptCheck();
  });
});

function crcHex(v){ return (v == null) ? '—' : ('0x' + (v >>> 0).toString(16).padStart(8, '0')); }
function renderGptReport(rep){
  const p = rep.primary || {}, b = rep.backup || {};
  const entOk = rep.ent_at_header_lba_crc === rep.expected_crc;
  const lba2Ok = rep.ent_at_lba2_crc === rep.expected_crc;
  const okTxt = '<b style="color:var(--green)">' + T('✓ 通过', '✓ Pass') + '</b>';
  const badTxt = '<b style="color:var(--red)">' + T('✗ 失败', '✗ Fail') + '</b>';
  let rows = '';
  if (!p.sig_ok){
    rows += '<div><span>' + T('主 GPT 头（LBA 1）', 'Primary GPT header (LBA 1)') + '</span><b style="color:var(--red)">✗ ' + T('未找到 EFI PART 签名', 'EFI PART signature not found') + '</b></div>';
  } else if (!p.crc_ok){
    rows += '<div><span>' + T('主 GPT 头（LBA 1）', 'Primary GPT header (LBA 1)') + '</span><b style="color:var(--red)">✗ ' + T('头 CRC 校验失败', 'header CRC check failed') + '</b></div>';
  } else {
    rows += '<div><span>' + T('主 GPT 头（LBA 1）', 'Primary GPT header (LBA 1)') + '</span><b style="color:var(--green)">✓ ' + T('有效（签名 + 头 CRC 通过）', 'valid (signature + header CRC pass)') + '</b></div>';
    rows += '<div><span>' + T('分区表项指针', 'Entry array pointer') + '</span><b style="' + (rep.issue === 'ent_lba' ? 'color:var(--red)' : '') + '">LBA ' + esc(p.ent_lba) + (rep.issue === 'ent_lba' ? T('（无效）', ' (invalid)') : '') + '</b></div>';
    rows += '<div><span>' + T('指针处分区表 CRC', 'Array CRC at pointer') + '</span><b>' + (entOk ? '<span style="color:var(--green)">' + crcHex(rep.ent_at_header_lba_crc) + ' ✓</span>' : '<span style="color:var(--red)">' + crcHex(rep.ent_at_header_lba_crc) + ' ✗</span>') + ' <span class="hint">' + T('期望 ', 'expected ') + crcHex(rep.expected_crc) + '</span></b></div>';
    rows += '<div><span>' + T('LBA 2 分区表 CRC', 'LBA 2 array CRC') + '</span><b>' + (lba2Ok ? '<span style="color:var(--green)">' + crcHex(rep.ent_at_lba2_crc) + ' ✓</span>' : '<span style="color:var(--muted)">' + crcHex(rep.ent_at_lba2_crc) + '</span>') + '</b></div>';
  }
  rows += '<div><span>' + T('备份 GPT 头（LBA ', 'Backup GPT header (LBA ') + esc(b.lba != null ? b.lba : '?') + T('）', ')') + '</span>' + (b.valid ? '<b style="color:var(--green)">✓ ' + T('有效', 'valid') + '</b>' : '<b style="color:var(--muted)">' + (b.sig_ok ? T('CRC 校验失败', 'CRC check failed') : T('未找到', 'not found')) + '</b>') + '</div>';
  if (rep.backup_entries_lba){
    rows += '<div><span>' + T('备份分区表（LBA ', 'Backup partition array (LBA ') + esc(rep.backup_entries_lba) + T('）', ')') + '</span>' + (rep.backup_entries_crc === rep.expected_crc ? okTxt : badTxt) + '</div>';
  }
  const healthy = (rep.issue === null);
  const col = healthy ? 'var(--green)' : (rep.fixable ? 'var(--gold-deep)' : 'var(--red)');
  const bg = healthy ? 'var(--green-soft)' : (rep.fixable ? 'var(--gold-soft)' : 'var(--red-soft)');
  $('gfResult').innerHTML = '<div class="kv" style="flex-direction:column;gap:5px">' + rows + '</div>' +
    '<div style="margin-top:10px;padding:10px 12px;border-radius:12px;background:' + bg + ';color:' + col + ';font-weight:700;line-height:1.6">' + esc(rep.message) + '</div>' +
    (rep.fixable ? '<div class="hint" style="margin-top:8px">' + T(
      '修复动作：仅把主 GPT 头中的分区表项指针改为 <b>LBA ' + esc(rep.fix_lba) + '</b> 并重算头 CRC；只写入 LBA 1 一个扇区，不改动分区表内容与任何数据。',
      'Repair action: change only the partition entry pointer in the primary GPT header to <b>LBA ' + esc(rep.fix_lba) + '</b> and recompute the header CRC; writes only the single LBA 1 sector, leaving partition contents and all data untouched.'
    ) + '</div>' : '');
}

async function fetchGptCheck(){
  const d = diskByNo(SEL.gfDst);
  if (!d){
    GPT_REPORT = null; GPT_REPORT_DISK = null;
    $('gfResult').textContent = T('请选择目标卡。', 'Select a target card.');
    updateAll(); return;
  }
  const myNo = Number(d.number);
  $('gfResult').innerHTML = '<span class="hint">' + T('正在读取 GPT（只读，不修改卡）…', 'Reading the GPT (read-only, does not modify the card)…') + '</span>';
  try {
    const r = await fetch('/api/gpt_check?dst=' + encodeURIComponent(myNo));
    const j = await r.json();
    if (!j.ok){
      GPT_REPORT = null; GPT_REPORT_DISK = null;
      $('gfResult').innerHTML = '<div class="err">' + esc(j.error || T('检测失败', 'Check failed')) + '</div>';
    } else if (SEL.gfDst != null && Number(SEL.gfDst) === myNo){
      GPT_REPORT = j.report; GPT_REPORT_DISK = myNo;
      renderGptReport(j.report);
    }
  } catch(e){
    GPT_REPORT = null; GPT_REPORT_DISK = null;
    $('gfResult').innerHTML = '<div class="err">' + T('检测请求失败', 'Check request failed') + '</div>';
  }
  updateAll();
}

/* ---------- load disks ---------- */
function setAdminBadge(){
  const badge = $('adminBadge');
  if (ADMIN){ badge.className = 'badge ok'; badge.textContent = T('● 管理员权限', '● Administrator'); }
  else { badge.className = 'badge bad'; badge.textContent = T('● 无管理员权限', '● No administrator rights'); }
}
async function loadDisks(){
  try {
    const r = await fetch('/api/disks');
    const j = await r.json();
    if (!j.ok){ alert(T('获取磁盘列表失败：', 'Failed to get the disk list: ') + (j.error || '')); return; }
    DISKS = j.disks || [];
    ADMIN = !!j.admin;
    setAdminBadge();
    $('adminBanner').classList.toggle('hidden', ADMIN);
    renderAll();
    if (activeTabId() === 'tab-gptfix' && !(JOB && JOB.state === 'running')){ GPT_REPORT = null; fetchGptCheck(); }
  } catch(e){
    $('adminBadge').className = 'badge bad';
    $('adminBadge').textContent = T('● 连接服务失败', '● Service unreachable');
  }
}
$('refreshBtn').addEventListener('click', () => loadDisks());
$('elevateBtn').addEventListener('click', async () => {
  if (JOB && JOB.state === 'running'){ alert(T('任务运行中，无法重启', 'A task is running; cannot restart')); return; }
  const r = await fetch('/api/elevate', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  const j = await r.json();
  if (!j.ok) alert(j.error || T('提权失败', 'Elevation failed'));
});
$('exitBtn').addEventListener('click', async () => {
  if (JOB && JOB.state === 'running'){ alert(T('任务运行中，请先完成或取消任务', 'A task is running; finish or cancel it first')); return; }
  if (!confirm(T('确定退出 BananaDoctor？', 'Exit BananaDoctor?'))) return;
  try { await fetch('/api/exit', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}); } catch(e){}
  document.body.innerHTML = '<div style="display:grid;place-items:center;height:100vh;font-family:sans-serif;color:#555">' + T('BananaDoctor 已退出，可以关闭此页面。', 'BananaDoctor has exited; you can close this page.') + '</div>';
});

/* ---------- browse buttons ---------- */
async function browse(mode, inputId, filter){
  const init = $(inputId).value.trim();
  const r = await fetch('/api/browse', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({mode: mode, initial: init, filter: filter || 'img'})});
  const j = await r.json();
  if (j.ok && j.path){
    $(inputId).value = j.path;
    if (inputId === 'rpPath') fetchRawInfo();
    updateAll();
  }
}
$('rpBrowse').addEventListener('click', () => browse('open', 'rpPath', 'img'));

/* ---------- confirmation ---------- */
function openConfirm({title, sub, html, okText, okClass, checkText, onOk}){
  $('confirmTitle').textContent = title || T('确认操作', 'Confirm action');
  $('confirmSub').textContent = sub || '';
  $('confirmBody').innerHTML = html || '';
  $('confirmCheckText').textContent = checkText || T('我已确认，明白目标磁盘上的所有数据将被清除且无法恢复', 'I understand all data on the target disk will be erased and cannot be recovered');
  $('confirmCheck').checked = false;
  const ok = $('confirmOk');
  ok.textContent = okText || T('确认执行', 'Confirm');
  ok.className = 'btn ' + (okClass || 'danger');
  ok.disabled = true;
  CONFIRM_CB = onOk;
  $('confirmModal').classList.remove('hidden');
}
$('confirmCheck').addEventListener('change', e => { $('confirmOk').disabled = !e.target.checked; });
$('confirmCancel').addEventListener('click', () => { $('confirmModal').classList.add('hidden'); CONFIRM_CB = null; });
$('confirmOk').addEventListener('click', () => {
  const cb = CONFIRM_CB;
  $('confirmModal').classList.add('hidden');
  CONFIRM_CB = null;
  if (cb) cb();
});

function diskSummaryRow(label, d){
  return '<div class="row"><span>' + esc(label) + '</span><b>' + (d ? (T('磁盘 ', 'Disk ') + d.number + ' · ' + esc(d.model) + ' · ' + fmtSize(d.size)) : T('未选择', 'Not selected')) + '</b></div>';
}

/* ---------- start actions ---------- */
$('rpStart').addEventListener('click', () => {
  const path = $('rpPath').value.trim();
  const d = diskByNo(SEL.rpDst);
  const fmt = $('rpFormat').checked;
  if (!path){ alert(T('请先选择原始系统镜像（.img）', 'Select a raw system image (.img) first')); return; }
  if (!d){ alert(T('请选择目标卡', 'Select a target card')); return; }
  const info = RAW_INFO;
  const partTxt = info && info.partitions ? info.partitions.map(p => p.name).join(' / ') : 'boot / banana-root-a / banana-root-b';
  const rowCard = diskSummaryRow(T('目标卡（将被重建分区表）', 'Target card (partition table will be rebuilt)'), d);
  const html = T(
    '<div class="summary">' +
      '<div class="row"><span>原始系统镜像</span><b>' + esc(path) + '</b></div>' +
      '<div class="row"><span>镜像内容</span><b>' + esc(partTxt) + (info ? ' · 系统区 ' + info.payload_mb + ' MB' : '') + '</b></div>' +
      rowCard + '</div>' +
      '<div class="big-warn">目标卡（磁盘 ' + d.number + '）的原有分区表将被重建；' +
        (fmt ? '数据分区将被强制格式化，卡上<b>所有数据将被清空</b>！' : '若卡上没有可用的 exFAT 数据分区，将新建并格式化数据分区，卡上原有数据会被清空！') +
      '</div>' +
      '<div>修复将写入引导（idbloader + u-boot）与系统区，重建 GPT 并补建 <b>banana-data</b> 占满剩余容量，写入后逐字节校验引导区；目标卡可直接插回掌机使用。</div>',
    '<div class="summary">' +
      '<div class="row"><span>Raw system image</span><b>' + esc(path) + '</b></div>' +
      '<div class="row"><span>Image contents</span><b>' + esc(partTxt) + (info ? ' · system area ' + info.payload_mb + ' MB' : '') + '</b></div>' +
      rowCard + '</div>' +
      '<div class="big-warn">The partition table of the target card (disk ' + d.number + ') will be rebuilt; ' +
        (fmt ? 'the data partition will be force-formatted, so <b>all data on the card will be erased</b>!' : 'if the card has no usable exFAT data partition, a new one will be created and formatted, erasing any existing data on the card!') +
      '</div>' +
      '<div>The repair writes the bootloader (idbloader + u-boot) and system area, rebuilds the GPT and creates <b>banana-data</b> to fill the remaining capacity, then verifies the boot area byte-for-byte; the card is ready to go back into the handheld.</div>'
  );
  openConfirm({
    title: T('开始修复系统卡？', 'Start repairing the system card?'), sub: T(d.model + '（磁盘 ' + d.number + '）', d.model + ' (disk ' + d.number + ')'),
    html: html, okText: T('开始修复', 'Start Repair'),
    checkText: T('我已确认目标卡将被重建分区表，开始修复', 'I confirm the target card partition table will be rebuilt; start the repair'),
    onOk: () => startJob({kind: 'repair', path: path, dst: d.number, format: fmt})
  });
});

$('gfStart').addEventListener('click', () => {
  const d = diskByNo(SEL.gfDst);
  const rep = (GPT_REPORT && GPT_REPORT_DISK === Number(SEL.gfDst)) ? GPT_REPORT : null;
  if (!d || !rep || !rep.fixable){ alert(T('当前没有可自动修复的主 GPT 头问题，请先点击“重新检测 GPT”。', 'There is no automatically fixable primary GPT header issue right now; click “Re-check GPT” first.')); return; }
  const p = rep.primary || {};
  const rowCard = diskSummaryRow(T('目标卡', 'Target card'), d);
  const html = T(
    '<div class="summary">' + rowCard +
      '<div class="row"><span>当前分区表项指针</span><b>LBA ' + esc(p.ent_lba) + '（无效）</b></div>' +
      '<div class="row"><span>有效分区表位置</span><b>LBA ' + esc(rep.fix_lba) + '（CRC 校验通过）</b></div>' +
      '<div class="row"><span>写入范围</span><b>仅 LBA 1（主 GPT 头），1 个扇区</b></div></div>' +
      '<div>只修正主 GPT 头里的<b>分区表项指针</b>并重算头部 CRC，<b>不修改分区表内容、不格式化、不写入任何分区或数据</b>；写入后立即回读校验。</div>',
    '<div class="summary">' + rowCard +
      '<div class="row"><span>Current entry pointer</span><b>LBA ' + esc(p.ent_lba) + ' (invalid)</b></div>' +
      '<div class="row"><span>Valid array location</span><b>LBA ' + esc(rep.fix_lba) + ' (CRC passes)</b></div>' +
      '<div class="row"><span>Write scope</span><b>Only LBA 1 (primary GPT header), 1 sector</b></div></div>' +
      '<div>Changes only the <b>partition entry pointer</b> in the primary GPT header and recomputes the header CRC; <b>does not modify partition contents, does not format, does not write to any partition or data</b>; verifies by reading back immediately.</div>'
  );
  openConfirm({
    title: T('修复主 GPT 头？', 'Fix the primary GPT header?'), sub: T(d.model + '（磁盘 ' + d.number + '）', d.model + ' (disk ' + d.number + ')'),
    html: html, okText: T('修复主 GPT 头', 'Fix Primary GPT Header'), okClass: 'primary',
    checkText: T('我已确认仅写入主 GPT 头（LBA 1）这一个扇区', 'I confirm only the single LBA 1 sector (primary GPT header) will be written'),
    onOk: () => startJob({kind: 'gptfix', dst: d.number})
  });
});

async function startJob(payload){
  try {
    const r = await fetch('/api/start', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
    const j = await r.json();
    if (!j.ok){ alert(T('无法开始：', 'Cannot start: ') + (j.error || T('未知错误', 'unknown error'))); return; }
    JOB = j.job;
    LAST_LOG_LEN = -1;
    openRunModal();
    pollJob();
  } catch(e){ alert(T('请求失败：', 'Request failed: ') + e); }
}

/* ---------- run modal ---------- */
function openRunModal(){
  $('runModal').classList.remove('hidden');
  $('runClose').disabled = true;
  $('runCancel').classList.remove('hidden');
  $('runCancel').disabled = false;
  $('runResult').className = 'result-banner';
  $('runResult').textContent = '';
  $('runIcon').className = 'dialog-icon run';
  $('runIcon').innerHTML = '<span class="spin">◐</span>';
  $('runPct').className = 'run-pct';
  $('runBarWrap').className = 'bar';
  $('runLog').innerHTML = '';
  $('runTitle').textContent = (JOB && JOB.title) || T('正在执行', 'Running');
  $('runPhase').textContent = T('准备中…', 'Preparing…');
  $('runPct').textContent = '0%';
  $('runBar').style.width = '0%';
}
function renderJob(job){
  if (!job) return;
  $('runTitle').textContent = job.title || T('任务', 'Task');
  $('runPhase').textContent = job.phase || '';
  $('runPct').textContent = Math.round(job.percent || 0) + '%';
  $('runBar').style.width = Math.max(0, Math.min(100, job.percent || 0)) + '%';

  let sizeTxt = '', speedTxt = '', etaTxt = '';
  if (job.total > 0 && job.state === 'running'){
    sizeTxt = T('已处理 ', 'Processed ') + '<b>' + fmtSize(job.done) + '</b> / ' + fmtSize(job.total);
    if (job.speed > 0){
      speedTxt = T('速度 ', 'Speed ') + '<b>' + fmtSpeed(job.speed) + '</b>';
      etaTxt = T('剩余约 ', 'ETA ') + '<b>' + fmtEta(job.eta) + '</b>';
    }
  } else if (job.total > 0){
    sizeTxt = T('数据量 ', 'Total ') + '<b>' + fmtSize(job.total) + '</b>';
  }
  $('runSize').innerHTML = sizeTxt;
  $('runSpeed').innerHTML = speedTxt;
  $('runEta').innerHTML = etaTxt;
  $('runElapsed').innerHTML = T('用时 ', 'Elapsed ') + '<b>' + fmtEta(job.elapsed) + '</b>';

  const logEl = $('runLog');
  if (JOB_LOGS_LEN !== (job.logs ? job.logs.length : 0) || LAST_LOG_LEN < 0){
    JOB_LOGS_LEN = job.logs ? job.logs.length : 0;
    LAST_LOG_LEN = JOB_LOGS_LEN;
    logEl.innerHTML = (job.logs || []).map(l => {
      const safe = esc(l);
      return /错误|Error|失败|failed|Failed|error/.test(l) ? '<span class="errline">' + safe + '</span>' : safe;
    }).join('\n');
    logEl.scrollTop = logEl.scrollHeight;
  }

  if (job.state === 'done'){
    $('runIcon').className = 'dialog-icon ok';
    $('runIcon').innerHTML = '✓';
    $('runPct').className = 'run-pct ok';
    $('runBarWrap').className = 'bar done';
    $('runClose').disabled = false;
    $('runCancel').classList.add('hidden');
    const rb = $('runResult');
    rb.className = 'result-banner ok';
    if (job.kind === 'gptfix'){
      const r = job.result || {};
      rb.textContent = r.changed
        ? T('主 GPT 头已修正并校验通过（分区表项指针 LBA ' + r.old_ent_lba + ' → LBA ' + r.new_ent_lba + '），分区与数据未改动；请安全弹出后插回掌机尝试开机。',
            'Primary GPT header fixed and verified (entry pointer LBA ' + r.old_ent_lba + ' → LBA ' + r.new_ent_lba + '); partitions and data are untouched. Safely eject the card, put it back in the handheld and try booting.')
        : T('主 GPT 头正常，无需修改（未写入任何数据）。',
            'The primary GPT header is OK; nothing needed changing (no data was written).');
    } else {
      rb.textContent = T(
        '修复完成：引导区已校验，banana-data 已占满剩余容量' + (job.result && job.result.data_preserved ? '（原数据已保留）' : '（空 exFAT）') + '，目标卡可直接插回掌机使用。',
        'Repair complete: boot area verified, banana-data fills the remaining capacity' + (job.result && job.result.data_preserved ? ' (existing data kept)' : ' (empty exFAT)') + '; the card is ready to go back into the handheld.'
      );
    }
  } else if (job.state === 'error' || job.state === 'cancelled'){
    const isErr = job.state === 'error';
    $('runIcon').className = 'dialog-icon err';
    $('runIcon').innerHTML = '✕';
    $('runPct').className = 'run-pct err';
    $('runBarWrap').className = 'bar err';
    $('runClose').disabled = false;
    $('runCancel').classList.add('hidden');
    const rb = $('runResult');
    rb.className = 'result-banner err';
    rb.textContent = isErr ? (T('失败：', 'Failed: ') + (job.error || T('未知错误', 'unknown error')))
      : (job.kind === 'gptfix' ? T('任务已取消，未修改主 GPT 头。', 'Task cancelled; the primary GPT header was not modified.')
                               : T('任务已取消。目标卡可能处于未完成状态，请重新执行。', 'Task cancelled. The target card may be in an incomplete state; run the repair again.'));
  } else {
    $('runIcon').className = 'dialog-icon run';
    $('runIcon').innerHTML = '<span class="spin">◐</span>';
    $('runPct').className = 'run-pct';
    $('runBarWrap').className = 'bar';
    $('runClose').disabled = true;
    $('runCancel').classList.remove('hidden');
    $('runCancel').disabled = false;
  }
}

async function pollJob(){
  clearTimeout(POLL_TIMER);
  try {
    const r = await fetch('/api/job');
    const j = await r.json();
    if (j.job){
      JOB = j.job;
      if (!$('runModal').classList.contains('hidden')) renderJob(JOB);
      if (JOB.state === 'running'){ POLL_TIMER = setTimeout(pollJob, 350); return; }
      // finished
      if (!$('runModal').classList.contains('hidden')) renderJob(JOB);
      loadDisks();
    }
  } catch(e){
    POLL_TIMER = setTimeout(pollJob, 800);
  }
}

$('runCancel').addEventListener('click', async () => {
  if (!JOB || JOB.state !== 'running') return;
  if (!confirm(T('确定取消当前任务？取消后目标卡可能处于未完成状态，需要重新执行。', 'Cancel the current task? The target card may be left in an incomplete state and the task will need to be run again.'))) return;
  $('runCancel').disabled = true;
  try { await fetch('/api/job/cancel', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}); } catch(e){}
});
$('runClose').addEventListener('click', () => {
  $('runModal').classList.add('hidden');
  loadDisks();
});

/* ---------- language ---------- */
function applyStaticLang(){
  document.documentElement.lang = LANG === 'en' ? 'en' : 'zh-CN';
  document.title = T('BananaDoctor · 系统卡修复工具', 'BananaDoctor · System Card Repair');
  document.querySelectorAll('[data-en]').forEach(el => {
    if (el.dataset.zh === undefined) el.dataset.zh = el.textContent;
    el.textContent = LANG === 'en' ? el.dataset.en : el.dataset.zh;
  });
  document.querySelectorAll('[data-en-html]').forEach(el => {
    if (el.dataset.zhHtml === undefined) el.dataset.zhHtml = el.innerHTML;
    el.innerHTML = LANG === 'en' ? el.dataset.enHtml : el.dataset.zhHtml;
  });
  document.querySelectorAll('[data-en-ph]').forEach(el => {
    if (el.dataset.zhPh === undefined) el.dataset.zhPh = el.placeholder;
    el.placeholder = LANG === 'en' ? el.dataset.enPh : el.dataset.zhPh;
  });
  document.querySelectorAll('[data-en-title]').forEach(el => {
    if (el.dataset.zhTitle === undefined) el.dataset.zhTitle = el.title;
    el.title = LANG === 'en' ? el.dataset.enTitle : el.dataset.zhTitle;
  });
  const lb = $('langBtn'); if (lb) lb.textContent = LANG === 'en' ? '中文' : 'English';
}
async function refreshJobView(){
  try {
    const r = await fetch('/api/job'); const j = await r.json();
    if (j.job){ JOB = j.job; if (!$('runModal').classList.contains('hidden')) renderJob(JOB); }
  } catch(e){}
}
$('langBtn').addEventListener('click', async () => {
  LANG = LANG === 'en' ? 'zh' : 'en';
  try { localStorage.setItem(LANG_KEY, LANG); } catch(e){}
  applyStaticLang();
  setAdminBadge();
  renderAll();
  if (RAW_INFO) await fetchRawInfo(); else renderRawInfo(null);
  if (activeTabId() === 'tab-gptfix' && diskByNo(SEL.gfDst)){ await fetchGptCheck(); }
  else if (!GPT_REPORT || LANG === 'zh'){ GPT_REPORT = null; GPT_REPORT_DISK = null; $('gfResult').textContent = T('选择目标卡后点击“重新检测 GPT”。', 'Select a target card and click “Re-check GPT”.'); }
  if (JOB) await refreshJobView();
  await loadDisks();
});

/* init */
(async function(){
  applyStaticLang();
  renderRawInfo(null);
  try {
    const r = await fetch('/api/ping'); const j = await r.json();
    $('verLabel').textContent = 'v' + j.version;
  } catch(e){}
  await loadDisks();
  // If a job is already running (page refreshed), show it
  try {
    const r = await fetch('/api/job'); const j = await r.json();
    if (j.job){ JOB = j.job; openRunModal(); renderJob(JOB); pollJob(); }
  } catch(e){}
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    args = sys.argv[1:]
    no_browser = "--no-browser" in args
    port = DEFAULT_PORT

    # Single-instance check (unless explicitly testing with --no-browser)
    if not no_browser:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port, timeout=0.6) as r:
                data = json.loads(r.read().decode("utf-8"))
                if data.get("app") == APP_NAME:
                    webbrowser.open("http://127.0.0.1:%d/" % port)
                    return
        except Exception:
            pass

    server = None
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
    server.daemon_threads = True
    url = "http://127.0.0.1:%d/" % port
    print("%s v%s running at %s (admin=%s)" % (APP_NAME, VERSION, url, is_admin()), flush=True)
    if not no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
