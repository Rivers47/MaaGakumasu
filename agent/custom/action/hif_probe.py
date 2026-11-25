"""HIF 行动画面测试：读取当前天数/选项/属性，并打印（可选）将要执行的选择。

参数（custom_action_param）：{"act": false} 只读；true 时点击选中的卡。
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.agent.agent_server import AgentServer

from custom.vision.card_art import crop_vector, get_index
from produce import card_priority, hif, hif_day


CAPTURE_DIR = Path("debug/hif")
CLICK_COOLDOWN = 8.0  # 点完等子流程跑完再看屏
CLICK_GAP = 0.3  # 与其他培育动作一致：需要连点两次才进入


def save_evidence(image, screen, choice, directory: Path | None = None) -> None:
    """把这一帧和读数存下来，方便离线调 ROI（不依赖面板/日志）。"""
    try:
        from utils.image_io import encode_png

        folder = Path(directory) if directory else CAPTURE_DIR
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        base = folder / f"{stamp}_{image.shape[1]}x{image.shape[0]}"
        base.with_suffix(".png").write_bytes(encode_png(image))
        base.with_suffix(".json").write_text(
            json.dumps({"screen": screen, "choice": choice}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001 - 存图失败不影响识别
        logger.debug("[HIF] 存证失败")


def badge_stats(image) -> tuple[float, float]:
    """倒计时徽章区域：(平均亮度, 近白像素占比)。

    徽章是白底黑字，平均值会被「6日」这种大号黑字拉低（实测 186~203），
    而白底占比稳定在 0.60 左右，所以用占比判页更稳。
    """
    x, y, w, h = hif_day.ROI_COUNTDOWN
    patch = image[y : y + h, x : x + w]
    if patch.size == 0:
        return 0.0, 0.0
    mean = float(0.114 * patch[..., 0].mean() + 0.587 * patch[..., 1].mean() + 0.299 * patch[..., 2].mean())
    white = float((patch.min(axis=2) > 200).mean())
    return mean, white


def looks_like_day_screen(image) -> bool:
    return badge_stats(image)[1] >= 0.40


@AgentServer.custom_action("ProduceHifDay")
class ProduceHifDay(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = {}
        raw = getattr(argv, "custom_action_param", "") or ""
        if raw.strip():
            try:
                params = json.loads(raw)
            except Exception:  # noqa: BLE001
                logger.warning(f"[HIF] 参数解析失败：{raw!r}")
        act = bool(params.get("act"))
        max_clicks = int(params.get("max_clicks", 1))
        now = time.time()
        if now < getattr(self, "_paused_until", 0.0):
            return True
        if act and getattr(self, "_clicks", 0) >= max_clicks:
            if not getattr(self, "_limit_logged", False):
                self._limit_logged = True
                logger.info(f"[HIF] 已点击 {self._clicks} 次（上限 {max_clicks}），本任务不再动作")
            return True

        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            image, scale = hif_day.normalized(raw)
            if not looks_like_day_screen(image):
                logger.debug("[HIF] 不在日行动画面，跳过")
                return True
            screen = hif_day.read_screen(context, image)
            screen["scale"] = scale
            # 更严的判定：倒计时必须读出数字、且至少认出一个卡名标签，才认为这是"日行动画面"。
            # 送り状/授業/商店等子画面顶部也可能有亮框，不能只看亮度。
            if screen.get("countdown") is None or not any(label.get("kind") for label in screen["labels"]):
                logger.debug(
                    "[HIF] 不是日行动画面（倒计时=%r，标签=%r），跳过"
                    % (screen.get("countdown"), [label["text"] for label in screen["labels"]])
                )
                return True
            if params.get("save_frame"):
                save_evidence(image, screen, None)
            try:
                choice = hif_day.decide(screen, hif.load_schedule(), hif.load_build(), params.get("combo"))
            except Exception:  # noqa: BLE001 - 数据文件缺失等，先把读数打出来
                logger.exception("[HIF] 决策失败（数据文件？）")
                logger.info("[HIF] 原始读数：" + json.dumps(screen, ensure_ascii=False))
                return True
            logger.info("[HIF] " + hif_day.format_report(screen, choice))
            logger.debug("[HIF] 读数：" + json.dumps(screen, ensure_ascii=False))
            if not act:
                return True
            if not choice or not choice.get("box"):
                logger.warning("[HIF] 没有可点击的目标")
                return True
            x, y, w, h = (int(round(float(v) * scale)) for v in choice["box"])
            # 和现有培育动作一样：单击只选中，连点两次才进入
            context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
            time.sleep(CLICK_GAP)
            context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
            self._clicks = getattr(self, "_clicks", 0) + 1
            self._paused_until = time.time() + CLICK_COOLDOWN
            logger.info(f"[HIF] 已点击 {choice['kind']}·{choice.get('attr') or ''}（第 {self._clicks} 次）")
        except Exception:  # noqa: BLE001 - 出错要留痕，不让框架静默吞掉
            logger.exception("[HIF] 读取或点击失败")
        return True


PICK_PROBE_DIR = Path("debug/hif_pick_probe")


def _save_pick_crops(image, cards, folder: Path, scale: float = 1.0) -> None:
    """存下三张卡"实际送去匹配的裁剪图"以及索引里对应卡的同区域图，便于肉眼比对为什么分数低。"""
    try:
        import cv2

        from custom.vision.card_art import SRC_BOX, art_files
        from utils.image_io import encode_png
    except Exception:  # noqa: BLE001 - 缺依赖时静默跳过，不影响测试
        logger.debug("[HIF] 跳过裁剪图保存（缺 cv2）", exc_info=True)
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        x1, y1, x2, y2 = SRC_BOX
        for index, (slot, card) in enumerate(zip(hif_day.PICK_CARD_SLIVERS, cards), start=1):
            x, y, w, h = (int(round(float(value) * scale)) for value in slot)
            crop = image[y : y + h, x : x + w]
            if crop.size == 0:
                continue
            (folder / f"slot{index}_screen.png").write_bytes(encode_png(crop))
            # 4 倍最近的放大版，方便直接看清细节
            big = crop.repeat(4, axis=0).repeat(4, axis=1)
            (folder / f"slot{index}_screen_x4.png").write_bytes(encode_png(big))
            path = art_files(card.get("asset"))
            art = cv2.imread(str(path), cv2.IMREAD_COLOR) if path else None
            if art is None:
                continue
            ref = cv2.resize(art[y1:y2, x1:x2], (w, h), interpolation=cv2.INTER_AREA)
            (folder / f"slot{index}_ref.png").write_bytes(encode_png(ref))
            (folder / f"slot{index}_pair.png").write_bytes(encode_png(cv2.hconcat([crop, ref])))
        logger.info(f"[HIF] 取卡测试：裁剪图已存到 {folder}")
    except Exception:  # noqa: BLE001 - 存图失败不影响测试
        logger.debug("[HIF] 裁剪图保存失败", exc_info=True)


@AgentServer.custom_action("ProduceHifPickProbe")
class ProduceHifPickProbe(CustomAction):
    """一次性调试：在三选一取卡页识别三张卡、打印优先表推荐，不点击、不改游戏状态。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = {}
        raw = getattr(argv, "custom_action_param", "") or ""
        if isinstance(raw, dict):
            params = raw
        elif str(raw).strip():
            try:
                params = json.loads(raw)
            except Exception:  # noqa: BLE001
                logger.warning(f"[HIF] 取卡测试参数解析失败：{raw!r}")
        style = str(params.get("style") or "logic/goodImpressionTurns")
        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            image, scale = hif_day.normalized(raw)
            prompt = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_CARD_PROMPT).replace(" ", "")
            buttons = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_CARD_BUTTONS).replace(" ", "")
            on_page = "スキルカードを選んで" in prompt or (
                "受け取る" in buttons and ("再抽選" in buttons or "カード除去" in buttons)
            )
            if not on_page:
                logger.warning(f"[HIF] 取卡测试：当前不是三选一页面（正文={prompt!r} 按钮={buttons!r}）")
                return True
            cards = _read_pick_cards(raw, scale)
            folder = PICK_PROBE_DIR / datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            best_index, best_tier = card_priority.best([card["name"] for card in cards], style)
            for index, card in enumerate(cards):
                tier = card_priority.tier_of(card["name"], style)
                tier_text = f"第{tier + 1}梯队" if tier is not None else "不在优先表"
                logger.info(
                    f"[HIF] 取卡测试 第{index + 1}张：{card['name'] or '未识别'}"
                    f" 分数={card['score']:.2f} 偏移={card.get('offset')} 理由={card['reason']} {tier_text}"
                )
            if best_index is None:
                logger.info(f"[HIF] 取卡测试：流派={style} → 三张都不在优先表，实际会点第一张（当前不会点击）")
            else:
                logger.info(
                    f"[HIF] 取卡测试：流派={style} → 会点第 {best_index + 1} 张 "
                    f"{cards[best_index]['name']}（第{best_tier + 1}梯队）（当前不会点击）"
                )
            _save_pick_crops(raw, cards, folder, scale)
            save_evidence(
                image,
                {
                    "style": style,
                    "cards": cards,
                    "slivers": [list(slot) for slot in hif_day.PICK_CARD_SLIVERS],
                },
                {"index": best_index, "tier": best_tier},
                directory=folder,
            )
        except Exception:  # noqa: BLE001 - 出错要留痕
            logger.exception("[HIF] 取卡测试失败")
        return True


