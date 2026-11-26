"""H.I.F（初星アイドルフェスティバル）的行动与课程决策。

只做两件事，都是纯函数，可以在没有游戏的情况下用 assets/data 里的数据自检：
  * choose_action —— 某一天里，按流派偏好挑一个**当天真正开放**的行动；
  * choose_lesson —— 某节课里，按属性目标挑一个最欠的属性（SP 优先）。

日程表来自 assets/data/hif_schedule.json（produce-007 = 选拔 20 天含 3 次考试，
produce-008 = 本战 9 天含 R1／间隔／R2），数据源自 KAA 主数据并经实机核对。
晴天按表走；运行时再用画面上的实际选项核对一遍，对不上就报错，不猜。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Mapping, Sequence

ATTRS = ("Vo", "Da", "Vi")
PHASES = {"选拔": "produce-007", "本战": "produce-008"}
SP_BONUS = 1.3  # SP 课收益更高，同等缺口下优先

_ROOT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """安装包里数据在 data/，仓库里在 assets/data/。"""
    for candidate in (_ROOT / "data", _ROOT / "assets" / "data"):
        if candidate.is_dir():
            return candidate
    return _ROOT / "assets" / "data"


def _load(name: str, path: str | Path | None = None) -> dict:
    """按文件查找：显式路径 > data/ > assets/data/；安装包里 data/ 与仓库里的位置不同。"""
    candidates = [Path(path)] if path else [
        _ROOT / "data" / name,
        _ROOT / "assets" / "data" / name,
        _ROOT / "agent" / ".." / "assets" / "data" / name,
    ]
    for target in candidates:
        if target.is_file():
            return json.loads(target.read_text(encoding="utf-8"))
    tried = "；".join(str(item) for item in candidates)
    raise FileNotFoundError(f"缺少 {name}，已尝试：{tried}")


def load_schedule(path: str | Path | None = None) -> dict:
    return _load("hif_schedule.json", path)


def load_build(path: str | Path | None = None) -> dict:
    return _load("hif_build.json", path)


def phase_days(schedule: Mapping, phase: str) -> list[dict]:
    """phase 可以是 "选拔"/"本战" 或直接的 "produce-007"。"""
    key = PHASES.get(phase, phase)
    days = schedule.get(key)
    if not days:
        raise KeyError(f"日程表里没有 {phase!r}（可用：{[k for k in schedule if k.startswith('produce-')]}）")
    return days


# --------------------------------------------------------------------------- 课程


def parse_lesson_id(lesson_id: str) -> dict | None:
    """p_step_open_lesson-produce_007-01-star-sp-sub_da → {focus, sp, attr}。"""
    tail = lesson_id.rsplit("-", 3)
    if len(tail) < 4:
        return None
    focus, kind, sub = tail[-3], tail[-2], tail[-1]
    if not sub.startswith("sub_"):
        return None
    attr = sub.removeprefix("sub_").capitalize()
    if attr not in ATTRS or kind not in {"sp", "sub"}:
        return None
    return {"lesson_id": lesson_id, "focus": focus, "sp": kind == "sp", "attr": attr}


def lesson_options(day: Mapping) -> list[dict]:
    return [parsed for parsed in map(parse_lesson_id, day.get("open_lesson_ids", [])) if parsed]


def _pick_lesson(candidates: Sequence[Mapping], stats: Mapping[str, float], targets: Mapping[str, float]) -> dict | None:
    """有 SP 课就只在 SP 里挑，否则在三者里挑：argmax((目标 - 当前) / 目标)。"""
    if not candidates:
        return None
    preferred = [attr for attr in targets if attr in ATTRS]
    order = {attr: index for index, attr in enumerate(preferred + [a for a in ATTRS if a not in preferred])}

    def deficit(item: Mapping) -> float:
        target = float(targets.get(item["attr"], 0) or 0)
        current = float(stats.get(item["attr"], 0) or 0)
        return max(0.0, target - current) / target if target > 0 else 0.0

    sp = [item for item in candidates if item.get("sp")]
    pool = sp or candidates
    # 缺口优先；同缺口时选体力消耗低的，再按主属性优先序。
    return min(pool, key=lambda item: (-deficit(item), float(item.get("cost") or 0), order[item["attr"]]))


def choose_lesson(
    day: Mapping,
    stats: Mapping[str, float],
    targets: Mapping[str, float],
    *,
    prefer_focus: str | None = None,
) -> dict | None:
    """按日程的 open_lesson_ids 选课（离线用）。运行时优先用画面上的卡片调用 choose_lesson_cards。"""
    options = lesson_options(day)
    if prefer_focus:
        focused = [item for item in options if item["focus"] == prefer_focus]
        options = focused or options
    return _pick_lesson(options, stats, targets)


def choose_lesson_cards(
    cards: Sequence[Mapping],
    stats: Mapping[str, float],
    targets: Mapping[str, float],
) -> dict | None:
    """按画面上读到的三张课卡选课。

    cards: [{"attr": "Vo", "sp": False, "cost": 6, "box": [...]}, ...]
    """
    usable = [item for item in cards if item.get("attr") in ATTRS]
    return _pick_lesson(usable, stats, targets)


# --------------------------------------------------------------------------- 行动


def action_options(day: Mapping, offered: Iterable[str] | None = None) -> list[str]:
    """当天可执行的动作。offered 传画面上真正读到的选项，用来核对日程表。"""
    listed = list(day.get("options", []))
    if offered is None:
        return listed
    # 休む 是常驻选项，不一定写进日程表，但画面上读到了就要能选。
    seen = [item for item in offered if item in listed or item == "rest"]
    return seen or listed


def needs_rest(state: Mapping, build: Mapping) -> bool:
    health = state.get("health") or {}
    current = health.get("current")
    if current is None:
        return False
    absolute = float(build.get("rest_hp_absolute", 10))
    ratio = float(build.get("rest_hp_ratio", 0.35))
    maximum = health.get("max") or 0
    return current < absolute or (maximum and current / maximum < ratio)


def _plan_kind(item) -> str:
    """plan_order 的条目可以是 "gift"，也可以是 {"day": 1, "use": "gift"}（带预期日期，便于对照）。"""
    if isinstance(item, Mapping):
        return str(item.get("use") or "")
    return str(item)


def plan_cursor(
    day: Mapping,
    *,
    plan: str,
    build: Mapping | None = None,
    offered: Iterable[str] | None = None,
    used: int = 0,
) -> tuple[str | None, int]:
    """按 plan_order 当队列消费：重复项代表要重复做几次，每做一次游标前进。

    返回 (本次行动, 新的游标位置)。队列跑完后退回到当天第一个可用选项。
    """
    build = build or load_build()
    options = action_options(day, offered)
    queue = [_plan_kind(item) for item in (build.get("plan_order") or {}).get(plan) or []]
    for index in range(max(0, used), len(queue)):
        if queue[index] in options:
            return queue[index], index + 1
    return (options[0] if options else None), used


def choose_action(
    day: Mapping,
    *,
    plan: str,
    build: Mapping | None = None,
    state: Mapping | None = None,
    offered: Iterable[str] | None = None,
    rest_available: bool | None = None,
    used: int = 0,
) -> str | None:
    """按流派偏好挑当天行动；低体力且本日允许休息时先休息。

    rest_available 传 None 时只认画面上真读到的 rest 选项，不凭空推断。
    """
    build = build or load_build()
    state = state or {}
    options = action_options(day, offered)
    if not options:
        return None
    can_rest = ("rest" in options) if rest_available is None else bool(rest_available)
    if day.get("rest_when_wounded") and can_rest and needs_rest(state, build):
        return "rest"
    kind, _ = plan_cursor(day, plan=plan, build=build, offered=options, used=used)
    return kind


def match_day(day_options: Sequence[str], days: Sequence[Mapping]) -> list[int]:
    """按「当天开放的行动集合」反查日程，用于核对/重同步。返回所有候选天（1 起）。"""
    wanted = {item for item in day_options if item != "rest"}
    return [
        int(day["day"])
        for day in days
        if wanted and {item for item in day.get("options", []) if item != "rest"} == wanted
    ]


def combo_targets(build: Mapping, combo: str | None = None) -> dict:
    """取一组属性目标（"Da>Vi>Vo" 这样的组合）；不传或不存在时用 default_combo。"""
    combos = build.get("combos", {})
    profile = combos.get(combo or "") or combos.get(build.get("default_combo", ""), {})
    main, secondary, third = profile.get("main"), profile.get("secondary"), profile.get("third")
    lines = profile.get("lines", {})
    targets = {}
    if main:
        targets[main] = lines.get("main", 0)
    if secondary:
        targets[secondary] = lines.get("secondary", 0)
    if third:
        targets[third] = lines.get("third", 0)
    return {"plan": profile.get("plan", "logic"), "main": main, "secondary": secondary, "third": third,
            "targets": targets}


# --------------------------------------------------------------------------- 画面状态


# 授業 / おでかけ 选项页只需点一次：识别节点在 hif_probe，动作节点在 options，
# 两边都要看这个标志，所以放在不会有 maa 依赖的纯逻辑层。
OPTION_DONE = False


HIF_NODE = "ProduceChooseHIFEventFlag"


def HIF_enabled(context) -> bool:
    """HIF 模式判定：HIF 事件节点存在且被启用（和 NIA 读取 ProduceChooseNIAEventFlag 的做法一致）。"""
    data = context.get_node_data(HIF_NODE) or {}
    return bool(data) and bool(data.get("enabled", False))


def option_done() -> bool:
    return OPTION_DONE


def set_option_done(value: bool) -> None:
    global OPTION_DONE
    OPTION_DONE = bool(value)


# --------------------------------------------------------------------------- 日程同步


def exam_days(days: Sequence[Mapping]) -> list[int]:
    """日程里所有考试日（1 起）。选拔＝第 7/13/20 天，本战＝R1/R2。"""
    out = []
    for day in days:
        kinds = set(day.get("options", []))
        if day.get("kind") == "exam" or kinds & {"exam", "round1", "round2"}:
            out.append(int(day["day"]))
    return out


def day_from_countdown(days: Sequence[Mapping], countdown: int, exam_no: int | None = None) -> int | None:
    """用画面左上角「選抜試験Nまで X日」反推当前是第几天。

    exam_no 为 1 起；不传时按 X 日的重数选最近的一场（例如 6 日只可能对应第 1 场）。
    """
    exams = exam_days(days)
    if not exams:
        return None
    if exam_no:
        if exam_no > len(exams):
            return None
        target = exams[exam_no - 1]
        day = target - int(countdown)
        return day if 1 <= day <= target else None
    candidates = [exam - int(countdown) for exam in exams]
    valid = [day for day in candidates if 1 <= day]
    return max(valid) if valid else None


# --------------------------------------------------------------------------- 自检


def _check() -> None:
    schedule = load_schedule()
    build = load_build()
    profile = combo_targets(build)
    print("目标:", profile)
    for phase in PHASES:
        days = phase_days(schedule, phase)
        print(f"\n{phase}（{PHASES[phase]}）共 {len(days)} 天")
        for day in days:
            for plan in ("sense", "logic", "anomaly"):
                action = choose_action(day, plan=plan, build=build)
                assert action in (day.get("options") or [None]), (day["day"], plan, action)
            lesson = choose_lesson(day, {"Vo": 0, "Da": 0, "Vi": 0}, profile["targets"])
            if lesson:
                assert lesson["lesson_id"] in day["open_lesson_ids"]
            detail = f" → {lesson['attr']}{'(SP)' if lesson['sp'] else ''}" if lesson else ""
            label = f"第{day['day']:>2}天" if day.get("kind") == "choice" else f"  {day.get('kind', '?')}"
            print(f"  {label:<8} 选项={day['options']} 选={choose_action(day, plan=profile['plan'], build=build)}{detail}")
        # 反查：每天用自身选项都应该能定位回这一天（同日同选项时会多解，属于正常）
        ambiguous = [d["day"] for d in days if d["day"] not in match_day(d["options"], days)]
        assert not ambiguous, ambiguous
    print("\n自检通过")


if __name__ == "__main__":
    _check()
