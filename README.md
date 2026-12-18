# BananaDoctor · 系统卡修复

**中文** | [English](README.en.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/acggxx/BananaDoctor)](https://github.com/acggxx/BananaDoctor/releases)

> 下载：到 [Releases](https://github.com/acggxx/BananaDoctor/releases) 获取最新版 `BananaDoctor.exe`（Windows x64 单文件，无需安装 Python）。

BananaDoctor 是从 BananaClone 中拆分出来的 **系统卡修复** 独立工具，包含两个功能页签：

1. **修复系统卡**：用原始系统区镜像（如 DiskGenius 备份出来的 `.img`）修复无法开机的 BananaOS TF 卡。
   选择原始系统镜像 → 选择目标卡 →（可选）勾选同时格式化数据分区 → 点击「开始修复」。
2. **修复主 GPT 头（v1.1.0 新增，黑屏急救）**：卡在电脑上看分区、文件都正常，但插回掌机黑屏无法启动时，
   检查并一键修正主 GPT 头里的分区表项指针（只写 LBA 1 一个扇区，不动分区表内容与任何数据）。

> 界面支持**中 / 英双语**：默认跟随浏览器语言，右上角 **English / 中文** 按钮可随时切换并记住选择（静态文案、确认框、进度日志、GPT 检测报告与错误提示均为双语）。

## 适用场景

- 用 DiskGenius 把可正常开机的卡备份为 `.img`，再「恢复映像到磁盘」到另一张卡后无法开机（GPT 缺少 `banana-data` 分区）。
- 精简镜像恢复中途失败、目标卡分区表损坏或缺少 `banana-data`。
- 卡上原有 exFAT 数据分区还在（存档 / 游戏），只想修好引导与分区表。
- **电脑上分区和文件都正常，但掌机黑屏无法启动**：主 GPT 头的 `partition_entry_lba` 指针损坏（Windows 会回退使用备份 GPT 所以看起来正常，U-Boot 只认主 GPT 头）→ 用「修复主 GPT 头」页签。

## 修复主 GPT 头（黑屏急救）

适用：卡插在 Windows 上能正常看到分区、卷标和文件，但插回掌机黑屏 / 不进系统；通常是分区工具或克隆工具改写 GPT 后，
主 GPT 头里的「分区表项位置」指针指向了垃圾位置（例如 LBA 18733），而真正的分区表仍在 LBA 2 且 CRC 正确。

1. 打开 **修复主 GPT 头** 页签，选择目标卡，程序自动进行**只读检测**（也可点「重新检测 GPT」）。
2. 检测结果会列出：主 GPT 头签名 / 头 CRC、分区表项指针、指针处分区表 CRC 与期望值、LBA 2 分区表 CRC、备份 GPT 头与备份分区表。
3. 只有同时满足以下条件才会允许一键修复并启用按钮：
   - 主 GPT 头签名和头 CRC 正常；
   - 主 GPT 头指向的分区表 CRC 不匹配；
   - LBA 2（标准主分区表位置）的分区表 CRC 与主 GPT 头中记录的期望 CRC 一致。
4. 点击 **一键修复主 GPT 头** → 确认框显示「当前指针 → 有效位置」「仅写 LBA 1 一个扇区」→ 勾选确认执行。
5. 修复只做两件事：把主 GPT 头的 `partition_entry_lba` 改为 2、重算头 CRC，写入 LBA 1 一个扇区，然后回读校验。
   **不修改分区表内容、不格式化、不写入任何分区或数据**；备份 GPT 与所有数据保持原样。
6. 若主 GPT 头签名 / CRC 本身损坏、或 LBA 2 分区表也无效，程序只给出诊断结论、**不会写入任何数据**，请改用「修复系统卡」。

相关接口：`GET /api/gpt_check?dst=<磁盘号>`（只读诊断，返回报告）；`POST /api/start` 的 `{"kind": "gptfix", "dst": <磁盘号>}`（写入任务，任务结束后自动重新检测）。

## 使用流程

1. 双击 `BananaDoctor.exe`（已带管理员清单，UAC 确认即可），浏览器自动打开本地界面（`http://127.0.0.1:47622/`）。
2. 「原始系统镜像」选择一个原始 `.img`（DiskGenius 备份的系统区），界面立即显示：
   - 文件大小、系统区大小（MB）、镜像内分区列表（boot / banana-root-a / banana-root-b）；
   - 引导程序检查：`idbloader（RKNS）` 与 `u-boot FIT（d00dfeed）` 必须都存在，否则拒绝使用。
3. 「目标卡」只列出 USB/SD 读卡器中的可移动磁盘（系统盘、内置盘不会出现在列表里）。
4. 可选：勾选「同时格式化数据分区」，强制清空卡上已有的存档 / 游戏。
   - **不勾选**（默认）：目标卡在 `banana-data` 起始位置已有可用 exFAT 数据分区时，**保留原有数据** 并把分区扩展到占满剩余容量；没有则新建并格式化为空 exFAT（卷标 `BANANA`）。
   - **勾选**：无论原来有没有数据分区，都重新格式化为空 exFAT。
5. 点击 **开始修复** → 弹出确认框（列出镜像路径、分区、目标卡、数据清空警告）→ 勾选确认 → 点击「开始修复」。
6. 修复过程（带实时进度与日志）：
   1. 清理目标卡分区表；
   2. 写入原始镜像的系统区（idbloader + u-boot FIT + boot + banana-root-a/b）；
   3. **回读前 16MB 逐字节校验引导区**；
   4. 重建 GPT（新磁盘 GUID，主/备 GPT 与 CRC 均重新生成），补建/扩展 `banana-data` 分区占满目标卡剩余容量；
   5. 保留数据或格式化数据分区（exFAT，卷标 `BANANA`），必要时扩展分区到满容量。
7. 完成后显示「修复完成：引导区已校验，banana-data 已占满剩余容量（原数据已保留 / 空 exFAT）」，TF 卡可直接插回掌机。

## 安全设计（沿用 BananaClone 的修复实现）

| 机制 | 说明 |
| --- | --- |
| 管理员权限 | 读写物理磁盘需要管理员权限；未提权时界面显示横幅并可一键「以管理员身份重启」 |
| 可移动磁盘限制 | 目标卡必须是 USB/SD 读卡器中的外置存储卡，禁止选择系统盘 / 启动盘 |
| 容量校验 | 目标卡容量不足以容纳系统区 + 最小数据分区时直接拒绝并提示最小容量 |
| 引导检查 | 修复前检查镜像内 `RKNS`（idbloader）和 `d00dfeed`（u-boot FIT），缺失则拒绝 |
| 写入期间遮蔽主 GPT | 写入系统区时把镜像自带的旧主 GPT 清零，全部写完后统一写入适配目标卡的新 GPT，避免 Windows 中途挂载分区导致写入句柄失效（`Errno 9`） |
| 引导区回读校验 | 写入完成后回读前 16MB（排除 MBR 磁盘签名与 GPT 主表区）逐字节比对 |
| 失败重试 | 写入 / 清理遇到 `EBADF` 等错误时自动重新打开磁盘重试最多 3 次，并输出带磁盘号、偏移、已写入量的错误说明 |
| 脱机磁盘处理 | 自动将离线的磁盘联机（DiskPart online / `Set-Disk -IsOffline $false`）后再清理和写入 |

## 与 BananaClone 的关系

- 两者共用同一套修复核心代码（GPT 解析 / 修复、引导写入与校验、分区重建、exFAT 格式化）。
- BananaClone 保留完整功能（卡对卡克隆、制作镜像、镜像恢复、修复系统卡）；
- BananaDoctor 只保留「修复系统卡」，界面更简单，不包含克隆 / 镜像相关代码和接口；默认端口 `47622`（BananaClone 为 `47620`，BananaMaker 为 `47621`），可与它们同时运行。

## 目录结构

```
BananaDoctor/
├─ bananadoctor.py       主程序（后端 + 内嵌前端页面，单文件）
├─ BananaDoctor.spec     PyInstaller 配置
├─ build.bat             一键构建 exe
├─ assets/
│  ├─ icon.ico           程序图标
│  └─ icon.png
├─ tests/
│  └─ test_core.py       单元测试（44 项，不访问真实磁盘）
└─ tools/
   └─ make_icon.py       生成图标（需要 Pillow）
```

## 构建与测试

```bat
python -m unittest discover -s tests
build.bat
```

产物：`dist\BananaDoctor.exe`（单文件、无控制台窗口、`uac_admin` 清单）。

调试时可用 `python bananadoctor.py --no-browser` 只启动本地服务、不自动打开浏览器；页面固定监听 `127.0.0.1:47622`（被占用时自动换端口）。

## 版本

- v1.0.0：首个独立版本，从 BananaClone v1.2.0 拆出「修复系统卡」功能。
- v1.1.0：新增「修复主 GPT 头」页签：只读检测主 / 备 GPT 头与分区表项指针，可一键把主 GPT 头中错误的分区表项指针修正为 LBA 2 并重算头 CRC（只写 LBA 1 一个扇区，不动分区与数据），新增 `/api/gpt_check` 接口与 `gptfix` 任务类型。

## 许可证

[MIT](LICENSE) © 2026 acggxx

> 本工具直接读写物理磁盘，会清除目标卡分区表并重建。请仅在明确知道目标卡的情况下使用；因误操作导致的数据丢失由使用者自行承担。