# ---------------------------------------------------------------- 正式流程节点


_PENDING: dict = {}
# 同一天只行动一次：动作的子流程（支援卡事件等）可能让日画面仍在背后显示，
# 且已用掉的选项会从卡面上消失，不能据此当成"新的一天"。
_LAST_DAY: int | None = None
# 授業/おでかけ 每天只处理一次：选完选项后卡片三选一页面仍带同样的页眉，不能再看成新的选项对话
_OPTION_DONE = False
_LAST_SKIP: dict = {}
_LAST_MISS: dict = {}
# plan_order 是"队列"（gift 出现 5 次 = 要送 5 次），游标跨帧保留；回到第 1 天视为新的一轮
_PLAN_USED = 0


def _gate_and_read(context, image, combo: str | None = None):
    """统一入口：不在日行动画面就返回 None，否则返回 (screen, choice)。所有 ROI 基于 720x1280。"""
    image, scale = hif_day.normalized(image)
    if not looks_like_day_screen(image):
        global _LAST_MISS
        mean, white = badge_stats(image)
        now = time.time()
        if now - _LAST_MISS.get("at", 0.0) > 5.0:
            _LAST_MISS["at"] = now
            logger.info(
                f"[HIF] 跳过：徽章区 亮度={mean:.0f} 白占比={white:.2f}（<0.40 判定为非日行动画面）"
            )
            save_evidence(image, {"badge_mean": round(mean, 1), "badge_white": round(white, 2)}, None)
        return None
    screen = hif_day.read_screen(context, image)
    screen["scale"] = scale
    if screen.get("countdown") is None or not any(label.get("kind") for label in screen["labels"]):
        state = (screen.get("countdown"), tuple(label["text"] for label in screen["labels"]))
        if state != _LAST_SKIP.get("state"):
            _LAST_SKIP["state"] = state
            logger.info(
                "[HIF] 识别不到日行动画面：倒计时=%r 标签=%r（之后同样的画面不再重复打印）"
                % (screen.get("countdown"), [label["text"] for label in screen["labels"]])
            )
        return None
    global _PLAN_USED
    try:
        choice = hif_day.decide(screen, hif.load_schedule(), hif.load_build(), combo, plan_used=_PLAN_USED)
    except Exception:  # noqa: BLE001
        logger.exception("[HIF] 决策失败")
        return None
    if choice and choice.get("plan_used") is not None:
        _PLAN_USED = int(choice["plan_used"])
    return screen, choice


