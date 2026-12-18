# BananaDoctor · System Card Repair

**中文** | **English**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/acggxx/BananaDoctor)](https://github.com/acggxx/BananaDoctor/releases)

> Download: get the latest `BananaDoctor.exe` from [Releases](https://github.com/acggxx/BananaDoctor/releases) (single-file Windows x64, no Python installation needed).

BananaDoctor is a standalone **system card repair** tool split out of BananaClone, with two tabs:

1. **Repair System Card**: restore an unbootable BananaOS TF card using a raw system-area image (e.g. a `.img` backed up with DiskGenius).
   Choose the raw system image → choose the target card → (optional) tick to also format the data partition → click "Start Repair".
2. **Fix Primary GPT Header (new in v1.1.0, black-screen rescue)**: when the card shows partitions and files normally on a PC but the handheld black-screens on boot, inspect and fix the partition entry array pointer in the primary GPT header in one click (writes only the single LBA 1 sector; leaves partition table contents and all data untouched).

> The UI is **bilingual (Chinese / English)**: it follows the browser language by default, and the **English / 中文** button in the top-right corner switches at any time and remembers the choice (static labels, dialogs, progress logs, GPT reports and error messages are all bilingual).

## When to Use

- You backed up a working card as an `.img` with DiskGenius, then restored the image to another card and it no longer boots (the GPT is missing the `banana-data` partition).
- A slim-image restore failed halfway, leaving the target card's partition table damaged or missing `banana-data`.
- The card's existing exFAT data partition is still intact (saves / games) and you only want to fix boot and the partition table.
- **Partitions and files look fine on a PC, but the handheld black-screens on boot**: the primary GPT header's `partition_entry_lba` pointer is corrupted (Windows falls back to the backup GPT so it looks healthy, while U-Boot only reads the primary GPT header) → use the "Fix Primary GPT Header" tab.

## Fix Primary GPT Header (black-screen rescue)

Applies when: the card shows partitions, volume labels and files normally on Windows, but black-screens / won't enter the OS in the handheld; usually caused by a partition or cloning tool rewriting the GPT so the "partition entry array location" pointer in the primary GPT header points to a garbage location (e.g. LBA 18733), while the real partition table is still at LBA 2 with a valid CRC.

1. Open the **Fix Primary GPT Header** tab, choose the target card; the tool automatically performs a **read-only check** (or click "Re-check GPT").
2. The report lists: primary GPT header signature / header CRC, partition entry pointer, partition array CRC at that pointer vs. expected, LBA 2 partition array CRC, backup GPT header and backup partition array.
3. A one-click repair is allowed (and the button enabled) only when all of the following hold:
   - the primary GPT header signature and header CRC are valid;
   - the partition array CRC at the pointer recorded in the primary GPT header does not match;
   - the partition array at LBA 2 (the standard primary array location) matches the expected CRC recorded in the primary GPT header.
4. Click **One-click Fix Primary GPT Header** → the confirmation dialog shows "current pointer → valid location" and "writes only the single LBA 1 sector" → tick to confirm and run.
5. The repair does only two things: set the primary GPT header's `partition_entry_lba` to 2, recompute the header CRC, write the single LBA 1 sector, then read it back to verify.
   **It does not modify partition table contents, format anything, or write to any partition or data**; the backup GPT and all data remain as they were.
6. If the primary GPT header signature / CRC itself is damaged, or the LBA 2 array is also invalid, the tool only reports the diagnosis and **writes nothing**; use "Repair System Card" instead.

Related API: `GET /api/gpt_check?dst=<disk number>` (read-only diagnosis, returns a report); `POST /api/start` with `{"kind": "gptfix", "dst": <disk number>}` (write task; re-checks automatically when the task ends).

## Workflow

1. Double-click `BananaDoctor.exe` (ships with an admin manifest; confirm the UAC prompt). The browser opens the local UI automatically (`http://127.0.0.1:47622/`).
2. Under "Raw System Image" choose an original `.img` (the system area backed up by DiskGenius). The UI immediately shows:
   - file size, system area size (MB), partition list inside the image (boot / banana-root-a / banana-root-b);
   - bootloader check: `idbloader (RKNS)` and `u-boot FIT (d00dfeed)` must both be present, otherwise the image is rejected.
3. "Target Card" lists only removable disks in USB/SD readers (system disks and internal drives never appear in the list).
4. Optional: tick "Also format data partition" to force-clear existing saves / games on the card.
   - **Unticked** (default): if the target card already has a usable exFAT data partition at the `banana-data` start position, **existing data is kept** and the partition is extended to fill the remaining capacity; otherwise a new empty exFAT partition is created (label `BANANA`).
   - **Ticked**: reformat to an empty exFAT partition regardless of any existing data partition.
5. Click **Start Repair** → a confirmation dialog appears (image path, partitions, target card, data-erasure warning) → tick to confirm → click "Start Repair".
6. Repair steps (with live progress and log):
   1. Clean the target card's partition table;
   2. Write the raw image's system area (idbloader + u-boot FIT + boot + banana-root-a/b);
   3. **Read back the first 16 MB and verify the boot area byte for byte**;
   4. Rebuild the GPT (new disk GUID, primary/backup GPT and CRCs regenerated), create/extend the `banana-data` partition to fill the remaining capacity of the target card;
   5. Keep the data partition or format it (exFAT, label `BANANA`), extending it to full capacity when needed.
7. When done it shows "Repair complete: boot area verified, banana-data fills the remaining capacity (existing data kept / empty exFAT)"; the TF card is ready to go back into the handheld.

## Safety Design (same repair core as BananaClone)

| Mechanism | Description |
| --- | --- |
| Administrator rights | Reading/writing physical disks needs admin rights; without elevation the UI shows a banner with a one-click "Restart as Administrator" |
| Removable disks only | The target card must be external storage in a USB/SD reader; system disks / boot disks cannot be selected |
| Capacity check | Rejects the target card with a minimum-capacity message if it cannot hold the system area plus the minimum data partition |
| Bootloader check | Before repairing, checks the image for `RKNS` (idbloader) and `d00dfeed` (u-boot FIT) and refuses if either is missing |
| Mask primary GPT while writing | When writing the system area, the old primary GPT inside the image is zeroed; after all writes finish the new GPT adapted to the target card is written in one go, so Windows cannot mount the partition mid-write and invalidate the write handle (`Errno 9`) |
| Boot area read-back | After writing, reads back the first 16 MB (excluding the MBR disk signature and the GPT header area) and compares byte for byte |
| Retry on failure | Write / clean errors such as `EBADF` automatically reopen the disk and retry up to 3 times, reporting errors with disk number, offset and bytes written |
| Offline disk handling | Automatically brings offline disks online (DiskPart online / `Set-Disk -IsOffline $false`) before cleaning and writing |

## Relationship to BananaClone

- Both share the same repair core (GPT parsing / repair, boot writing and verification, partition rebuild, exFAT formatting).
- BananaClone keeps the full feature set (card-to-card cloning, image creation, image restore, system card repair);
- BananaDoctor keeps only "Repair System Card" with a simpler UI and excludes cloning / image code and APIs; default port `47622` (BananaClone uses `47620`, BananaMaker uses `47621`), so they can run side by side.

## Layout

```
BananaDoctor/
├─ bananadoctor.py       main program (backend + embedded front-end page, single file)
├─ BananaDoctor.spec     PyInstaller config
├─ build.bat             one-click build
├─ assets/
│  ├─ icon.ico           app icon
│  └─ icon.png
├─ tests/
│  └─ test_core.py       unit tests (44 tests, never touch real disks)
└─ tools/
   └─ make_icon.py       icon generator (needs Pillow)
```

## Build and Test

```bat
python -m unittest discover -s tests
build.bat
```

Output: `dist\BananaDoctor.exe` (single file, no console window, `uac_admin` manifest).

For debugging, `python bananadoctor.py --no-browser` starts only the local service without opening the browser; the page always listens on `127.0.0.1:47622` (automatically picks another port if busy).

## Versions

- v1.0.0: first standalone version, split "Repair System Card" out of BananaClone v1.2.0.
- v1.1.0: adds the "Fix Primary GPT Header" tab: read-only inspection of the primary / backup GPT headers and partition entry pointer, one-click fix of a wrong partition entry pointer to LBA 2 with header CRC recomputed (writes only the single LBA 1 sector; leaves partitions and data untouched), new `/api/gpt_check` endpoint and `gptfix` task type.

## License

[MIT](LICENSE) © 2026 acggxx

> This tool reads and writes physical disks directly and will erase the target card's partition table and rebuild it. Use it only when you are certain which card you are targeting; the user bears responsibility for any data loss caused by misuse.
