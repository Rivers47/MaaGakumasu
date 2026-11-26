"""HIF 日行动画面的读取与决策（只读优先）。

画面元素（720x1280 基准，实机 1081x1921 截图换算）：
  * 左上角「選抜試験Nまで」+「X日」——考试编号与倒计时，用来反推第几天；
  * 中间三个属性数值（当前 /3000）；
  * 底部若干张行动卡，标签在卡内下方（相談／差し入れ／特別指導／おでかけ／レッスン）；
  * 右侧「休む」按钮，体力满时不出现。

只读模式下只打印将要选什么，不点击；act=True 时才点。
"""

from __future__ import annotations

import json

from utils import logger

from produce import hif

# OCR 用的 ROI（720x1280），按实机截图量出来
ROI_COUNTDOWN = [60, 85, 100, 75]  # 大数字 X日
ROI_EXAM = [40, 30, 160, 50]  # 選抜試験Nまで
ROI_STATS = [[198, 668, 96, 48], [338, 668, 94, 48], [480, 668, 96, 48]]  # 实测：数字在 197~287 / 340~430 / 482~572
ROI_LABELS = [40, 1030, 640, 150]  # 卡片标签带：动作卡与课卡的标签高度不同，取整条
ROI_REST = [575, 780, 130, 110]  # 休む 按钮
ROI_HEALTH = [320, 55, 150, 32]  # 45/45（下面 78 起是 P 点，别取错）
ROI_CLASS_HEADER = [40, 30, 160, 70]  # 授業 画面左上角
CLASS_BAND = [40, 600, 640, 420]  # 授業 三个选项行的搜索范围
CLASS_TEXT_X = 100  # 行内文字起点（跳过左侧图标）
# 授業 三个选项行是固定位置（实测 y 662~737 / 763~838 / 864~939），
# 第三行会带「トラブル追加」，所以直接按固定行选，不用读文字。
# 授業 与 おでかけ 的选项行位置几乎一致（实测 授業 700/800/901，おでかけ 698/788/878），共用一组。
OPTION_SLOTS = [(360, 698), (360, 793), (360, 888)]
CLASS_OPTION_SLOTS = OPTION_SLOTS
ROI_OPTION_HEADER = [40, 30, 190, 70]  # 「授業」/「おでかけ」页眉
# 三选一取卡页的取景框（720 基准，ORB 标定：卡面按 0.47 缩放显示在 107x160 卡框里）
PICK_CARD_SLIVERS = [(193, 829, 41, 106), (332, 829, 40, 105), (471, 828, 41, 106)]
# 该页卡面被角标覆盖、显示又小，分数普遍只有 0.4~0.6，所以单独放宽阈值
PICK_MIN_SCORE = 0.35
PICK_MIN_MARGIN = 0.04
ROI_ITEM_PROMPT = [100, 600, 540, 70]  # 「獲得するPアイテムを選択してください」
ITEM_SLOTS = [(136, 875), (356, 875), (571, 875)]  # 三个背包的白色屏幕中心
ITEM_RECEIVE = (359, 1079)  # 「受け取る」按钮中心
ROI_CUSTOMIZE_HEADER = [40, 30, 200, 70]  # 「特別指導」页眉
CUSTOMIZE_EXIT = (650, 1083)  # 「✕ 終了」胶囊（右下，实测中心）
ROI_CARD_PROMPT = [110, 600, 520, 80]  # 「受け取るスキルカードを選んでください。」
ROI_CARD_BUTTONS = [40, 1030, 640, 150]  # 取卡页底部按钮带（受け取る / 再抽選 / カード除去）
CARD_PICK_SLOTS = [(213, 908), (350, 908), (487, 908)]  # 三张候选卡的中心（720x1280）
RECEIVE_BUTTON = (360, 1121)  # 「受け取る」按钮中心  # 考试开始画面「合格条件 選抜試験1突破ライン」
# 三张课卡的固定栅格（720x1280 实测）：列左边界/宽度、卡顶、卡高。
# SP 角标固定贴在卡左上角（卡左 -2，卡顶 -4），所以按栅格取就不会随 OCR 抖动而漏检。
CARD_COLUMNS = [(85, 177), (272, 177), (450, 186)]
CARD_TOP = 912
CARD_HEIGHT = 186
CARD_WIDTH = 165
# 课卡的 SP 角标在卡片左上角外侧，位置相对标签：横向 -105~-50，纵向 -190~-130
SP_SEARCH = (-110, -180, 120, 85)  # 相对标签中心/上沿：SP 角标的搜索带

ATTR_ORDER = ("Vo", "Da", "Vi")
BASE_SIZE = (720, 1280)