@AgentServer.custom_recognition("ProduceHifDayFlag")
class ProduceHifDayFlag(CustomRecognition):
    """日行动画面：算出这一天的选择并缓存给动作节点。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            return self._analyze(context, argv)
        except Exception:  # noqa: BLE001 - 识别异常要留在我们自己的日志里
            logger.exception("[HIF] 日行动识别异常")
            return None

    def _analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        image = argv.image
        combo = None
        raw = getattr(argv, "custom_recognition_param", "") or ""
        if raw.strip():
            try:
                combo = json.loads(raw).get("combo")
            except Exception:  # noqa: BLE001
                logger.warning(f"[HIF] 识别参数解析失败：{raw!r}")
        got = _gate_and_read(context, image, combo)
        if not got:
            return None
        screen, choice = got
        logger.info("[HIF] " + hif_day.format_report(screen, choice))
        if not choice or not choice.get("box"):
            return None
        global _LAST_DAY
        if choice.get("day") is not None and choice["day"] == _LAST_DAY:
            logger.debug(f"[HIF] 第{choice['day']}天已行动过，等子流程结束")
            return None
        _LAST_DAY = choice["day"]
        _PENDING["choice"] = choice
        _PENDING["screen"] = screen
        return CustomRecognition.AnalyzeResult(box=[int(v) for v in choice["box"]], detail={"reason": choice.get("reason")})


@AgentServer.custom_action("ProduceHifDayAct")
class ProduceHifDayAct(CustomAction):
    """点击日行动画面选中的卡（和现有培育动作一样连点两次）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        choice = _PENDING.pop("choice", None)
        screen = _PENDING.pop("screen", None) or {}
        if not choice or not choice.get("box"):
            return True
        try:
            scale = float(screen.get("scale", 1.0))
            x, y, w, h = (int(round(float(v) * scale)) for v in choice["box"])
            context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
            time.sleep(CLICK_GAP)
            context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
            global _OPTION_DONE
            _OPTION_DONE = False
            logger.info(f"[HIF] 执行 {choice['kind']}" + (f"·{choice['attr']}" if choice.get("attr") else ""))
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 点击失败")
            return True
        return True


