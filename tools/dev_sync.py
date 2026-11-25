#!/usr/bin/env python3
"""把当前工作区的改动同步到一个可运行的 MFA 安装目录，方便在实机上验证。

MaaFramework 本身只是库：必须由客户端（MFAAvalonia / MaaPiCli）加载 interface.json 跑流水线，
再由客户端拉起 `agent/main.py`（通过 socket 回连 AgentServer）。所以"直接跑 agent"没有意义。

用法：
    # 第一次：把发行包复制成开发目录（约 300MB，只在 dest 不存在时做）
    python tools/dev_sync.py --app "C:/Users/Rivers/Downloads/MaaGakumasu-win-x86_64-v1.5.4" --dest "C:/Users/Rivers/Documents/gakumas/MaaGakumasuDev"

    # 之后每次改完代码：只同步，不复制
    python tools/dev_sync.py --dest "C:/Users/Rivers/Documents/gakumas/MaaGakumasuDev"

然后运行 <dest>/MaaGakumasu.exe。首次启动会 pip 安装依赖（需要网络）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]

# (仓库里的源目录, 安装目录里的目标目录)
TREES = (
    ("agent", "agent"),
    ("assets/resource", "resource"),
    ("assets/tasks", "tasks"),
    ("assets/lang", "lang"),
)
SKIP_DIRS = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIX = {".pyc"}
# 客户端运行时自己生成、仓库里没有的文件，镜像时不要删
KEEP_NAMES = {"Release.md"}


def mirror(src: Path, dst: Path) -> tuple[int, int]:
    """把 src 镜像到 dst：复制新文件，删除 dst 里 src 没有的文件。返回 (复制数, 删除数)。"""
    copied = removed = 0
    for root, dirs, files in src.walk():
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        relative = root.relative_to(src)
        target = dst / relative
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            if Path(name).suffix in SKIP_SUFFIX:
                continue
            shutil.copy2(root / name, target / name)
            copied += 1
    for root, dirs, files in dst.walk():
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        relative = root.relative_to(dst)
        for name in files:
            if name in KEEP_NAMES:
                continue
            if not (src / relative / name).exists():
                (root / name).unlink()
                removed += 1
    return copied, removed


def write_interface(dest: Path) -> None:
    """仓库的 interface.json 用 `./../agent/main.py` 指向 agent；安装目录是扁平结构，要改写。"""
    interface = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8"))
    agent = interface.setdefault("agent", {})
    bundled = dest / "python" / ("python.exe" if sys.platform == "win32" else "bin/python3")
    agent["child_exec"] = "./python/python.exe" if bundled.exists() else "python"
    agent["child_args"] = ["-u", "./agent/main.py"]
    text = json.dumps(interface, ensure_ascii=False, indent=2) + "\n"
    (dest / "interface.json").write_text(text, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="同步工作区到 MFA 安装目录")
    parser.add_argument("--app", type=Path, help="发行包目录；dest 不存在时用它初始化")
    parser.add_argument("--dest", type=Path, required=True, help="开发用安装目录")
    args = parser.parse_args()

    dest = args.dest.resolve()
    if not dest.exists():
        if not args.app:
            parser.error(f"{dest} 不存在，需要用 --app 指定发行包目录来初始化")
        print(f"复制发行包 {args.app} → {dest}")
        shutil.copytree(args.app, dest)

    total_copied = total_removed = 0
    for source, target in TREES:
        src = ROOT / source
        if not src.is_dir():
            print(f"跳过缺失的目录：{src}")
            continue
        copied, removed = mirror(src, dest / target)
        total_copied += copied
        total_removed += removed
        print(f"{target}: 复制 {copied}，删除 {removed}")

    write_interface(dest)
    print("interface.json: 已写入并改写 agent 启动路径")

    data_src = ROOT / "assets" / "data"
    if data_src.is_dir():
        copied = 0
        for item in data_src.glob("*.json"):
            shutil.copy2(item, dest / "data" / item.name)
            copied += 1
        print(f"data: 复制 {copied} 个 JSON")

    index = ROOT / "config" / "card_art"
    if index.is_dir():
        shutil.copytree(index, dest / "config" / "card_art", dirs_exist_ok=True)
        print(f"卡面索引: 已同步到 {dest / 'config' / 'card_art'}")
    else:
        print("卡面索引: 未找到 config/card_art（卡牌识别测试会提示缺少索引）")

    print(f"完成：复制 {total_copied}，删除 {total_removed}。运行 {dest / 'MaaGakumasu.exe'}")


if __name__ == "__main__":
    main()
