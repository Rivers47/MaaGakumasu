"""卡牌优先表读取与查表（HIF 三选一取卡用）。

表在 assets/data/card_priority.json：键 = plan/recommendedEffect，tiers 从高到低。
"""

from __future__ import annotations

import json
from pathlib import Path

from utils import logger

from .catalog import normalize_name

FILENAME = "card_priority.json"

# 任务选项「卡牌流派」的 style ↔ 上游 produce_reward_rules.json 的 profiles 键。
# 上游 SelectionPolicy 用 effect 选梯队（饮料保留、奖励评级都靠它），HIF 没有偶像卡片选项，
# 所以由这里把 style 翻成 effect。
EFFECT_BY_STYLE = {
    "sense/goodConditionTurns": "感性·好调",
    "sense/concentration": "感性·集中",
    "logic/goodImpressionTurns": "理性·好印象",
    "logic/motivation": "理性·干劲",
    "anomaly/strength": "非凡·强气",
    "anomaly/fullPower": "非凡·全力",
}
STYLE_BY_EFFECT = {effect: style for style, effect in EFFECT_BY_STYLE.items()}


def effect_for_style(style: str | None) -> str:
    """style → 上游 effect；不认识的键返回空串。"""
    return EFFECT_BY_STYLE.get(style or "", "")
_CACHE: dict | None = None
_ROOT = Path(__file__).resolve().parents[2]


def _candidates() -> list[Path]:
    """安装包里数据在 data/，仓库里在 assets/data/；不依赖进程的工作目录。"""
    return [_ROOT / "data" / FILENAME, _ROOT / "assets" / "data" / FILENAME,
            Path("data") / FILENAME, Path("assets/data") / FILENAME]


def _load() -> dict:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    for path in _candidates():
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.exception(f"[HIF] 卡牌优先表解析失败：{path}")
            continue
        logger.debug(f"[HIF] 卡牌优先表：{path}")
        _CACHE = data
        return data
    logger.warning(f"[HIF] 找不到 {FILENAME}（找过 {[str(p) for p in _candidates()]}），取卡按默认顺序")
    _CACHE = {}
    return _CACHE


def resolve_style(style: str | None) -> tuple[str | None, str]:
    """把传进来的流派键落到表里真实存在的键上。

    返回 (实际使用的键, 来源)：来源 "param"=任务选项传的，"default"=_default 兜底，
    "unknown"=表里没这个键也没兜底（此时调用方应只记录不点选）。
    """
    data = _load()
    if style and isinstance(data.get(style), dict):
        return style, "param"
    fallback = data.get("_default")
    if fallback and isinstance(data.get(fallback), dict):
        return fallback, "default" if style else "default"
    return None, "unknown"


def styles() -> list[str]:
    """所有可用的流派键（不是以 _ 开头的顶层键）。"""
    return [key for key in _load() if not key.startswith("_")]


def tier_of(name: str | None, style: str | None) -> int | None:
    """卡名在某流派里属于第几梯队（0 起，越小越优先）；不在表里返回 None。"""
    if not name or not style:
        return None
    entry = _load().get(style) or {}
    if not isinstance(entry, dict):
        return None
    wanted = normalize_name(name)
    for index, tier in enumerate(entry.get("tiers") or []):
        if any(normalize_name(item) == wanted for item in tier):
            return index
    return None


def tiers_filled(style: str | None) -> bool:
    """该流派是否真的填了梯队（空表时取卡只会退化成"点第一张"）。"""
    entry = _load().get(style) if style else None
    return bool(isinstance(entry, dict) and any(entry.get("tiers") or []))


def best(cards, style: str | None) -> tuple[int | None, int | None]:
    """在一组候选卡里挑最优：返回 (卡下标, 梯队)。都没命中时返回 (None, None)。"""
    ranked = [(tier_of(name, style), index) for index, name in enumerate(cards)]
    ranked = [(tier, index) for tier, index in ranked if tier is not None]
    if not ranked:
        return None, None
    tier, index = min(ranked)
    return index, tier