@AgentServer.custom_recognition("ProduceHifItemFlag")
class ProduceHifItemFlag(CustomRecognition):
    """「獲得するPアイテムを選択してください」：三个背包再按受け取る。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            image, _ = hif_day.normalized(argv.image)
            text = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_ITEM_PROMPT).replace(" ", "")
            if "アイテムを選択" not in text:
                return None
            cx, cy = hif_day.ITEM_SLOTS[0]
            return CustomRecognition.AnalyzeResult(box=[cx - 80, cy - 90, 160, 180], detail={"text": text})
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] Pアイテム选择识别异常")
            return None


@AgentServer.custom_action("ProduceHifItemAct")
class ProduceHifItemAct(CustomAction):
    """先选第一个背包，再按受け取る（选哪个 P 道具还没规则，先保证流程能走）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            _, scale = hif_day.normalized(raw)
            cx, cy = hif_day.ITEM_SLOTS[0]
            context.tasker.controller.post_click(int(cx * scale), int(cy * scale)).wait()
            time.sleep(0.4)
            bx, by = hif_day.ITEM_RECEIVE
            for _ in range(2):
                context.tasker.controller.post_click(int(bx * scale), int(by * scale)).wait()
                time.sleep(CLICK_GAP)
            logger.info("[HIF] Pアイテム：已选第一个并受け取る")
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] Pアイテム选择失败")
        return True


@AgentServer.custom_recognition("ProduceHifCustomizeFlag")
class ProduceHifCustomizeFlag(CustomRecognition):
    """特別指導（カスタマイズ）画面：暂不处理改哪张牌，进页面直接按「終了」退出。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            image, _ = hif_day.normalized(argv.image)
            header = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_CUSTOMIZE_HEADER).replace(" ", "")
            if "特別指導" not in header:
                return None
            x, y = hif_day.CUSTOMIZE_EXIT
            return CustomRecognition.AnalyzeResult(box=[x - 60, y - 30, 120, 60], detail={"header": header})
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 特別指導识别异常")
            return None


@AgentServer.custom_action("ProduceHifCustomizeAct")
class ProduceHifCustomizeAct(CustomAction):
    """按「✕ 終了」离开特別指導页面，把这一天让给别的行动。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            _, scale = hif_day.normalized(raw)
            x, y = hif_day.CUSTOMIZE_EXIT
            context.tasker.controller.post_click(int(x * scale), int(y * scale)).wait()
            time.sleep(CLICK_GAP)
            logger.info("[HIF] 特別指導：已按「終了」退出")
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 退出特別指導失败")
        return True


_LAST_STYLE = ""