def normalized(image) -> tuple[object, float]:
    """把所有 ROI 统一放在 720x1280 基准上：1080p 窗口先缩放，返回 (图, 点击坐标放大倍数)。"""
    height, width = image.shape[:2]
    if (width, height) == BASE_SIZE:
        return image, 1.0
    try:
        from utils.image_io import resize_image

        return resize_image(image, *BASE_SIZE), width / BASE_SIZE[0]
    except Exception:  # noqa: BLE001 - 缩放失败时按原图继续（ROI 可能不准）
        from utils import logger

        logger.warning("[HIF] 无法缩放到 720x1280，按原始尺寸继续")
        return image, width / BASE_SIZE[0]
LABEL_KINDS = {
    "相談": "shop",
    "差し入れ": "gift",
    "特別指導": "special_guidance",
    "おでかけ": "outing",
    "休む": "rest",
    "授業": "class",
}


def badge_stats(image) -> tuple[float, float]:
    """倒计时徽章区域：(平均亮度, 近白像素占比)。

    徽章是白底黑字，平均值会被「6日」这种大号黑字拉低（实测 186~203），
    而白底占比稳定在 0.60 左右，所以用占比判页更稳。
    """
    x, y, w, h = ROI_COUNTDOWN
    patch = image[y : y + h, x : x + w]
    if patch.size == 0:
        return 0.0, 0.0
    mean = float(0.114 * patch[..., 0].mean() + 0.587 * patch[..., 1].mean() + 0.299 * patch[..., 2].mean())
    white = float((patch.min(axis=2) > 200).mean())
    return mean, white


def looks_like_day_screen(image) -> bool:
    return badge_stats(image)[1] >= 0.40


def _ocr(context, image, node: str, roi, expected=None) -> list:
    override = {"roi": list(roi)}
    if expected:
        override["expected"] = expected
    detail = context.run_recognition(node, image, pipeline_override={node: override})
    if not detail or not detail.hit:
        return []
    return list(getattr(detail, "filtered_results", None) or getattr(detail, "all_results", None) or [])


def ocr_text(context, image, node: str, roi) -> str:
    return "".join(item.text for item in _ocr(context, image, node, roi))


def _number(text: str) -> int | None:
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


def classify(text: str) -> tuple[str | None, str | None]:
    """标签文字 → (动作种类, 属性)。属性只对レッスン有意义。"""
    cleaned = text.replace(" ", "").replace("　", "")
    if not cleaned:
        return None, None
    for label, kind in LABEL_KINDS.items():
        if label in cleaned:
            return kind, None
    if "レッスン" in cleaned:
        for attr in ATTR_ORDER:
            if cleaned.startswith(attr) or f"{attr}." in cleaned or f"{attr}．" in cleaned:
                return "training", attr
        return "training", None
    return None, None


