from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from PIL import Image
from rich.console import Console

from bilibili_watermark_remover.stamp import (
    clean_background_pair,
    extract_stamp,
    save_stamp_preview,
)
from bilibili_watermark_remover.types import RectData
from bilibili_watermark_remover.utils import (
    background_dir,
    collect_size_counts,
    image_size,
    iter_images,
)

console = Console()


def _load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def _safe_size(path: Path) -> tuple[int, int] | None:
    try:
        return image_size(path)
    except OSError:
        return None


def _resize_rgb(arr: np.ndarray, width: int, height: int) -> np.ndarray:
    if arr.shape[1] == width and arr.shape[0] == height:
        return arr
    im = Image.fromarray(arr, mode="RGB")
    return np.asarray(im.resize((width, height), Image.Resampling.BILINEAR), dtype=np.uint8)


def is_background(
    img: np.ndarray,
    rect: RectData,
    *,
    max_channel_diff: int = 12,
    edge_tol: int = 18,
    max_fill_ratio: float = 0.92,
    min_fill_ratio: float = 0.05,
) -> bool:
    """近似纯色底 + 区域内有水印纹理。"""
    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    h, w = img.shape[:2]
    if right >= w or bottom >= h or left > right or top > bottom:
        return False

    color = img[top, left].astype(np.int16)
    r, g, b = int(img[top, left, 0]), int(img[top, left, 1]), int(img[top, left, 2])
    if max(abs(r - g), abs(g - b), abs(r - b)) > max_channel_diff:
        return False

    def edge_ok(pixels: np.ndarray) -> bool:
        return bool(np.all(np.abs(pixels.astype(np.int16) - color) <= edge_tol))

    if not edge_ok(img[top : bottom + 1, left]):
        return False
    if not edge_ok(img[top : bottom + 1, right]):
        return False
    if not edge_ok(img[top, left : right + 1]):
        return False
    if not edge_ok(img[bottom, left : right + 1]):
        return False

    region = img[top : bottom + 1, left : right + 1].astype(np.int16)
    near = np.all(np.abs(region - color) <= edge_tol, axis=-1)
    ratio = float(np.count_nonzero(near)) / near.size
    if ratio > max_fill_ratio or ratio < min_fill_ratio:
        return False
    return True


