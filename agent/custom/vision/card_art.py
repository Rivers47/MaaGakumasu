"""手牌卡面识别。

参考图是技能卡原画（256x256，只有插图，不含边框、费用与卡名）。屏上几何实测（720x1280、DMM/模拟器）：
手牌卡框约 189x250，插图窗口 166x166，取插图左缘 57x166 这一段做相关——右边会被下一张卡盖住。
把原画按同一块区域裁好，再缩到 28x74 做灰度归一化相关：
  1. 全库一次矩阵乘法，2000 张量级约 10ms；
  2. 灰度去均值、单位化后对亮度 / 对比度不敏感，被压暗的不可打出卡同样认得出。
不同偶像的原画只是同一张卡的皮肤，比较时按 base id 合并，先算「同一张卡的最高分」，再看与其它卡的余量。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

PLATFORM_WIDTH = 720
QUERY_SIZE = (28, 74)  # 相关计算用的缩略尺寸

# 屏上取景 = 标准卡框内的固定比例（实测：框 189x250 → (x+34, y+37, 57, 166)，三张卡 0.92 分、余量 0.24+）
BOX_SLIVER = (53 / 189, 20 / 250, 57 / 189, 166 / 250)
# 标准卡框的宽高比（卡框宽度 / 高度），用于把被裁窄或被光晕撑大的检测框还原
CARD_ASPECT = 187 / 250

# 手牌布局：手牌张数 → 每张卡的中心 x（与 KAA / hiro 实测一致，三张卡实机核对误差 ≤1.5px）
HAND_CENTERS = {
    1: (361,),
    2: (252, 469),
    3: (144, 361, 577),
    4: (114, 278, 443, 607),
    5: (114, 237, 361, 484, 608),
}
CARD_WIDTH = 187
HAND_TOP = 883  # 卡框上沿（720x1280 基准，各手牌张数一致）
# 实机与上游布局表的整体偏移（720x1280 测得：三张卡中心 142.5/359.5/575.5，表为 144/361/577）
HAND_CENTER_SHIFT = -1.5
SLIVER_OFFSET = (53, 20)  # 卡框左上角 → 取景左上角（随 SRC_BOX 一起重新标定）
SLIVER_SIZE = (57, 166)
# 推荐光晕会把检测框每边撑大约 12px（实机：187x250 → 212x274）
GLOW_HALO = 12

# 原画里与屏上那一段对应的裁剪框 (x1, y1, x2, y2)；与 BOX_SLIVER 一起实测标定
SRC_ART_SIZE = 256
_SRC_W = 86
_SRC_H = 225
# 取景窗口按"三选一取卡页"重新标定：右移 25、上移 21 原画像素（= 屏上 +12/-10 @0.47 缩放），
# 这样能避开卡面上的类型/费用角标，同一帧相关度 0.50/0.83/0.56 → 0.90/0.91/0.93。
SRC_BOX = (67, 10, 153, 235)

DEFAULT_INDEX_DIR = Path("config/card_art")
INDEX_NPZ = "index.npz"
INDEX_META = "index.json"

DEFAULT_MIN_SCORE = 0.55  # 低于此分不认
DEFAULT_MARGIN = 0.03  # 与其它卡的最高分差不到此值不认
CONSENSUS = 3  # 前五里有这么多张是同一张卡的不同皮肤时，可放宽分数要求

TROUBLE_CATEGORY = "ProduceCardCategory_Trouble"

REASON_OK = "ok"
REASON_NO_INDEX = "no_index"
REASON_LOW_SCORE = "low_score"
REASON_LOW_MARGIN = "low_margin"

_VARIANT_SUFFIX = re.compile(r"-[a-z]{4}$")


def base_asset(asset_id: str) -> str:
    """去掉角色专属皮肤后缀（-hmsz 等），同一张卡的不同插画归到一起。"""
    return _VARIANT_SUFFIX.sub("", asset_id)


def _normalized(array: np.ndarray) -> np.ndarray:
    vector = np.asarray(array, dtype=np.float32).ravel()
    vector = vector - vector.mean()
    return (vector / (float(np.linalg.norm(vector)) + 1e-6)).astype(np.float32)


def _gray(rgb: np.ndarray) -> np.ndarray:
    """RGB（或灰度）ndarray → float32 灰度图。"""
    array = np.asarray(rgb)
    if array.ndim == 2:
        return array.astype(np.float32)
    r, g, b = array[..., 0], array[..., 1], array[..., 2]
    return (0.299 * r + 0.587 * g + 0.114 * b).astype(np.float32)


def _resize_area(gray: np.ndarray, width: int, height: int) -> np.ndarray:
    """盒式平均缩放（积分图实现）。

    运行链不依赖 Pillow，也没有 OpenCV，所以缩放自己算；索引构建与运行共用这一个实现，
    避免两边采样方式不同带来系统性分数差。
    """
    src_h, src_w = gray.shape
    if (src_w, src_h) == (width, height):
        return gray.astype(np.float32)
    integral = np.zeros((src_h + 1, src_w + 1), dtype=np.float64)
    integral[1:, 1:] = np.cumsum(np.cumsum(gray, axis=0), axis=1)
    xs = np.linspace(0, src_w, width + 1)
    ys = np.linspace(0, src_h, height + 1)
    x0, x1 = np.floor(xs[:-1]).astype(np.int64), np.ceil(xs[1:]).astype(np.int64)
    y0, y1 = np.floor(ys[:-1]).astype(np.int64), np.ceil(ys[1:]).astype(np.int64)
    sums = integral[y1][:, x1] - integral[y0][:, x1] - integral[y1][:, x0] + integral[y0][:, x0]
    counts = np.maximum((y1 - y0)[:, None] * (x1 - x0)[None, :], 1)
    return (sums / counts).astype(np.float32)


def normalized_vector(image: np.ndarray) -> np.ndarray:
    """任意 RGB / 灰度图 → 相关向量（缩到 QUERY_SIZE、灰度、去均值、单位化）。"""
    return _normalized(_resize_area(_gray(image), *QUERY_SIZE))


def art_vector(rgb: np.ndarray) -> np.ndarray:
    """原画（RGB ndarray，任意尺寸按 256 基准换算）→ 相关向量（索引构建用）。"""
    array = np.asarray(rgb)
    height, width = array.shape[0], array.shape[1]
    sx, sy = width / SRC_ART_SIZE, height / SRC_ART_SIZE
    x1, y1 = int(round(SRC_BOX[0] * sx)), int(round(SRC_BOX[1] * sy))
    x2, y2 = int(round(SRC_BOX[2] * sx)), int(round(SRC_BOX[3] * sy))
    return normalized_vector(array[y1:y2, x1:x2])


def screen_like_vector(rgb: np.ndarray) -> np.ndarray:
    """离线自检用：把原画裁块缩到屏上可见尺寸，再走一遍运行路径。"""
    array = np.asarray(rgb)
    height, width = array.shape[0], array.shape[1]
    sx, sy = width / SRC_ART_SIZE, height / SRC_ART_SIZE
    x1, y1 = int(round(SRC_BOX[0] * sx)), int(round(SRC_BOX[1] * sy))
    x2, y2 = int(round(SRC_BOX[2] * sx)), int(round(SRC_BOX[3] * sy))
    window = _resize_area(_gray(array[y1:y2, x1:x2]), 57, 166)
    return normalized_vector(window)


def crop_vector(frame: np.ndarray, box: Sequence[int]) -> np.ndarray:
    """截图（BGR ndarray）+ 手牌卡面左侧可见区域 (x, y, w, h) → 相关向量。"""
    height, width = frame.shape[0], frame.shape[1]
    x, y, w, h = (int(v) for v in box)
    x1, y1 = max(0, x), max(0, y)
    x2, y2 = min(width, x + w), min(height, y + h)
    if x2 - x1 < 2 or y2 - y1 < 2:
        return np.zeros(QUERY_SIZE[0] * QUERY_SIZE[1], dtype=np.float32)
    crop = frame[y1:y2, x1:x2]
    if crop.ndim == 3 and crop.shape[2] >= 3:
        crop = crop[:, :, 2::-1]  # BGR → RGB
    return normalized_vector(crop)


@dataclass(frozen=True)
class Candidate:
    asset_id: str
    base_id: str
    score: float


@dataclass(frozen=True)
class Identify:
    reason: str
    asset_id: str | None
    base_id: str | None
    name: str | None
    score: float
    margin: float
    consensus: int
    candidates: tuple[Candidate, ...]
    category: str | None = None

    @property
    def is_trouble(self) -> bool:
        return self.category == TROUBLE_CATEGORY

    @property
    def ok(self) -> bool:
        return self.reason == REASON_OK

    def describe_top(self, count: int = 3) -> str:
        """前几个候选，日志用。"""
        return " ".join(f"{c.asset_id}={c.score:.3f}" for c in self.candidates[:count])


class CardArtIndex:
    """卡面库：index.npz 存向量矩阵，index.json 存 key / 别名 / 名称 / 版本。"""

    def __init__(self, index_dir: Path | str | None = None):
        self.dir = Path(index_dir) if index_dir else DEFAULT_INDEX_DIR
        self.npz_path = self.dir / INDEX_NPZ
        self.meta_path = self.dir / INDEX_META
        self.keys: list[str] = []
        self.matrix: np.ndarray | None = None
        self.names: dict[str, str] = {}
        self.categories: dict[str, str] = {}
        self.version: str = ""
        self.error: str | None = None
        self._loaded = False

    def load(self) -> bool:
        if self._loaded:
            return self.error is None
        self._loaded = True
        try:
            data = np.load(self.npz_path, allow_pickle=False)
            self.keys = [str(k) for k in data["keys"]]
            self.matrix = np.asarray(data["matrix"], dtype=np.float32)
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            self.names = meta.get("names", {})
            self.categories = meta.get("categories", {})
            self.version = str(meta.get("version", ""))
            if self.matrix.shape[0] != len(self.keys):
                raise ValueError(f"索引损坏：{self.matrix.shape[0]} 行 vs {len(self.keys)} 个 key")
        except FileNotFoundError:
            self.error = f"卡面索引不存在：{self.npz_path}"
            self.matrix = None
        except Exception as exc:  # noqa: BLE001 - 索引坏了也不该让任务挂掉
            self.error = f"卡面索引读取失败：{exc}"
            self.matrix = None
        return self.error is None

    @property
    def available(self) -> bool:
        return self.load()

    @property
    def size(self) -> int:
        return len(self.keys)

    def match(self, vector: np.ndarray, k: int = 5) -> list[Candidate]:
        if not self.load() or self.matrix is None or not self.keys:
            return []
        scores = self.matrix @ vector
        k = max(1, min(k, scores.shape[0]))
        top = np.argpartition(-scores, k - 1)[:k]
        top = top[np.argsort(-scores[top])]
        out = []
        for i in top:
            asset_id = self.keys[int(i)]
            out.append(Candidate(asset_id=asset_id, base_id=base_asset(asset_id), score=float(scores[int(i)])))
        return out

    def identify(
        self,
        vector: np.ndarray,
        *,
        min_score: float = DEFAULT_MIN_SCORE,
        min_margin: float = DEFAULT_MARGIN,
    ) -> Identify:
        candidates = tuple(self.match(vector))
        if not self.available:
            return Identify(REASON_NO_INDEX, None, None, None, 0.0, 0.0, 0, candidates)
        if not candidates:
            return Identify(REASON_LOW_SCORE, None, None, None, 0.0, 0.0, 0, candidates)

        # 同一张卡的不同皮肤合并，只保留最高分
        best_per_base: dict[str, Candidate] = {}
        for cand in candidates:
            current = best_per_base.get(cand.base_id)
            if current is None or cand.score > current.score:
                best_per_base[cand.base_id] = cand
        ranked = sorted(best_per_base.values(), key=lambda c: -c.score)

        best = ranked[0]
        margin = 1.0 if len(ranked) < 2 else best.score - ranked[1].score
        consensus = sum(1 for c in candidates if c.base_id == best.base_id)
        name = self.names.get(best.asset_id) or self.names.get(best.base_id)
        category = self.categories.get(best.asset_id) or self.categories.get(best.base_id)

        if best.score < min_score and consensus < CONSENSUS:
            reason = REASON_LOW_SCORE
        elif margin < min_margin:
            reason = REASON_LOW_MARGIN
        else:
            reason = REASON_OK

        if reason == REASON_OK:
            return Identify(
                reason, best.asset_id, best.base_id, name, best.score, margin, consensus, candidates, category
            )
        return Identify(reason, None, None, None, best.score, margin, consensus, candidates, category)


_INDEX_CACHE: dict[str, CardArtIndex] = {}


def index_dir(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("CARD_ART_INDEX_DIR")
    return Path(env) if env else DEFAULT_INDEX_DIR


def art_files(asset: str | None, directory: str | Path | None = None) -> Path | None:
    """资产 id → 原画文件路径。原画目录里同一张卡有多份偶像皮肤，文件名带 `-xxxx` 后缀。"""
    if not asset:
        return None
    root = index_dir(directory) / "skill_cards"
    direct = root / f"{asset}.png"
    if direct.exists():
        return direct
    for variant in sorted(root.glob(f"{asset}-*.png")):
        return variant
    return None


def get_index(explicit: str | Path | None = None) -> CardArtIndex:
    """按目录缓存一个索引实例；首次调用时才真正读盘。"""
    key = str(index_dir(explicit).resolve())
    index = _INDEX_CACHE.get(key)
    if index is None:
        index = CardArtIndex(key)
        _INDEX_CACHE[key] = index
    return index


def canonical_box(box: Sequence[float], canon_height: float | None = None) -> tuple[float, float, float, float]:
    """把检测框还原成标准卡框。

    两种偏差都要处理：
      * 推荐牌的光晕会被 YOLO 一起框进去（约每边 12px），按中心还原；
      * 4~5 张手牌时右侧被下一张卡裁窄，横向仍按标准宽度取景（左缘不变）。
    """
    x, y, w, h = (float(v) for v in box)
    height = float(canon_height or max(h - 2 * GLOW_HALO, 1.0))
    width = height * CARD_ASPECT
    if h > height * 1.02:  # 被光晕撑大：中心不动，缩回标准尺寸
        return x + w / 2.0 - width / 2.0, y + h / 2.0 - height / 2.0, width, height
    return x, y, width, height


def slots_for_hand(count: int, top: int = HAND_TOP) -> list[tuple[int, int, int, int]]:
    """按手牌张数给出每张卡的取景矩形（不依赖检测框）。"""
    centers = HAND_CENTERS.get(int(count))
    if not centers:
        return []
    left_offset = CARD_WIDTH / 2.0 - SLIVER_OFFSET[0]
    return [
        (int(round(cx + HAND_CENTER_SHIFT - left_offset)), int(top + SLIVER_OFFSET[1]), SLIVER_SIZE[0], SLIVER_SIZE[1])
        for cx in centers
    ]


def sliver_from_box(
    box: Sequence[float], canon_height: float | None = None
) -> tuple[int, int, int, int]:
    """检测框（图像像素）→ 屏上取景矩形 (x, y, w, h)。比例来自实测，见 BOX_SLIVER。"""
    x, y, w, h = canonical_box(box, canon_height)
    fx, fy, fw, fh = BOX_SLIVER
    return (
        int(round(x + fx * w)),
        int(round(y + fy * h)),
        max(2, int(round(fw * w))),
        max(2, int(round(fh * h))),
    )
