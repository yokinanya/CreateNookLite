#!/usr/bin/env python3
"""为 player_ip_logger.mcdr 重新应用 IPv6 修复补丁。

背景
----
上游插件存在两个问题，都会导致 IPv6 地址记录失败：

1. `extract_player_info` 里用 `player_ip.split(":")[0]` 剥离端口，
   IPv6 地址按冒号切分必然只留第一段，`[2001:db8::1]:54613` 变成 `[2001`。

2. 该函数的正则写成了 `rf'...\\[/(.*?)\\]...'`，在 raw string 里 `\\[`
   表示「字面反斜杠 + 字符类开头」，匹配不到正常日志格式，
   这条解析路径实际是死代码。

插件每次更新都会覆盖补丁，所以用这个脚本快速重打。

用法
----
    python3 scripts/patch-player-ip-logger.py [--check] [--quiet]

    --check   只检查状态，不修改
    --quiet   精简输出

打完补丁后需要重载插件：

    !!MCDR plugin reload player_ip_logger
"""

from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- 路径配置

# 支持从项目根或 scripts/ 目录下运行
_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent if _HERE.name == "scripts" else _HERE

PLUGIN = _ROOT / "plugins" / "player_ip_logger.mcdr"
BACKUP_DIR = _ROOT / "plugin-backups"
PATCH_SRC = _ROOT / "plugin-patches" / "player_ip_logger.py"
TARGET_IN_ZIP = "player_ip_logger/player_ip_logger.py"

# 判断补丁是否已应用的标记
MARKER = "def strip_port("
# 上游的坏代码特征
BAD_MARKERS = ('split(":")[0]',)


# ---------------------------------------------------------------- 工具函数

def read_member(zip_path: Path, member: str) -> str:
    with zipfile.ZipFile(zip_path) as z:
        return z.read(member).decode("utf-8")


def plugin_version(zip_path: Path) -> str:
    try:
        import json
        with zipfile.ZipFile(zip_path) as z:
            meta = json.loads(z.read("mcdreforged.plugin.json"))
        return str(meta.get("version", "?"))
    except Exception:
        return "?"


def status() -> tuple[bool, list[str]]:
    """返回 (是否已打补丁, 问题列表)。"""
    if not PLUGIN.exists():
        return False, [f"插件不存在: {PLUGIN}"]

    try:
        src = read_member(PLUGIN, TARGET_IN_ZIP)
    except KeyError:
        return False, [f"插件内找不到 {TARGET_IN_ZIP}"]

    issues: list[str] = []
    if MARKER not in src:
        issues.append("缺少 strip_port()，IPv6 地址会被截断")
    for bad in BAD_MARKERS:
        if bad in src:
            issues.append(f"仍存在上游写法 {bad}")

    # 正则双反斜杠检测
    for line in src.split("\n"):
        if line.strip().startswith("pattern = rf"):
            if '\\\\[' in line:
                issues.append("正则仍使用双反斜杠转义，解析路径无效")
            break

    return (not issues), issues


def apply_patch() -> int:
    """应用补丁，返回退出码。"""
    if not PLUGIN.exists():
        print(f"错误: 找不到插件 {PLUGIN}", file=sys.stderr)
        return 1
    if not PATCH_SRC.exists():
        print(f"错误: 找不到补丁源文件 {PATCH_SRC}", file=sys.stderr)
        return 1

    patched = PATCH_SRC.read_bytes()
    if MARKER.encode() not in patched:
        print(f"错误: 补丁源文件本身不含 {MARKER}", file=sys.stderr)
        return 1

    # 备份当前版本
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ver = plugin_version(PLUGIN)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / f"player_ip_logger.mcdr.upstream{ver}.{stamp}"
    shutil.copy2(PLUGIN, backup)

    # 复制原包、只替换目标文件（不能 zip -r 压目录，会丢根元数据）
    tmp = PLUGIN.with_suffix(".mcdr.patching")
    try:
        with zipfile.ZipFile(PLUGIN) as zin, \
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = patched if item.filename == TARGET_IN_ZIP else zin.read(item.filename)
                zout.writestr(item, data)

        # 写入前校验
        with zipfile.ZipFile(tmp) as z:
            names = z.namelist()
            if "mcdreforged.plugin.json" not in names:
                raise RuntimeError("打包后缺少 mcdreforged.plugin.json")
            check = z.read(TARGET_IN_ZIP).decode("utf-8")
            if MARKER not in check:
                raise RuntimeError("打包后补丁未生效")

        tmp.replace(PLUGIN)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        print(f"错误: 打包失败 - {exc}", file=sys.stderr)
        print(f"原插件未改动，备份在 {backup}", file=sys.stderr)
        return 1

    print(f"已打补丁  (上游版本 {ver})")
    print(f"备份原版  {backup.relative_to(_ROOT)}")
    print()
    print("重载插件使其生效:")
    print("    !!MCDR plugin reload player_ip_logger")
    return 0


# ---------------------------------------------------------------- 入口

def main() -> int:
    ap = argparse.ArgumentParser(description="为 player_ip_logger 应用 IPv6 修复补丁")
    ap.add_argument("--check", action="store_true", help="只检查状态，不修改")
    ap.add_argument("--quiet", action="store_true", help="精简输出")
    args = ap.parse_args()

    ok, issues = status()

    if args.check:
        if ok:
            if not args.quiet:
                print(f"已打补丁  (版本 {plugin_version(PLUGIN) if PLUGIN.exists() else '?'})")
            return 0
        if not args.quiet:
            print("未打补丁:")
            for i in issues:
                print(f"  - {i}")
        return 1

    if ok:
        if not args.quiet:
            print(f"已是最新补丁，无需操作  (版本 {plugin_version(PLUGIN)})")
        return 0

    if not args.quiet:
        print("检测到以下问题:")
        for i in issues:
            print(f"  - {i}")
        print()

    return apply_patch()


if __name__ == "__main__":
    sys.exit(main())