def extract_background(img: np.ndarray, rect: RectData) -> np.ndarray:
    out = img.copy()
    color = img[rect.top, rect.left]
    mask = np.ones(out.shape[:2], dtype=bool)
    mask[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = False
    out[mask] = color
    return out


def _page_mean(img: np.ndarray) -> float:
    return float(img.mean())


def _collect_exact_size(
    manga_dir: Path,
    width: int,
    height: int,
    *,
    max_depth: int | None,
) -> list[Path]:
    """只收集尺寸完全相同的图片（按你的要求：按相同尺寸统计/处理）。"""
    paths: list[Path] = []
    for p in iter_images(manga_dir, max_depth=max_depth):
        sz = _safe_size(p)
        if sz == (width, height):
            paths.append(p)
    return paths


def _median_stack(images: list[np.ndarray]) -> np.ndarray:
    """多页中位数：固定水印保留，变化页码被压掉。"""
    if len(images) == 1:
        return images[0]
    arr = np.stack(images, axis=0)
    return np.median(arr, axis=0).astype(np.uint8)


def generate_by_pure_pages(
    paths: list[Path],
    width: int,
    height: int,
    rect: RectData,
    *,
    workers: int = 4,
    max_samples: int = 300,
) -> tuple[np.ndarray, np.ndarray] | None:
    """从近似纯色页提取背景。

    不只取最黑/最白各 1 张，而是：
    - 暗页组 / 亮页组各自做中位数合成
    → 水印固定保留，页码每页不同会被中位数抹平
    """
    candidates = paths[:max_samples]
    backgrounds: list[np.ndarray] = []

    def try_one(path: Path) -> np.ndarray | None:
        try:
            img = _load_rgb(path)
        except OSError:
            return None
        if img.shape[1] != width or img.shape[0] != height:
            return None
        if not is_background(img, rect):
            return None
        return extract_background(img, rect)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for fut in as_completed([pool.submit(try_one, p) for p in candidates]):
            bg = fut.result()
            if bg is not None:
                backgrounds.append(bg)

    if len(backgrounds) < 2:
        return None

    backgrounds.sort(key=lambda a: float(a.mean()))
    levels = [float(a.mean()) for a in backgrounds]
    if levels[-1] - levels[0] <= 40:
        return None

    # 按亮度分暗/亮两组（中间过渡页丢弃）
    mid = (levels[0] + levels[-1]) / 2
    darks = [bg for bg, lv in zip(backgrounds, levels, strict=False) if lv <= mid - 15]
    brights = [bg for bg, lv in zip(backgrounds, levels, strict=False) if lv >= mid + 15]
    if not darks:
        darks = backgrounds[: max(1, len(backgrounds) // 3)]
    if not brights:
        brights = backgrounds[-max(1, len(backgrounds) // 3) :]

    black = _median_stack(darks)
    white = _median_stack(brights)
    if float(white.mean()) - float(black.mean()) <= 40:
        return None
    return clean_background_pair(black, white)


def generate_by_statistics(
    paths: list[Path],
    width: int,
    height: int,
    rect: RectData,
    *,
    workers: int = 4,
    max_samples: int = 80,
    min_samples: int = 3,
) -> tuple[np.ndarray, np.ndarray] | None:
    """无纯色页时：多样本在水印区 min/max，区域外用最暗/最亮页。"""
    if len(paths) < min_samples:
        return None

    scored: list[tuple[float, Path]] = []
    probe = paths[: min(len(paths), max_samples * 2)]

    def score(path: Path) -> tuple[float, Path] | None:
        try:
            img = _load_rgb(path)
        except OSError:
            return None
        if img.shape[1] != width or img.shape[0] != height:
            return None
        return _page_mean(img), path

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for fut in as_completed([pool.submit(score, p) for p in probe]):
            r = fut.result()
            if r is not None:
                scored.append(r)
    if len(scored) < 3:
        return None

    scored.sort(key=lambda x: x[0])
    n = min(max_samples, len(scored))
    pick = set()
    for i in range(min(n // 3, len(scored))):
        pick.add(i)
        pick.add(len(scored) - 1 - i)
    step = max(1, len(scored) // max(1, n))
    for i in range(0, len(scored), step):
        pick.add(i)
        if len(pick) >= n:
            break

    stack: list[np.ndarray] = []
    for i in sorted(pick)[:n]:
        try:
            stack.append(_load_rgb(scored[i][1]))
        except OSError:
            continue
    if len(stack) < 3:
        return None

    arr = np.stack(stack, axis=0)
    rect = rect.clamp(width, height)

    outside_means: list[tuple[float, int]] = []
    for i, im in enumerate(stack):
        mask = np.ones(im.shape[:2], dtype=bool)
        mask[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = False
        outside_means.append((float(im[mask].mean()), i))
    outside_means.sort()
    if outside_means[-1][0] - outside_means[0][0] < 30:
        return None

    dark_page = stack[outside_means[0][1]]
    bright_page = stack[outside_means[-1][1]]
    black = dark_page.copy()
    white = bright_page.copy()
    region = arr[:, rect.top : rect.bottom + 1, rect.left : rect.right + 1, :]
    black[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = region.min(axis=0)
    white[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = region.max(axis=0)

    if float(black[0, 0].mean()) > float(white[0, 0].mean()):
        black, white = white, black

    br = black[rect.top : rect.bottom + 1, rect.left : rect.right + 1].astype(np.int16)
    wr = white[rect.top : rect.bottom + 1, rect.left : rect.right + 1].astype(np.int16)
    if float(np.mean(wr - br)) < 5:
        return None
    return clean_background_pair(black, white)


def generate_by_single_and_estimate(
    paths: list[Path],
    width: int,
    height: int,
    rect: RectData,
    *,
    workers: int = 4,
) -> tuple[np.ndarray, np.ndarray] | None:
    pure: list[np.ndarray] = []

    def try_one(path: Path) -> np.ndarray | None:
        try:
            img = _load_rgb(path)
        except OSError:
            return None
        if img.shape[1] != width or img.shape[0] != height:
            return None
        if not is_background(img, rect):
            return None
        return extract_background(img, rect)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for fut in as_completed([pool.submit(try_one, p) for p in paths[:150]]):
            bg = fut.result()
            if bg is not None:
                pure.append(bg)
    if not pure:
        return None

    pure.sort(key=lambda a: float(a.mean()))
    if len(pure) >= 2 and float(pure[-1].mean()) - float(pure[0].mean()) > 40:
        # 多样本时用中位数压页码
        mid = (float(pure[0].mean()) + float(pure[-1].mean())) / 2
        darks = [p for p in pure if float(p.mean()) <= mid - 10] or pure[:1]
        brights = [p for p in pure if float(p.mean()) >= mid + 10] or pure[-1:]
        return clean_background_pair(_median_stack(darks), _median_stack(brights))

    known = pure[0]
    known_level = float(known.mean())
    stats = generate_by_statistics(paths, width, height, rect, workers=workers)
    if stats is not None:
        s_black, s_white = stats
        if known_level < 128:
            return clean_background_pair(known, s_white)
        return clean_background_pair(s_black, known)

    rect = rect.clamp(width, height)
    other = known.copy()
    region = known[rect.top : rect.bottom + 1, rect.left : rect.right + 1].astype(np.int16)
    if known_level < 128:
        other[:] = 255
        inv = 255 - region
        other[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = np.clip(
            np.maximum(region, inv), 0, 255
        ).astype(np.uint8)
        return clean_background_pair(known, other)
    other[:] = 0
    inv = 255 - region
    other[rect.top : rect.bottom + 1, rect.left : rect.right + 1] = np.clip(
        np.minimum(region, inv), 0, 255
    ).astype(np.uint8)
    return clean_background_pair(other, known)


def _save_pair(
    out_dir: Path,
    black: np.ndarray,
    white: np.ndarray,
    method: str,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    # 非水印像素强制纯底色，避免页码进入反演
    black, white = clean_background_pair(black, white)
    black_path = out_dir / "black.png"
    white_path = out_dir / "white.png"
    Image.fromarray(black, mode="RGB").save(black_path)
    Image.fromarray(white, mode="RGB").save(white_path)
    (out_dir / "method.txt").write_text(method, encoding="utf-8")

    stamp = extract_stamp(black, white)
    if stamp is not None:
        payload = {
            "black_patch": stamp.black_patch,
            "white_patch": stamp.white_patch,
            "source_size": np.array(stamp.source_size, dtype=np.int32),
            "offset": np.array(stamp.offset, dtype=np.int32),
        }
        if stamp.mask is not None:
            payload["mask"] = stamp.mask.astype(np.uint8)
        np.savez_compressed(out_dir / "stamp.npz", **payload)
        save_stamp_preview(stamp, str(out_dir / "stamp_preview.png"))
        mask_ratio = float(stamp.mask.mean()) if stamp.mask is not None else 0.0
        (out_dir / "stamp.txt").write_text(
            f"size={stamp.width}x{stamp.height}\n"
            f"offset={stamp.offset[0]},{stamp.offset[1]}\n"
            f"source={stamp.source_size[0]}x{stamp.source_size[1]}\n"
            f"mask_ratio={mask_ratio:.3f}\n",
            encoding="utf-8",
        )
        console.print(
            f"  [dim]印章[/dim] {stamp.width}x{stamp.height} @ {stamp.offset}"
            f"（mask={mask_ratio:.0%}，保护页码）"
        )
    return black_path, white_path


def has_cached_background(output_base: Path, manga_dir: Path, width: int, height: int) -> bool:
    """是否已有可复用的 black/white 背景缓存。"""
    out_dir = background_dir(output_base, manga_dir, width, height)
    return (out_dir / "black.png").exists() and (out_dir / "white.png").exists()


def generate_background(
    manga_dir: Path,
    width: int,
    height: int,
    *,
    output_base: Path,
    rect: RectData | None = None,
    max_depth: int | None = 2,
    workers: int = 4,
    force: bool = False,
) -> tuple[Path, Path, str]:
    """为「尺寸完全相同」的一组图生成 black/white，并提取固定大小印章。

    force=False 时若缓存已存在则直接复用。
    """
    manga_dir = manga_dir.resolve()
    rect = (rect or RectData.default_for_size(width, height)).clamp(width, height)
    out_dir = background_dir(output_base, manga_dir, width, height)
    black_path = out_dir / "black.png"
    white_path = out_dir / "white.png"

    if not force and black_path.exists() and white_path.exists():
        method = "cache"
        method_file = out_dir / "method.txt"
        if method_file.exists():
            method = f"cache({method_file.read_text(encoding='utf-8').strip()})"
        # 缓存缺 stamp 时补生成
        if not (out_dir / "stamp.npz").exists():
            try:
                stamp = extract_stamp(_load_rgb(black_path), _load_rgb(white_path))
                if stamp is not None:
                    _save_pair(out_dir, _load_rgb(black_path), _load_rgb(white_path), method)
            except OSError:
                pass
        return black_path, white_path, method

    paths = _collect_exact_size(manga_dir, width, height, max_depth=max_depth)
    if not paths:
        raise FileNotFoundError(f"找不到尺寸为 ({width}x{height}) 的图片")

    pair = generate_by_pure_pages(paths, width, height, rect, workers=workers)
    method = "pure-pages"
    if pair is None:
        pair = generate_by_statistics(paths, width, height, rect, workers=workers)
        method = "statistics"
    if pair is None:
        pair = generate_by_single_and_estimate(paths, width, height, rect, workers=workers)
        method = "single+estimate"
    if pair is None:
        raise FileNotFoundError(
            f"无法为 ({width}x{height}) 生成背景（{len(paths)} 张同尺寸图均失败）"
        )

    black, white = pair
    black_path, white_path = _save_pair(out_dir, black, white, method)
    return black_path, white_path, method


def generate_all_backgrounds(
    manga_dir: Path,
    *,
    output_base: Path,
    max_depth: int | None = 2,
    workers: int = 4,
    min_count: int = 1,
    force: bool = False,
) -> list[tuple[int, int, Path, Path, str]]:
    """按「尺寸完全相同」分组统计，每组各生成一套背景。

    默认复用已有 背景水印图 缓存；force=True 强制重生成。
    水印印章大小固定：主尺寸 stamp 可补全其它尺寸。
    """
    from bilibili_watermark_remover.stamp import (
        build_full_background_from_stamp,
        extract_stamp,
        load_stamp_from_dir,
    )

    results: list[tuple[int, int, Path, Path, str]] = []
    sizes = collect_size_counts(manga_dir, max_depth=max_depth)
    if not sizes:
        return results

    failed: list[tuple[int, int, int]] = []
    for width, height, count in sizes:
        if count < min_count:
            continue
        cached = has_cached_background(output_base, manga_dir, width, height)
        label = "复用缓存" if (cached and not force) else "生成背景"
        console.print(
            f"[cyan]{label}[/cyan] {width}x{height} — 同尺寸 [bold]{count}[/bold] 张"
        )
        try:
            black, white, method = generate_background(
                manga_dir,
                width,
                height,
                output_base=output_base,
                max_depth=max_depth,
                workers=workers,
                force=force,
            )
            console.print(f"  [green]成功[/green] method={method}")
            results.append((width, height, black, white, method))
        except FileNotFoundError as e:
            console.print(f"  [yellow]待印章补全[/yellow] {e}")
            failed.append((width, height, count))

    if not failed:
        return results

    stamps = []
    for width, height, black, white, _method in results:
        out_dir = black.parent
        stamp = load_stamp_from_dir(out_dir)
        if stamp is None:
            stamp = extract_stamp(_load_rgb(black), _load_rgb(white))
        if stamp is not None:
            stamps.append((width * height, stamp))
    if not stamps:
        console.print("[yellow]无可用印章，无法补全失败尺寸[/yellow]")
        return results

    stamps.sort(key=lambda x: -x[0])
    primary = stamps[0][1]
    console.print(
        f"[cyan]用固定印章[/cyan] {primary.width}x{primary.height} "
        f"补全 {len(failed)} 个尺寸（右下角贴图，大小不变）"
    )
    for width, height, count in failed:
        out_dir = background_dir(output_base, manga_dir, width, height)
        if not force and has_cached_background(output_base, manga_dir, width, height):
            bp, wp = out_dir / "black.png", out_dir / "white.png"
            console.print(f"  [dim]复用[/dim] {width}x{height} ×{count}")
            results.append((width, height, bp, wp, "cache"))
            continue
        black, white = build_full_background_from_stamp(width, height, primary)
        black_path, white_path = _save_pair(out_dir, black, white, "stamp-placed")
        console.print(f"  [green]补全[/green] {width}x{height} ×{count}")
        results.append((width, height, black_path, white_path, "stamp-placed"))

    return results