def _read_pick_cards(image, scale: float = 1.0) -> list[dict]:
    """三选一页的三张卡：按标定好的取景框各认一次。

    取景框是 720 基准，image 传原始帧 + scale（1080p 时 1.5）比先缩放到 720 再裁略好：
    实机同一帧 0.543/0.674/0.371（720）→ 0.544/0.674/0.438（1080）。
    """
    index = get_index()
    cards = []
    for slot in hif_day.PICK_CARD_SLIVERS:
        # 取景框只是标定值，实际可能有 1~3px 偏移：在 ±2px 内搜一遍取最高分，
        # 比手工微调固定偏移稳（实机 思い出し笑い 0.543 → 0.580）。
        best = None
        for dx in (-2, -1, 0, 1, 2):
            for dy in (-2, -1, 0, 1, 2):
                box = tuple(float(value) * scale for value in (slot[0] + dx, slot[1] + dy, slot[2], slot[3]))
                hit = index.identify(crop_vector(image, box), min_score=0.0, min_margin=0.0)
                if best is None or hit.score > best[0].score:
                    best = (hit, dx, dy)
        result, dx, dy = best
        if result.score < hif_day.PICK_MIN_SCORE or result.margin < hif_day.PICK_MIN_MARGIN:
            result = index.identify(
                crop_vector(image, tuple(float(value) * scale for value in slot)),
                min_score=hif_day.PICK_MIN_SCORE,
                min_margin=hif_day.PICK_MIN_MARGIN,
            )
            dx = dy = 0
        cards.append(
            {
                "name": result.name,
                "score": round(result.score, 3),
                "reason": result.reason,
                "asset": result.asset_id,
                "offset": [dx, dy],
            }
        )
    return cards


def _style_of(argv) -> str:
    """任务选项「卡牌流派」通过 custom_recognition_param 传进来：{"style": "logic/goodImpressionTurns"}。"""
    raw = getattr(argv, "custom_recognition_param", "") or ""
    if not raw.strip():
        return ""
    try:
        return str(json.loads(raw).get("style") or "")
    except Exception:  # noqa: BLE001
        logger.warning(f"[HIF] 卡牌流派参数解析失败：{raw!r}")
        return ""


@AgentServer.custom_recognition("ProduceHifPickCardFlag")
class ProduceHifPickCardFlag(CustomRecognition):
    """授業/事件后的「受け取るスキルカードを選んでください」页。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            raw = argv.image
            image, scale = hif_day.normalized(raw)
            text = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_CARD_PROMPT).replace(" ", "")
            buttons = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_CARD_BUTTONS).replace(" ", "")
            if not ("スキルカードを選んで" in text or ("受け取る" in buttons and ("再抽選" in buttons or "カード除去" in buttons))):
                return None
            global _LAST_STYLE
            style = _style_of(argv)
            if style != _LAST_STYLE:
                _LAST_STYLE = style
                logger.info(f"[HIF] 取卡流派={style or '未设置'}")
            cards = _read_pick_cards(raw, scale)
            folder = PICK_PROBE_DIR / datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            best_index, best_tier = card_priority.best([card["name"] for card in cards], style)
            choose = bool(hif.load_build().get("pick_choose"))
            detail = {
                "cards": cards,
                "style": style,
                "best": best_index,
                "tier": best_tier,
                "choose": choose,
            }
            _PENDING["pick"] = detail
            shown = " / ".join(
                f"{card['name'] or '?'}({card['score']:.2f}@{card.get('offset', [0, 0])[0]:+d}{card.get('offset', [0, 0])[1]:+d})"
                for card in cards
            )
            if best_index is None:
                logger.info(f"[HIF] 取卡识别：{shown} → 三张都不在优先表，仍取第一张")
            else:
                tier = f"第{best_tier + 1}梯队" if best_tier is not None else "?"
                action = "点选" if choose else "只记录（pick_choose=false）"
                logger.info(f"[HIF] 取卡识别：{shown} → 推荐 {cards[best_index]['name']}（{tier}，{action}）")
            return CustomRecognition.AnalyzeResult(
                box=[hif_day.CARD_PICK_SLOTS[0][0] - 55, hif_day.CARD_PICK_SLOTS[0][1] - 70, 110, 140],
                detail={"text": text},
            )
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 取卡页识别异常")
            return None


@AgentServer.custom_action("ProduceHifPickCardAct")
class ProduceHifPickCardAct(CustomAction):
    """选第一张卡再按「受け取る」。目前没有按强度挑卡，只保证流程能继续。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            _, scale = hif_day.normalized(raw)
            cx, cy = hif_day.CARD_PICK_SLOTS[0]
            pick = _PENDING.pop("pick", None) or {}
            if pick.get("choose") and pick.get("best") is not None:
                cx, cy = hif_day.CARD_PICK_SLOTS[int(pick["best"])]
                logger.info(f"[HIF] 取卡：点推荐的第 {int(pick['best']) + 1} 张")
            context.tasker.controller.post_click(int(cx * scale), int(cy * scale)).wait()
            time.sleep(0.4)
            bx, by = hif_day.RECEIVE_BUTTON
            context.tasker.controller.post_click(int(bx * scale), int(by * scale)).wait()
            time.sleep(CLICK_GAP)
            context.tasker.controller.post_click(int(bx * scale), int(by * scale)).wait()
            logger.info("[HIF] 取卡：已选第一张并按受け取る")
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 取卡失败")
        return True