def read_screen(context, image) -> dict:
    """读一帧 HIF 行动画面。返回的结构同时给日志和决策用。"""
    exam_text = ocr_text(context, image, "HifOcrText", ROI_EXAM)
    countdown = _number(ocr_text(context, image, "HifOcrNumber", ROI_COUNTDOWN))
    exams = exam_text.replace(" ", "")
    exam_no = None
    for index in range(1, 5):
        if str(index) in exams:
            exam_no = index
            break

    stats = {}
    for attr, roi in zip(ATTR_ORDER, ROI_STATS):
        value = _number(ocr_text(context, image, "HifOcrNumber", roi))
        # 上限 3000；越界基本是 OCR 把邻近数字/图标粘进来了，当作没读到
        stats[attr] = value if value is not None and 0 <= value <= 3000 else None

    labels = []
    for item in _ocr(context, image, "HifOcrText", ROI_LABELS):
        kind, attr = classify(item.text)
        entry = {"text": item.text, "kind": kind, "attr": attr, "box": list(item.box)}
        if kind == "training":
            # 用固定栅格对齐：标签中心吸附到最近的卡列，卡片区域与 SP 角标都由此决定。
            center = item.box[0] + item.box[2] // 2
            left, width = min(CARD_COLUMNS, key=lambda col: abs(col[0] + col[1] // 2 - center))
            card = [left, CARD_TOP, width, CARD_HEIGHT]
            detail = context.run_recognition(
                "HifSpBadge", image, pipeline_override={"HifSpBadge": {"roi": [left - 6, CARD_TOP - 10, 72, 72]}}
            )
            entry["sp"] = bool(detail and detail.hit)
            entry["sp_score"] = round(float(detail.best_result.score), 3) if detail and detail.hit and detail.best_result else 0.0
            entry["card"] = card
        labels.append(entry)
    labels.sort(key=lambda entry: entry["box"][0])

    rest_text = ocr_text(context, image, "HifOcrText", ROI_REST)
    rest_visible = "休む" in rest_text.replace(" ", "")

    health_text = ocr_text(context, image, "HifOcrText", ROI_HEALTH).replace(" ", "")
    health_current = health_max = None
    if "/" in health_text:
        left, _, right = health_text.partition("/")
        health_current, health_max = _number(left), _number(right)

    return {
        "exam_no": exam_no,
        "exam_text": exam_text,
        "countdown": countdown,
        "stats": stats,
        "labels": labels,
        "rest_visible": rest_visible,
        "rest_text": rest_text,
        "health": {"current": health_current, "max": health_max},
    }


def decide(
    screen: dict, schedule: dict, build: dict, combo: str | None = None, plan_used: int = 0
) -> dict | None:
    """根据画面读数给这一天的选择。返回 {kind, attr, box, reason}，None 表示读不全。"""
    days = hif.phase_days(schedule, "选拔" if (screen.get("exam_no") or 1) <= 3 else "本战")
    countdown = screen.get("countdown")
    day = hif.day_from_countdown(days, countdown, screen.get("exam_no")) if countdown is not None else None
    if day is None:
        return None
    entry = next((item for item in days if int(item["day"]) == day), None)
    if entry is None:
        return None
    if day == 1 and plan_used > 1:  # 回到第 1 天 = 新一轮培育，队列重新开始
        plan_used = 0

    profile = hif.combo_targets(build, combo)
    plan = profile.get("plan", "logic")
    offered = [label["kind"] for label in screen["labels"] if label["kind"]]
    lessons = [
        {"attr": label["attr"], "sp": bool(label.get("sp")), "box": label["box"], "text": label["text"],
         "cost": label.get("cost")}
        for label in screen["labels"]
        if label["kind"] == "training" and label["attr"]
    ]

    # 训练日：画面上全是レッスン卡，按属性目标选（SP 来自卡面角标）
    if lessons and set(offered) == {"training"}:
        missing = [attr for attr, value in screen["stats"].items() if value is None]
        if missing or len(screen["stats"]) < 3:
            logger.info(f"[HIF] 属性数值没读全（缺 {missing}），本帧不选课")
            return None
        targets = profile["targets"]
        choice = hif.choose_lesson_cards(lessons, screen["stats"], targets)
        if not choice:
            return None
        return {"kind": "training", "attr": choice["attr"], "box": choice.get("card") or choice["box"],
                "day": day, "reason": "课卡选择", "plan_used": plan_used}

    kind, new_used = hif.plan_cursor(
        entry, plan=plan, build=build, offered=offered, used=plan_used
    )
    kind = hif.choose_action(
        entry,
        plan=plan,
        build=build,
        state={"health": screen.get("health") or {}},
        offered=offered,
        rest_available=screen["rest_visible"],
        used=plan_used,
    )
    plan_used = new_used
    if not kind:
        return None
    if kind == "rest":
        return {"kind": "rest", "attr": None, "box": list(ROI_REST), "day": day, "reason": "休む按钮",
                "plan_used": plan_used}
    match = next((label for label in screen["labels"] if label["kind"] == kind), None)
    if not match:
        return None
    return {"kind": kind, "attr": match["attr"], "box": match["box"], "day": day, "reason": "日程偏好",
            "plan_used": plan_used}


def class_rows(image) -> list[dict]:
    """授業 画面：按亮色横条找出三个选项行，给出 (框, 行序号)。不做文字判断，只定位。"""
    import numpy as np

    x, y, w, h = CLASS_BAND
    patch = image[y : y + h, x : x + w]
    if patch.size == 0:
        return []
    gray = patch.astype("float32").mean(axis=2)
    rows = (gray > 200).mean(axis=1)
    bands, start = [], None
    for index, value in enumerate(rows > 0.5):
        if value and start is None:
            start = index
        if not value and start is not None:
            if index - start >= 30:
                bands.append((start, index))
            start = None
    if start is not None and len(rows) - start >= 30:
        bands.append((start, len(rows)))
    return [
        {"index": order, "box": [x, y + top, w, bottom - top]}
        for order, (top, bottom) in enumerate(bands)
    ]


def format_report(screen: dict, choice: dict | None) -> str:
    stats = " ".join(f"{attr}={screen['stats'].get(attr)}" for attr in ATTR_ORDER)
    labels = " / ".join(f"{label['text']}({label['kind'] or '?'})" for label in screen["labels"])
    health = screen.get("health") or {}
    head = (
        f"倒计时={screen['countdown']} 考试={screen['exam_no']} 统计[{stats}]"
        f" 体力={health.get('current')}/{health.get('max')} 休む={screen['rest_visible']}"
    )
    body = f"标签[{labels}]"
    tail = f"→ 第{choice['day']}天 选 {choice['kind']}" + (f"·{choice['attr']}" if choice.get("attr") else "") if choice else "→ 读不全，不动作"
    return f"{head} {body} {tail}"
