#!/usr/bin/env python3
"""构建手牌卡面索引。

卡面原画来自 kaa-game-data 的 skill_cards.zip（GitHub Release，每 6 小时重建一次）；
也可以用任意目录下的 256x256（其它尺寸会按比例换算）技能卡原画。

用法：
    # 从 kaa 最新 release 直接下载并构建
    python tools/build_card_art_index.py --download

    # 用本地已有的卡面目录
    python tools/build_card_art_index.py --source D:/assets/skill_cards

    # 构建后做一次离线自检（把原画当屏幕截图，看能否认回自己）
    python tools/build_card_art_index.py --source ... --verify 300

产物（默认 config/card_art/，已在 .gitignore 内）：
    index.npz   向量矩阵 + 卡面 id
    index.json  版本、别名、名称、构建信息
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import random
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]

# 直接按文件路径加载，避免 import custom 包时把 maa 拉进来（这个脚本要能在无 maa 的环境跑）
_spec = importlib.util.spec_from_file_location("card_art", ROOT / "agent" / "custom" / "vision" / "card_art.py")
assert _spec and _spec.loader
card_art = importlib.util.module_from_spec(_spec)
sys.modules["card_art"] = card_art  # dataclasses 需要能从 sys.modules 找到模块
_spec.loader.exec_module(card_art)

INDEX_META = card_art.INDEX_META
INDEX_NPZ = card_art.INDEX_NPZ
QUERY_SIZE = card_art.QUERY_SIZE
SRC_BOX = card_art.SRC_BOX
SRC_ART_SIZE = card_art.SRC_ART_SIZE
art_vector = card_art.art_vector
base_asset = card_art.base_asset
screen_like_vector = card_art.screen_like_vector

KAA_REPO = "kotonebot/kaa-game-data"
KAA_ASSET = "skill_cards.zip"
DEFAULT_OUT = ROOT / "config" / "card_art"


def _api(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "MaaGakumasu"})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - 固定 GitHub API
        return json.loads(resp.read().decode("utf-8"))


def download_skill_cards(dest: Path) -> Path | None:
    """下载 kaa 最新 release 的 skill_cards.zip 并解压到 dest；顺带取 game.db.zst 用于卡名。"""
    release = _api(f"https://api.github.com/repos/{KAA_REPO}/releases/latest")
    assets = {item["name"]: item["browser_download_url"] for item in release.get("assets", [])}
    if KAA_ASSET not in assets:
        raise SystemExit(f"release {release.get('tag_name')} 里没有 {KAA_ASSET}：{sorted(assets)}")
    dest.mkdir(parents=True, exist_ok=True)
    zip_path = dest.with_suffix(".zip")
    print(f"下载 {assets[KAA_ASSET]} → {zip_path}")
    urllib.request.urlretrieve(assets[KAA_ASSET], zip_path)  # noqa: S310 - 固定 GitHub 域名
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    zip_path.unlink()
    meta = release.get("tag_name", "") or release.get("name", "")
    (dest / "KAA_RELEASE.txt").write_text(f"{meta}\n{release.get('published_at', '')}\n", encoding="utf-8")
    print(f"release: {meta}（{release.get('published_at', '')}）")
    game_db = dest.parent / "game.db.zst"
    if "game.db.zst" in assets:
        print(f"下载 {assets['game.db.zst']} → {game_db}")
        urllib.request.urlretrieve(assets["game.db.zst"], game_db)  # noqa: S310 - 固定 GitHub 域名
        return game_db
    return None


def _load_rgb(path: Path) -> np.ndarray:
    """读 PNG 成 RGB ndarray。维护脚本允许用 Pillow；客户端运行链不依赖它。"""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 只影响构建脚本
        raise SystemExit("构建索引需要 Pillow：pip install pillow") from exc
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


def read_game_db(path: Path) -> Path:
    """game.db / game.db.zst → 本地 sqlite 文件路径。"""
    path = Path(path)
    if path.suffix != ".zst":
        return path
    target = path.with_suffix("")
    if target.exists() and target.stat().st_mtime >= path.stat().st_mtime:
        return target
    raw = path.read_bytes()
    try:
        from compression import zstd  # Python 3.14+
        data = zstd.decompress(raw)
    except ImportError:
        try:
            import zstandard
        except ImportError as exc:  # pragma: no cover - 只在缺少解压库时
            raise SystemExit("解压 game.db.zst 需要 Python 3.14+ 或 pip install zstandard；也可自行解压后传 --game-db") from exc
        data = zstandard.ZstdDecompressor().decompress(raw)
    target.write_bytes(data)
    return target


def catalog_from_game_db(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """ProduceCard 的基础版本卡名与分类。原画与强化次数无关，取 upgradeCount=0 那行。"""
    import sqlite3

    database = read_game_db(path)
    connection = sqlite3.connect(database)
    try:
        rows = connection.execute(
            "SELECT assetId, name, category FROM ProduceCard WHERE assetId IS NOT NULL AND upgradeCount = 0"
        ).fetchall()
    finally:
        connection.close()
    names = {str(asset): str(name) for asset, name, _ in rows if asset and name}
    categories = {str(asset): str(cat) for asset, _, cat in rows if asset and cat}
    return names, categories


def collect_pngs(source: Path) -> list[Path]:
    if source.is_file() and source.suffix.lower() == ".zip":
        tmp = Path(tempfile.mkdtemp(prefix="card_art_"))
        with zipfile.ZipFile(source) as zf:
            zf.extractall(tmp)
        source = tmp
    files = sorted(p for p in source.rglob("*.png") if p.is_file())
    if not files:
        raise SystemExit(f"{source} 下没有 PNG")
    return files


def build(
    source: Path,
    out: Path,
    names: dict[str, str] | None = None,
    categories: dict[str, str] | None = None,
) -> tuple[list[str], np.ndarray, dict[str, list[str]]]:
    files = collect_pngs(source)
    keys: list[str] = []
    vectors: list[np.ndarray] = []
    aliases: dict[str, list[str]] = {}
    seen: dict[str, str] = {}
    skipped = 0

    for index, path in enumerate(files, 1):
        asset_id = path.stem
        try:
            raw = path.read_bytes()
            vector = art_vector(_load_rgb(path))
        except Exception as exc:  # noqa: BLE001 - 单张坏图不该中断构建
            print(f"跳过 {path.name}：{exc}")
            skipped += 1
            continue
        digest = hashlib.md5(raw).hexdigest()
        if digest in seen:
            aliases.setdefault(seen[digest], []).append(asset_id)
            continue
        seen[digest] = asset_id
        keys.append(asset_id)
        vectors.append(vector)
        if index % 500 == 0:
            print(f"  已处理 {index}/{len(files)}")

    matrix = np.stack(vectors).astype(np.float32)
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out / INDEX_NPZ, keys=np.array(keys), matrix=matrix)

    stamp = ""
    release_note = source / "KAA_RELEASE.txt"
    if release_note.exists():
        stamp = release_note.read_text(encoding="utf-8").strip().splitlines()[0]
    meta = {
        "version": stamp or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": str(source),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(keys),
        "files": len(files),
        "skipped": skipped,
        "query_size": list(QUERY_SIZE),
        "src_box": list(SRC_BOX),
        "src_art_size": SRC_ART_SIZE,
        "aliases": aliases,
        "names": names or {},
        "categories": categories or {},
    }
    (out / INDEX_META).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {out / INDEX_NPZ}：{len(keys)} 张（去重 {len(files) - len(keys) - skipped} 张，跳过 {skipped} 张）")
    return keys, matrix, aliases


def verify(source: Path, matrix: np.ndarray, keys: list[str], sample: int) -> None:
    """离线自检：把原画裁块缩到屏幕尺寸再认，正确率应接近 100%。"""
    files = collect_pngs(source)
    by_id = {p.stem: p for p in files}
    picks = random.Random(0).sample(keys, min(sample, len(keys)))
    correct = 0
    margins: list[float] = []
    t0 = time.time()
    for asset_id in picks:
        vector = screen_like_vector(_load_rgb(by_id[asset_id]))
        scores = matrix @ vector
        order = np.argsort(-scores)[:5]
        best: dict[str, float] = {}
        for i in order:
            b = base_asset(keys[int(i)])
            best[b] = max(best.get(b, -2.0), float(scores[int(i)]))
        ranked = sorted(best.items(), key=lambda kv: -kv[1])
        if ranked[0][0] == base_asset(asset_id):
            correct += 1
        if len(ranked) > 1:
            margins.append(ranked[0][1] - ranked[1][1])
    elapsed = time.time() - t0
    total = len(picks)
    print(f"自检：{correct}/{total} 正确（{correct / total * 100:.1f}%），"
          f"平均余量 {np.mean(margins) if margins else 0:.3f}，{elapsed * 1000 / total:.2f}ms/张")


def main() -> None:
    parser = argparse.ArgumentParser(description="构建手牌卡面索引")
    parser.add_argument("--source", type=Path, help="卡面 PNG 目录或 zip")
    parser.add_argument("--download", action="store_true", help=f"下载 {KAA_REPO} 最新 release 的 {KAA_ASSET}")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="输出目录（默认 config/card_art）")
    parser.add_argument("--names", type=Path, help="可选的 JSON：卡面 id / base id → 卡名")
    parser.add_argument("--game-db", type=Path, help="可选：kaa 的 game.db 或 game.db.zst，用来取卡名")
    parser.add_argument("--verify", type=int, default=0, help="构建后抽样自检的张数")
    args = parser.parse_args()

    game_db = args.game_db
    if args.download:
        download_dir = args.out / "skill_cards"
        game_db = download_skill_cards(download_dir) or game_db
        source = download_dir
    elif args.source:
        source = args.source
    else:
        parser.error("需要 --source 或 --download")

    names: dict[str, str] = {}
    categories: dict[str, str] = {}
    if game_db:
        names, categories = catalog_from_game_db(game_db)
        print(f"卡名：从 {game_db.name} 读到 {len(names)} 条，分类 {len(categories)} 条")
    if args.names:
        names.update(json.loads(args.names.read_text(encoding="utf-8")))
    elif (source / "names.json").exists():
        names.update(json.loads((source / "names.json").read_text(encoding="utf-8")))

    keys, matrix, _ = build(source, args.out, names, categories)
    if args.verify:
        verify(source, matrix, keys, args.verify)


if __name__ == "__main__":
    main()
