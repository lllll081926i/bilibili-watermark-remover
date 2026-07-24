"""固定大小的水印印章（stamp）：大小不变，位置可平移。

注意：页码等「每页都变」的内容若被写进印章/背景，反演会出错。
提取时会尽量只保留稳定的半透明水印，并用 alpha 掩膜限制修改范围。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image


@dataclass(slots=True)
class WatermarkStamp:
    """从黑/白背景图中抠出的水印印章。"""

    black_patch: np.ndarray
    white_patch: np.ndarray
    source_size: tuple[int, int]
    offset: tuple[int, int]
    # True = 确认为水印像素，允许修改；False = 可能是页码/空白，保持原图像素
    mask: np.ndarray | None = None

    @property
    def width(self) -> int:
        return int(self.black_patch.shape[1])

    @property
    def height(self) -> int:
        return int(self.black_patch.shape[0])


def estimate_alpha(black: np.ndarray, white: np.ndarray) -> np.ndarray:
    """alpha ≈ (white_out - black_out) / 255（底色近似 0 与 255）。"""
    return np.clip((white.astype(np.float64) - black.astype(np.float64)) / 255.0, 0.0, 1.0)


def watermark_pixel_mask(
    black: np.ndarray,
    white: np.ndarray,
    *,
    alpha_low: float = 0.04,
    alpha_high: float = 0.96,
) -> np.ndarray:
    """半透明水印像素掩膜（排除近似无水印与近似全遮挡）。

    页码多为不透明深色/浅色字，在纯色页上往往落在 alpha≈0 或 1 的极端，
    或与真正水印的连通域分离；此掩膜用于限制去水印只动水印本体。
    """
    alpha = estimate_alpha(black, white)
    strength = alpha.mean(axis=2) if alpha.ndim == 3 else alpha
    mask = (strength > alpha_low) & (strength < alpha_high)
    # 若黑白差整体很小，再放宽一点
    if mask.mean() < 0.01:
        diff = np.abs(white.astype(np.int16) - black.astype(np.int16)).mean(axis=2)
        mask = (diff > 10) & (diff < 245)
    return mask


def clean_background_pair(
    black: np.ndarray,
    white: np.ndarray,
    *,
    black_level: int | None = None,
    white_level: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """清洗全图背景：非水印像素强制为纯底色，避免页码/噪点参与反演。

    无水印区应满足 black_out=black_in、white_out=white_in，公式退化为 in=out。
    """
    black = black.copy()
    white = white.copy()
    if black_level is None:
        black_level = int(round(float(black[0, 0].mean())))
    if white_level is None:
        white_level = int(round(float(white[0, 0].mean())))

    mask = watermark_pixel_mask(black, white)
    # 轻微扩张，避免切断笔画边缘
    mask = _dilate_mask(mask, iterations=1)

    inv = ~mask
    black[inv] = black_level
    white[inv] = white_level
    return black, white


def _dilate_mask(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    """3x3 最大池化式膨胀，无 scipy 依赖。"""
    out = mask.astype(bool)
    for _ in range(max(0, iterations)):
        padded = np.pad(out, 1, mode="constant", constant_values=False)
        parts = [
            padded[0:-2, 0:-2],
            padded[0:-2, 1:-1],
            padded[0:-2, 2:],
            padded[1:-1, 0:-2],
            padded[1:-1, 1:-1],
            padded[1:-1, 2:],
            padded[2:, 0:-2],
            padded[2:, 1:-1],
            padded[2:, 2:],
        ]
        out = np.logical_or.reduce(parts)
    return out


def detect_watermark_bbox(
    black: np.ndarray,
    white: np.ndarray,
    *,
    pad: int = 2,
) -> tuple[int, int, int, int] | None:
    """根据黑白背景差自动框出水印 (left, top, right, bottom)。"""
    mask = watermark_pixel_mask(black, white)
    if not np.any(mask):
        return None

    # 水印常由多个笔画连通块组成；丢掉远小于主块的噪点/页码残点
    mask = _keep_significant_components(mask)
    if not np.any(mask):
        return None

    ys, xs = np.where(mask)
    left, right = int(xs.min()), int(xs.max())
    top, bottom = int(ys.min()), int(ys.max())
    h, w = black.shape[:2]
    left = max(0, left - pad)
    top = max(0, top - pad)
    right = min(w - 1, right + pad)
    bottom = min(h - 1, bottom + pad)
    if (right - left + 1) < 8 or (bottom - top + 1) < 8:
        return None
    return left, top, right, bottom


def _connected_components(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    """简易 4-连通域，返回每个连通块的坐标列表。"""
    h, w = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    components: list[list[tuple[int, int]]] = []
    for y in range(h):
        for x in range(w):
            if not mask[y, x] or visited[y, x]:
                continue
            stack = [(y, x)]
            visited[y, x] = True
            coords: list[tuple[int, int]] = []
            while stack:
                cy, cx = stack.pop()
                coords.append((cy, cx))
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            components.append(coords)
    return components


def _keep_significant_components(
    mask: np.ndarray,
    *,
    min_ratio: float = 0.15,
    min_abs: int = 40,
) -> np.ndarray:
    """保留相对主块足够大的连通块（水印多字会被拆开，页码小噪点会被丢掉）。"""
    components = _connected_components(mask)
    if not components:
        return np.zeros_like(mask, dtype=bool)
    components.sort(key=len, reverse=True)
    thr = max(min_abs, int(len(components[0]) * min_ratio))
    out = np.zeros_like(mask, dtype=bool)
    for coords in components:
        if len(coords) < thr:
            continue
        for y, x in coords:
            out[y, x] = True
    return out


def extract_stamp(black: np.ndarray, white: np.ndarray) -> WatermarkStamp | None:
    black_c, white_c = clean_background_pair(black, white)
    bbox = detect_watermark_bbox(black_c, white_c)
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    b_patch = black_c[top : bottom + 1, left : right + 1].copy()
    w_patch = white_c[top : bottom + 1, left : right + 1].copy()
    mask = watermark_pixel_mask(b_patch, w_patch)
    mask = _dilate_mask(mask, iterations=1)
    return WatermarkStamp(
        black_patch=b_patch,
        white_patch=w_patch,
        source_size=(black.shape[1], black.shape[0]),
        offset=(left, top),
        mask=mask,
    )


def find_stamp_positions(
    image: np.ndarray,
    stamp: WatermarkStamp,
    *,
    max_positions: int = 1,
    score_threshold: float = 30.0,
) -> list[tuple[int, int]]:
    """在图中定位固定大小印章。

    B 漫水印样式唯一，且只出现在右下角（位置可能有轻微偏移）。
    因此只在右下角 ROI 内搜索，不做全图扫描。
    """
    h, w = image.shape[:2]
    sw, sh = stamp.width, stamp.height
    if sw > w or sh > h:
        return []

    def valid(x: int, y: int) -> bool:
        return 0 <= x <= w - sw and 0 <= y <= h - sh

    src_w, src_h = stamp.source_size
    ox, oy = stamp.offset
    # 比例映射到当前图
    mx = int(ox * w / src_w)
    my = int(oy * h / src_h)
    # 右下角贴边位置
    br_x, br_y = w - sw - 2, h - sh - 2

    # 右下角搜索 ROI：从约 55% 宽、70% 高到贴边（足够覆盖轻微位移）
    roi_left = max(0, min(mx - 80, int(w * 0.55)))
    roi_top = max(0, min(my - 60, int(h * 0.70)))
    roi_right = w - sw
    roi_bottom = h - sh

    candidates: list[tuple[int, int]] = []
    for p in ((mx, my), (ox, oy), (br_x, br_y)):
        if valid(*p):
            candidates.append(p)

    # 锚点邻域（轻微位移）
    for dx in (-64, -32, -16, -8, 0, 8, 16, 32, 64):
        for dy in (-48, -24, -12, -6, 0, 6, 12, 24, 48):
            for ax, ay in ((mx, my), (br_x, br_y)):
                p = (ax + dx, ay + dy)
                if valid(*p) and p[0] >= roi_left and p[1] >= roi_top:
                    candidates.append(p)

    img_g = image.astype(np.float32).mean(axis=2)
    tpl_g = stamp.black_patch.astype(np.float32).mean(axis=2)
    if stamp.mask is not None:
        m = stamp.mask
        tpl_vals = tpl_g[m]
        tpl_mean = float(tpl_vals.mean()) if tpl_vals.size else float(tpl_g.mean())
        tpl_z = np.where(m, tpl_g - tpl_mean, 0.0)
    else:
        tpl_mean = float(tpl_g.mean())
        tpl_z = tpl_g - tpl_mean
        m = None

    def score_at(x: int, y: int) -> float:
        window = img_g[y : y + sh, x : x + sw]
        if m is not None:
            wv = window[m]
            w_mean = float(wv.mean()) if wv.size else float(window.mean())
            wz = np.where(m, window - w_mean, 0.0)
            denom = max(1, int(m.sum()))
            return float(np.abs(wz - tpl_z).sum() / denom)
        wz = window - float(window.mean())
        return float(np.mean(np.abs(wz - tpl_z)))

    scored: list[tuple[float, int, int]] = []
    seen: set[tuple[int, int]] = set()
    for x, y in candidates:
        key = (x // 2, y // 2)
        if key in seen or not valid(x, y):
            continue
        seen.add(key)
        scored.append((score_at(x, y), x, y))

    best_local = min((s[0] for s in scored), default=float("inf"))
    # 仅在右下角 ROI 内粗搜（不做全图）
    if best_local > score_threshold:
        stride = max(3, min(sw, sh) // 8)
        for y in range(roi_top, roi_bottom + 1, stride):
            for x in range(roi_left, roi_right + 1, stride):
                if not valid(x, y):
                    continue
                scored.append((score_at(x, y), x, y))
        scored.sort()
        if scored:
            gx, gy = scored[0][1], scored[0][2]
            for dx in range(-stride, stride + 1):
                for dy in range(-stride, stride + 1):
                    x, y = gx + dx, gy + dy
                    if valid(x, y):
                        scored.append((score_at(x, y), x, y))

    scored.sort()
    picked: list[tuple[int, int]] = []
    for score, x, y in scored:
        if picked and score > score_threshold * 2:
            break
        if any(abs(px - x) < sw // 2 and abs(py - y) < sh // 2 for px, py in picked):
            continue
        picked.append((x, y))
        if len(picked) >= max_positions:
            break
    # 保底：右下角映射位置
    if not picked:
        fallback = (mx, my) if valid(mx, my) else (br_x, br_y)
        if valid(*fallback):
            picked.append(fallback)
    return picked


def apply_stamp_removal(
    image: np.ndarray,
    stamp: WatermarkStamp,
    positions: list[tuple[int, int]] | None = None,
) -> np.ndarray:
    """在定位到的位置做局部去水印；仅修改 mask 内像素，保护页码。"""
    out = image.copy()
    if positions is None:
        positions = find_stamp_positions(image, stamp)

    black_p = stamp.black_patch.astype(np.float64)
    white_p = stamp.white_patch.astype(np.float64)
    black_in = black_p[0, 0]
    denom = (white_p - black_p) / 255.0
    denom = np.where(np.abs(denom) < 1e-6, 1.0, denom)
    mask = stamp.mask
    if mask is None:
        mask = watermark_pixel_mask(stamp.black_patch, stamp.white_patch)
        mask = _dilate_mask(mask, iterations=1)

    sh, sw = stamp.height, stamp.width
    h, w = out.shape[:2]
    for x, y in positions:
        if x < 0 or y < 0 or x + sw > w or y + sh > h:
            continue
        patch = out[y : y + sh, x : x + sw].astype(np.float64)
        restored = (patch - black_p) / denom + black_in
        restored = np.clip(np.rint(restored), 0, 255).astype(np.uint8)
        region = out[y : y + sh, x : x + sw]
        region[mask] = restored[mask]
        out[y : y + sh, x : x + sw] = region
    return out


def build_full_background_from_stamp(
    canvas_w: int,
    canvas_h: int,
    stamp: WatermarkStamp,
    position: tuple[int, int] | None = None,
    *,
    black_level: int = 0,
    white_level: int = 255,
) -> tuple[np.ndarray, np.ndarray]:
    """固定印章贴到任意画布；非水印区保持纯底色。"""
    if position is None:
        src_w, src_h = stamp.source_size
        ox, oy = stamp.offset
        position = (int(ox * canvas_w / src_w), int(oy * canvas_h / src_h))

    sw, sh = stamp.width, stamp.height
    x = max(0, min(position[0], max(0, canvas_w - sw)))
    y = max(0, min(position[1], max(0, canvas_h - sh)))

    black = np.full((canvas_h, canvas_w, 3), black_level, dtype=np.uint8)
    white = np.full((canvas_h, canvas_w, 3), white_level, dtype=np.uint8)
    bh, bw = min(sh, canvas_h - y), min(sw, canvas_w - x)
    if bh > 0 and bw > 0:
        bp = stamp.black_patch[:bh, :bw]
        wp = stamp.white_patch[:bh, :bw]
        if stamp.mask is not None:
            m = stamp.mask[:bh, :bw]
            region_b = black[y : y + bh, x : x + bw]
            region_w = white[y : y + bh, x : x + bw]
            region_b[m] = bp[m]
            region_w[m] = wp[m]
            black[y : y + bh, x : x + bw] = region_b
            white[y : y + bh, x : x + bw] = region_w
        else:
            black[y : y + bh, x : x + bw] = bp
            white[y : y + bh, x : x + bw] = wp
    return black, white


def save_stamp_preview(stamp: WatermarkStamp, path: str) -> None:
    canvas = np.concatenate([stamp.black_patch, stamp.white_patch], axis=1)
    if stamp.mask is not None:
        # 右侧再拼一张 mask 可视化
        m = (stamp.mask.astype(np.uint8) * 255)[:, :, None].repeat(3, axis=2)
        canvas = np.concatenate([canvas, m], axis=1)
    Image.fromarray(canvas, mode="RGB").save(path)


def load_stamp_from_dir(directory: str | Path) -> WatermarkStamp | None:
    """从目录读取 stamp.npz。"""
    npz = Path(directory) / "stamp.npz"
    if not npz.exists():
        return None
    data = np.load(npz)
    mask = data["mask"] if "mask" in data.files else None
    return WatermarkStamp(
        black_patch=data["black_patch"],
        white_patch=data["white_patch"],
        source_size=(int(data["source_size"][0]), int(data["source_size"][1])),
        offset=(int(data["offset"][0]), int(data["offset"][1])),
        mask=mask.astype(bool) if mask is not None else None,
    )
