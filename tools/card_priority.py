"""卡牌优先表工具：列出某流派的候选卡、校验优先表里的卡名。

数据源：gakumas-tools 的 skill_cards.csv（含 plan / actions / rarity / contestPower 需要的原始字段），
卡名校验用本项目 config/card_art/index.json（= 我们能靠卡面认出来的 479 个名字）。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from produce.catalog import normalize_name  # noqa: E402  卡名归一化（全半角/标点差异）
PRIORITY = ROOT / "assets" / "data" / "card_priority.json"
ART_INDEX = ROOT / "config" / "card_art" / "index.json"
TOOLS_DATA = Path(r"C:/Users/Rivers/Documents/gakumas/gakumas-tools/packages/gakumas-data/csv")

# 流派键 = plan + 推荐效果（与 game 数据的 p_idols.plan / recommendedEffect 一致）
PLANS = {
    "sense/goodConditionTurns": "センス·好調",
    "sense/concentration": "センス·集中",
    "logic/goodImpressionTurns": "ロジック·好印象",
    "logic/motivation": "ロジック·やる気",
    "anomaly/strength": "アノマリー·強気",
    "anomaly/fullPower": "アノマリー·全力",
}


def load_cards(path: Path = TOOLS_DATA / "skill_cards.csv") -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_descriptions(path: Path = TOOLS_DATA / "descriptions.csv") -> dict[str, str]:
    """游戏内的卡面文本（每条效果一行），来自 gakumas-tools 的 descriptions.csv。"""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        return {row["id"]: row["description"] for row in csv.DictReader(handle) if row["type"] == "skillCard"}


def support_names() -> set[str]:
    """support 给的卡：素材名里带 `_sup-`（本项目卡面索引自己就能判断，不依赖 CSV 的 sourceType）。"""
    data = json.loads(ART_INDEX.read_text(encoding="utf-8"))
    assets: dict[str, set[str]] = {}
    for asset, name in data["names"].items():
        assets.setdefault(normalize_name(name), set()).add("sup" if "_sup-" in asset else "normal")
    return {name for name, kinds in assets.items() if kinds == {"sup"}}


def excluded_names() -> dict[str, str]:
    """不该出现在优先表里的卡：稀有度 L（传说模式专用 / 随偶像自带）、T（トラブル）。

    实测 gakumas-tools 里 L 只有 27 行且全部是 produce，其中 12 行还带 pIdolId（偶像自带），
    两者在 HIF 都拿不到，所以一条规则就够。
    """
    reasons: dict[str, str] = {}
    for card in load_cards():
        name = normalize_name(card["name"])
        if card["rarity"] == "L":
            reasons[name] = "传说模式专用/偶像自带的卡" + ("（pIdolId=%s）" % card["pIdolId"] if card["pIdolId"] else "")
        elif card["rarity"] == "T":
            reasons[name] = "トラブル卡"
    return reasons


def art_names() -> dict[str, str]:
    """归一化卡名 → 索引里的原始写法。两个数据源的卡名有全半角/标点差异，必须归一化后比。"""
    data = json.loads(ART_INDEX.read_text(encoding="utf-8"))
    return {normalize_name(name): name for name in data["names"].values()}


def candidates(
    plan: str,
    effect: str,
    *,
    rarity: set[str] | None = None,
    source: set[str] | None = None,
    include_unknown: bool = False,
    include_upgraded: bool = False,
) -> list[dict]:
    """列出某流派的卡。默认只给「能靠卡面认出来」的基础卡，因为优先表只能用这些名字。"""
    names = art_names()
    support = support_names()
    excluded = excluded_names()
    descriptions = load_descriptions()
    rows = []
    for card in load_cards():
        if card["plan"] != plan:
            continue
        if effect not in card["actions"] and effect not in card["effects"]:
            continue
        if rarity and card["rarity"] not in rarity:
            continue
        if source and card["sourceType"] not in source:
            continue
        if source and "support" not in source and normalize_name(card["name"]) in support:
            continue
        if not include_unknown and normalize_name(card["name"]) in excluded:
            continue
        if not include_upgraded and card["name"].endswith("+"):
            continue
        if not include_unknown and normalize_name(card["name"]) not in names:
            continue
        rows.append(
            {
                "name": card["name"],
                "rarity": card["rarity"],
                "cost": (card["cost"] or "").replace("cost-=", "-"),
                "identifiable": normalize_name(card["name"]) in names,
                "source": card["sourceType"],
                "description": descriptions.get(card["id"], ""),
                "actions": card["actions"][:70],
            }
        )
    rank = {"SSR": 0, "SR": 1, "R": 2, "N": 3, "L": 4}
    rows.sort(key=lambda row: (rank.get(row["rarity"], 9), row["name"]))
    return rows


def check(path: Path = PRIORITY) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    names = art_names()
    problems = 0
    for key, label in PLANS.items():
        entry = data.get(key)
        if entry is None:
            print(f"缺少流派键 {key}（{label}）")
            problems += 1
            continue
        seen: dict[str, int] = {}
        for tier_index, tier in enumerate(entry.get("tiers") or []):
            for name in tier:
                if normalize_name(name) in excluded_names():
                    print(f"[{key}] 第{tier_index + 1}梯队 不该列入（{excluded_names()[normalize_name(name)]}）：{name!r}")
                    problems += 1
                if normalize_name(name) in support_names():
                    print(f"[{key}] 第{tier_index + 1}梯队 这是 support 给的卡（素材 _sup-），不该进优先表：{name!r}")
                    problems += 1
                if normalize_name(name) not in names:
                    print(f"[{key}] 第{tier_index + 1}梯队 卡名不在卡面索引里：{name!r}")
                    problems += 1
                if normalize_name(name) in seen:
                    print(f"[{key}] 卡名重复：{name!r}（第{seen[normalize_name(name)] + 1}与第{tier_index + 1}梯队）")
                    problems += 1
                seen[normalize_name(name)] = tier_index
    extra = [key for key in data if not key.startswith("_") and key not in PLANS]
    for key in extra:
        print(f"未知流派键：{key!r}")
        problems += 1
    print("校验通过" if not problems else f"发现 {problems} 个问题")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", metavar="KEY", help="列出该流派的候选卡，例：logic/goodImpressionTurns")
    parser.add_argument("--check", action="store_true", help="校验 assets/data/card_priority.json")
    parser.add_argument("--rarity", help="只看某稀有度，逗号分隔，例：SSR,SR")
    parser.add_argument(
        "--source",
        default="produce",
        help="只看出处。默认只留 produce：pIdol 卡随偶像自带、default 是初始牌组、support 是事件白送，都不进「三选一」优先表。用 all 看全部",
    )
    parser.add_argument("--all", action="store_true", help="连认不出来的卡和 + 强化版一起列出")
    parser.add_argument("--limit", type=int, default=0, help="只显示前 N 张，0=全部")
    args = parser.parse_args(argv)

    if args.check:
        return check()
    if args.list:
        key = args.list
        if key not in PLANS:
            print("可用流派：" + ", ".join(PLANS))
            return 2
        plan, effect = key.split("/")
        rarity = {item.strip() for item in args.rarity.split(",")} if args.rarity else None
        source = None if args.source.strip().lower() == "all" else {item.strip() for item in args.source.split(",")}
        rows = candidates(
            plan, effect, rarity=rarity, source=source, include_unknown=args.all, include_upgraded=args.all
        )
        counts = {}
        for row in rows:
            counts[row["rarity"]] = counts.get(row["rarity"], 0) + 1
        summary = " ".join(f"{name}={counts[name]}" for name in ("SSR", "SR", "R", "N", "L") if name in counts)
        print(f"# {PLANS[key]}（{key}）候选卡 {len(rows)} 张（{summary or '无'}）")
        if not args.all:
            print("# 只列能识别的卡（基础卡）；加 --all 看全部（含无法识别 / + 强化版）")
        print(f"# 出处过滤：{args.source}（produce = 课程/事件三选一给的卡；pIdol 随偶像自带、default 初始牌组、support 事件白送）")
        for row in rows[: args.limit or None]:
            mark = "○" if row["identifiable"] else "×"
            text = row["description"].replace(chr(10), " / ") or row["actions"][:70]
            print(f"{mark} {row['rarity']:3} {row['source']:8} {row['name']:22} {row['cost']:>4}  {text}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
