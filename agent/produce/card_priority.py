"""卡牌优先表读取与查表（HIF 三选一取卡用）。

表在 assets/data/card_priority.json：键 = plan/recommendedEffect，tiers 从高到低。
"""

from __future__ import annotations

import json
from pathlib import Path

from utils import logger

from .catalog import normalize_name

FILENAME = "card_priority.json"
_CACHE: dict | None = None


def _load() -> dict:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    for base in (Path("data"), Path("assets/data")):
        path = base / FILENAME
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.exception(f"[HIF] 卡牌优先表解析失败：{path}")
            continue
        _CACHE = data
        return data
    logger.warning("[HIF] 找不到 assets/data/card_priority.json，取卡按默认顺序")
    _CACHE = {}
    return _CACHE


def styles() -> list[str]:
    """所有可用的流派键（不是以 _ 开头的顶层键）。"""
    return [key for key in _load() if not key.startswith("_")]


def tier_of(name: str | None, style: str | None) -> int | None:
    """卡名在某流派里属于第几梯队（0 起，越小越优先）；不在表里返回 None。"""
    if not name or not style:
        return None
    entry = _load().get(style) or {}
    wanted = normalize_name(name)
    for index, tier in enumerate(entry.get("tiers") or []):
        if any(normalize_name(item) == wanted for item in tier):
            return index
    return None


def best(cards, style: str | None) -> tuple[int | None, int | None]:
    """在一组候选卡里挑最优：返回 (卡下标, 梯队)。都没命中时返回 (None, None)。"""
    ranked = [(tier_of(name, style), index) for index, name in enumerate(cards)]
    ranked = [(tier, index) for tier, index in ranked if tier is not None]
    if not ranked:
        return None, None
    tier, index = min(ranked)
    return index, tier