@AgentServer.custom_recognition("ProduceHifExamFlag")
class ProduceHifExamFlag(CustomRecognition):
    """考试开始画面：归一化到 720 基准后模板匹配「合格条件」，命中就结束任务。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            image, scale = hif_day.normalized(argv.image)
            detail = context.run_recognition(
                "HifExamTemplate", image, pipeline_override={"HifExamTemplate": {"roi": [0, 540, 720, 140]}}
            )
            if detail and detail.hit and detail.box[2] >= 100:
                logger.warning("[HIF] 检测到考试开始画面，结束任务")
                return CustomRecognition.AnalyzeResult(
                    box=[int(round(float(v))) for v in detail.box], detail={"source": "exam_flag"}
                )
            # HIF 的课程不出牌，所以在 HIF 模式下看到「手牌 + 体力标志」就一定是考试
            cards = context.run_recognition("ProduceRecognitionCards", image)
            health = context.run_recognition("ProduceRecognitionHealthFlag", image)
            if cards and cards.hit and health and health.hit:
                logger.warning("[HIF] 已进入考试出牌画面，结束任务")
                return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"source": "cards"})
            return None
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 考试识别异常")
            return None


@AgentServer.custom_recognition("ProduceHifOptionFlag")
class ProduceHifOptionFlag(CustomRecognition):
    """授業 / おでかけ 的选项对话：行位置固定，按配置点对应行，不读选项文字。"""

    # 页眉文字 → 画面种类
    HEADERS = {"授業": "class", "おでかけ": "outing"}

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            return self._analyze(context, argv)
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 选项对话识别异常")
            return None

    def _analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if _OPTION_DONE:
            return None
        image, _ = hif_day.normalized(argv.image)
        header = hif_day.ocr_text(context, image, "HifOcrText", hif_day.ROI_OPTION_HEADER).replace(" ", "")
        kind = next((value for text, value in self.HEADERS.items() if text in header), None)
        if kind is None:
            return None
        rows = 3
        option = int((hif.load_build().get("option_rows") or {}).get("授業" if kind == "class" else "おでかけ", 0))
        option = max(0, min(option, len(hif_day.OPTION_SLOTS) - 1))
        _PENDING["option"] = {"kind": kind, "option": option}
        cx, cy = hif_day.OPTION_SLOTS[option]
        return CustomRecognition.AnalyzeResult(box=[cx - 200, cy - 30, 400, 60], detail={"kind": kind, "option": option, "rows": rows})


@AgentServer.custom_action("ProduceHifOptionAct")
class ProduceHifOptionAct(CustomAction):
    """按固定行点击选项（单击选中 + 再点确认）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        pending = _PENDING.pop("option", None)
        if not pending:
            return True
        try:
            raw = context.tasker.controller.post_screencap().wait().get()
            _, scale = hif_day.normalized(raw)
            cx, cy = hif_day.OPTION_SLOTS[int(pending["option"])]
            for _ in range(2):
                context.tasker.controller.post_click(int(cx * scale), int(cy * scale)).wait()
                time.sleep(CLICK_GAP)
            global _OPTION_DONE
            _OPTION_DONE = True
            label = "授業" if pending["kind"] == "class" else "おでかけ"
            logger.info(f"[HIF] {label} 选第 {int(pending['option']) + 1} 项（固定行）")
        except Exception:  # noqa: BLE001
            logger.exception("[HIF] 选项点击失败")
        return True

