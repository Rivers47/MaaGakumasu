"""卡牌识别测试：不点击、不改动游戏状态，只识别画面上的手牌并打印结果。

两个入口共用本动作，靠流水线参数区分：
  CardProbe      循环：只在出牌场景里识别，画面内容不变时不重复打印
  CardProbeOnce  单次：截图 → 识别一次 → 打印（含「没有手牌」）→ 保存截图与 JSON

识别默认不依赖 YOLO：按手牌张数枚举固定布局（card_art.HAND_CENTERS），取整组都能认出的那一组。
流水线参数 "use_detector": true 时改用 YOLO 检测框取景（旧路径，保留用于对照排查）。

日志写在 debug/custom/YYYY-MM-DD.log（控制台同样输出）；单次模式的截图在 debug/card_probe/。
取景需要微调时用环境变量 CARD_ART_OFFSET="dx,dy"（720p 像素）。
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from custom.vision.card_art import (
    CARD_WIDTH,
    GLOW_HALO,
    HAND_CENTERS,
    HAND_CENTER_SHIFT,
    HAND_TOP,
    REASON_OK,
    TROUBLE_CATEGORY,
    crop_vector,
    get_index,
    sliver_from_box,
    slots_for_hand,
)

# 布局模式下，整组槽位里最差一张也要达到这个分数
LAYOUT_MIN_SCORE = 0.55
# 检测框模式下，过小的框视为误检
MIN_BOX = (40, 60)
# 不在出牌场景时不做识别，只每隔这么多帧确认一次
IDLE_PROBE_INTERVAL = 5
# 单次模式的截图目录
CAPTURE_DIR = Path("debug/card_probe")

# 可打性：卡名栏左侧空白处的亮度（相对卡框左上角）。可打约 215~230，被压暗时约 100~120。
# 落在两阈值之间时给「未知」，不猜。
PLAY_PATCH = (6, 208, 40, 24)
PLAY_BRIGHT = 190.0
PLAY_DARK = 150.0


def _env_nudge() -> tuple[int, int]:
    """CARD_ART_OFFSET="dx,dy"（720p 像素），用来手工微调取景。"""
    raw = os.environ.get("CARD_ART_OFFSET", "").strip()
    if not raw:
        return 0, 0
    try:
        dx, dy = (int(part) for part in raw.replace(" ", "").split(","))
        return dx, dy
    except Exception:  # noqa: BLE001 - 环境变量写错时按默认值
        logger.warning(f"[卡牌] CARD_ART_OFFSET 解析失败：{raw!r}，改用默认取景")
        return 0, 0


def _params(argv: CustomAction.RunArg) -> dict:
    """custom_action_param 是 JSON 字符串。"""
    raw = getattr(argv, "custom_action_param", "") or ""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001 - 参数写错时按默认模式跑
        logger.warning(f"[卡牌] custom_action_param 解析失败：{raw!r}")
        return {}


@AgentServer.custom_action("CardProbe")
class CardProbeAuto(CustomAction):
    """识别画面上的手牌并打日志。"""

    def __init__(self):
        super().__init__()
        self._index_warned = False
        self._last_signature: str | None = None
        self._frames = 0
        self._had_cards = False

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = _params(argv)
        once = bool(params.get("once"))
        save_frame = bool(params.get("save_frame", once))
        use_detector = bool(params.get("use_detector", False))

        started = time.time()
        try:
            image = context.tasker.controller.post_screencap().wait().get()
        except Exception:  # noqa: BLE001 - 截图失败不该中断测试任务
            logger.exception("[卡牌] 截图失败")
            return True

        index = get_index()
        if not index.available and not self._index_warned:
            self._index_warned = True
            logger.error(
                f"[卡牌] {index.error}；先运行 python tools/build_card_art_index.py --source <卡面目录> 生成索引"
            )

        try:
            if once:
                self._run_once(context, image, index, save_frame, use_detector, started)
            else:
                self._run_loop(context, image, index, use_detector, started)
        except Exception:  # noqa: BLE001 - 出错要留痕，不能让框架静默吞掉
            logger.exception("[卡牌] 识别过程出错")
        return True

    # ------------------------------------------------------------------ 单次

    def _run_once(self, context, image, index, save_frame: bool, use_detector: bool, started: float) -> None:
        height, width = image.shape[0], image.shape[1]
        scan = self._scan(context, image, index, use_detector)

        if scan:
            logger.info(
                f"[卡牌] 画面 {width}x{height}，手牌 {scan['count']} 张（{scan['mode']}），取景={scan['geometry']}"
            )
            for line in scan["lines"]:
                logger.info(line)
            logger.info(
                f"[卡牌] 汇总：认出 {scan['identified']}/{scan['count']}，"
                f"库 {index.size if index.available else 0} 张，耗时 {(time.time() - started) * 1000:.0f}ms"
            )
        else:
            logger.info(f"[卡牌] 未识别到手牌（画面 {width}x{height}，模式={'检测框' if use_detector else '布局'})")

        if save_frame:
            saved = self._save(image, scan, index, use_detector)
            if saved:
                logger.info(f"[卡牌] 截图已保存：{saved}.png（同名 .json 是识别结果）")

    # ------------------------------------------------------------------ 循环

    def _run_loop(self, context, image, index, use_detector: bool, started: float) -> None:
        height, width = image.shape[0], image.shape[1]
        self._frames += 1

        # 体力心形只是便宜的预筛：不在出牌场景时不识别，隔几帧再确认一次
        if not self._in_battle_scene(context, image) and self._frames % IDLE_PROBE_INTERVAL:
            return

        scan = self._scan(context, image, index, use_detector)
        if not scan:
            if self._had_cards:
                logger.info(f"[卡牌] 手牌消失（画面 {width}x{height}）")
            self._had_cards = False
            self._last_signature = None
            return
        if not self._had_cards:
            logger.info("[卡牌] 进入出牌场景")
        self._had_cards = True

        signature = f"{width}x{height}|{scan['count']}|{scan['ids']}"
        if signature == self._last_signature:
            logger.info(
                f"[卡牌] 与上一帧相同：{scan['count']} 张，认出 {scan['identified']}，[{', '.join(scan['ids'])}]"
            )
            return
        self._last_signature = signature

        logger.info(
            f"[卡牌] 画面 {width}x{height}，手牌 {scan['count']} 张（{scan['mode']}），取景={scan['geometry']}"
        )
        for line in scan["lines"]:
            logger.info(line)
        logger.info(
            f"[卡牌] 汇总：认出 {scan['identified']}/{scan['count']}，"
            f"库 {index.size if index.available else 0} 张，耗时 {(time.time() - started) * 1000:.0f}ms"
        )

    # ------------------------------------------------------------------ 识别

    def _scan(self, context, image, index, use_detector: bool) -> dict | None:
        if not index.available:
            return None
        return self._scan_detector(context, image, index) if use_detector else self._scan_layouts(image, index)

    def _scan_layouts(self, image, index) -> dict | None:
        """枚举 1~5 张的手牌布局。

        张数多的布局约束更强（每张卡都要落在它的槽位上），所以从多到少取第一个
        「整组都能认出」的布局；一张手牌不能只因为中间那张对得上就判成 1 张。
        """
        for count in sorted(HAND_CENTERS, reverse=True):
            slots = slots_for_hand(count)
            results = [index.identify(crop_vector(image, slot)) for slot in slots]
            if not all(result.reason == REASON_OK for result in results):
                continue
            if min(result.score for result in results) < LAYOUT_MIN_SCORE:
                continue
            cards = [
                (int(round(cx + HAND_CENTER_SHIFT - CARD_WIDTH / 2.0)), HAND_TOP) for cx in HAND_CENTERS[count]
            ]
            return self._build_scan(
                count, cards, slots, results, f"{slots[0][2]}x{slots[0][3]}@布局", "布局", image
            )
        return None

    def _scan_detector(self, context, image, index) -> dict | None:
        """旧路径：用 YOLO 检测框取景（保留用于对照排查）。"""
        results = self._detect(context, image)
        if not results:
            return None
        results.sort(key=lambda item: item.box[0])
        canon_height = self._canonical_height(results)

        slots, identifications, cards = [], [], []
        for item in results:
            slot = sliver_from_box(item.box, canon_height)
            box = canonical_box(item.box, canon_height)
            slots.append(slot)
            identifications.append(index.identify(crop_vector(image, slot)))
            cards.append((int(round(box[0])), int(round(box[1]))))
        return self._build_scan(
            len(slots), cards, slots, identifications, f"{slots[0][2]}x{slots[0][3]}@检测框", "检测框", image
        )

    def _build_scan(self, count: int, cards, slots, results, geometry: str, mode: str, image) -> dict:
        nudge_x, nudge_y = _env_nudge()
        identified = 0
        ids: list[str] = []
        lines: list[str] = []
        records: list[dict] = []

        for slot_index, (slot, result, card) in enumerate(zip(slots, results, cards)):
            x, y, w, h = slot
            rect = (x + nudge_x, y + nudge_y, w, h)
            playable, luminance = _playability(image, card[0], card[1], result.category)
            record = {
                "slot": slot_index,
                "sliver": list(rect),
                "playable": playable,
                "luminance": round(luminance, 1),
                "category": result.category,
                "reason": result.reason,
                "identity": "matched" if result.reason == REASON_OK else "unknown",
                "name": result.name,
                "asset_id": result.asset_id,
                "base_asset": result.base_id,
                "score": round(result.score, 4),
                "margin": round(result.margin, 4),
                "consensus": result.consensus,
                "candidates": [{"asset_id": c.asset_id, "score": round(c.score, 4)} for c in result.candidates[:5]],
            }
            play_text = "是" if playable else "否" if playable is False else "未知"
            if result.reason == REASON_OK:
                identified += 1
                name = result.name or result.base_id or ""
                ids.append(name)
                detail = (
                    f" 卡名={name} 分数={result.score:.3f} 余量={result.margin:.3f}"
                    f" 可打={play_text}({luminance:.0f}) 原画={result.asset_id}"
                )
                verdict = "认出"
            else:
                ids.append("?")
                verdict = "不确定"
                detail = (
                    f" 最佳={result.candidates[0].asset_id if result.candidates else '-'}"
                    f" 分数={result.score:.3f} 余量={result.margin:.3f} 原因={result.reason}"
                )
                if result.candidates:
                    detail += f" 前五[{result.describe_top(3)}]"
            records.append(record)
            lines.append(f"[卡牌] #{slot_index} 取景={rect} → {verdict}{detail}")

        return {
            "mode": mode,
            "count": count,
            "geometry": geometry,
            "lines": lines,
            "ids": ids,
            "records": records,
            "identified": identified,
        }

    # ------------------------------------------------------------------ 落盘

    @staticmethod
    def _save(image, scan: dict | None, index, use_detector: bool) -> Path | None:
        try:
            from utils.image_io import encode_png
        except Exception:  # noqa: BLE001 - 没有编码接口时只打日志
            logger.warning("[卡牌] 无法保存截图：utils.image_io 不可用")
            return None

        CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        base = CAPTURE_DIR / f"{stamp}_{image.shape[1]}x{image.shape[0]}"
        try:
            base.with_suffix(".png").write_bytes(encode_png(image))
        except Exception:  # noqa: BLE001
            logger.exception("[卡牌] 截图编码失败")
            return None

        payload = {
            "saved_at": stamp,
            "image_size": [int(image.shape[1]), int(image.shape[0])],
            "use_detector": use_detector,
            "hand_top": HAND_TOP,
            "mode": scan["mode"] if scan else None,
            "geometry": scan["geometry"] if scan else None,
            "index": {"available": index.available, "size": index.size, "version": index.version},
            "card_count": scan["count"] if scan else 0,
            "identified": scan["identified"] if scan else 0,
            "cards": scan["records"] if scan else [],
        }
        base.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return base

    # ------------------------------------------------------------------ 其它

    @staticmethod
    def _canonical_height(results) -> float:
        """标准卡框高度：推荐牌的光晕会把检测框撑大约 24px，优先用非推荐牌推断。"""
        normal = sorted(float(item.box[3]) for item in results if item.label != "suggestions")
        if normal:
            return normal[len(normal) // 2]
        heights = sorted(float(item.box[3]) for item in results)
        return max(heights[0] - 2 * GLOW_HALO, 1.0)

    @staticmethod
    def _in_battle_scene(context: Context, image) -> bool:
        """体力标志存在才算在出牌场景里，复用流水线原有的模板。"""
        reco = context.run_recognition("ProduceRecognitionHealthFlag", image)
        return bool(reco and reco.hit)

    @staticmethod
    def _detect(context: Context, image) -> list:
        """YOLO 检测（仅检测框模式使用）。"""
        reco = context.run_recognition("ProduceRecognitionCards", image)
        if not reco or not reco.hit:
            return []
        raw = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None) or []
        results = []
        for item in raw:
            box = [int(v) for v in item.box]
            if box[2] < MIN_BOX[0] or box[3] < MIN_BOX[1]:
                continue
            results.append(item)
        return results


def _playability(image, card_left: int, card_top: int, category: str | None) -> tuple[bool | None, float]:
    """按卡名栏左侧空白处的亮度判断可打性。trouble 卡本身是灰的，但始终可打。"""
    height, width = image.shape[0], image.shape[1]
    ox, oy, pw, ph = PLAY_PATCH
    x1, y1 = max(0, card_left + ox), max(0, card_top + oy)
    x2, y2 = min(width, x1 + pw), min(height, y1 + ph)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None, 0.0
    patch = image[y1:y2, x1:x2].astype("float32")
    luminance = float(0.114 * patch[..., 0].mean() + 0.587 * patch[..., 1].mean() + 0.299 * patch[..., 2].mean())
    if category == TROUBLE_CATEGORY:
        return True, luminance
    if luminance >= PLAY_BRIGHT:
        return True, luminance
    if luminance <= PLAY_DARK:
        return False, luminance
    return None, luminance
