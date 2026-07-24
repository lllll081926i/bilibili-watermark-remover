from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image
from rich.console import Console
from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn

from bilibili_watermark_remover.stamp import (
    WatermarkStamp,
    apply_stamp_removal,
    clean_background_pair,
    extract_stamp,
    find_stamp_positions,
    watermark_pixel_mask,
)
from bilibili_watermark_remover.types import ImageFormat
from bilibili_watermark_remover.utils import ensure_parent, iter_images

console = Console()


@dataclass(slots=True)
class PageResult:
    src: str
    out: str
    status: str  # ok | review | copy | fail
    mode: str = ""
    residual: float = 0.0
    reason: str = ""


@dataclass
class BatchReport:
    total: int = 0
    ok: int = 0
    review: int = 0
    copy: int = 0
    fail: int = 0
    pages: list[PageResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "ok": self.ok,
            "review": self.review,
            "copy": self.copy,
            "fail": self.fail,
            "pages": [asdict(p) for p in self.pages],
        }


def remove_image_watermark(
    img: np.ndarray,
    black: np.ndarray,
    white: np.ndarray,
) -> np.ndarray:
    """全图公式去水印；仅修改水印像素，页码等非水印区保持原图。"""
    if img.shape != black.shape or img.shape != white.shape:
        raise ValueError(f"尺寸不一致: img={img.shape}, black={black.shape}, white={white.shape}")

    black, white = clean_background_pair(black, white)
    mask = watermark_pixel_mask(black, white)

    img_f = img.astype(np.float64)
    black_f = black.astype(np.float64)
    white_f = white.astype(np.float64)
    black_in = black_f[0, 0]
    denom = (white_f - black_f) / 255.0
    denom = np.where(np.abs(denom) < 1e-6, 1.0, denom)
    restored = np.clip(np.rint((img_f - black_f) / denom + black_in), 0, 255).astype(np.uint8)

    out = img.copy()
    if np.any(mask):
        out[mask] = restored[mask]
    else:
        out = restored
    return out


def residual_score(
    original: np.ndarray,
    restored: np.ndarray,
    black: np.ndarray,
    white: np.ndarray,
) -> float:
    """正向一致性残差（越低越好）。

    去水印公式的逆：out ≈ black + (in - black_in) * ((white-black)/255)
    若 restored 正确，用它重叠加应逼近 original。
    """
    black_c, white_c = clean_background_pair(black, white)
    mask = watermark_pixel_mask(black_c, white_c)
    if not np.any(mask):
        return 0.0

    black_f = black_c.astype(np.float64)
    white_f = white_c.astype(np.float64)
    alpha = (white_f - black_f) / 255.0
    alpha = np.where(np.abs(alpha) < 1e-6, 1.0, alpha)
    black_in = black_f[0, 0]
    expected = black_f + (restored.astype(np.float64) - black_in) * alpha
    expected = np.clip(expected, 0, 255)
    err = np.abs(original.astype(np.float64) - expected)[mask]
    return float(err.mean())


def residual_score_stamp(
    original: np.ndarray,
    restored: np.ndarray,
    stamp: WatermarkStamp,
    position: tuple[int, int],
) -> float:
    """局部印章：用同样正向模型在 patch 上算一致性残差。"""
    x, y = position
    sh, sw = stamp.height, stamp.width
    h, w = restored.shape[:2]
    if x < 0 or y < 0 or x + sw > w or y + sh > h:
        return 999.0
    mask = stamp.mask
    if mask is None:
        mask = watermark_pixel_mask(stamp.black_patch, stamp.white_patch)
    if not np.any(mask):
        return 0.0

    before = original[y : y + sh, x : x + sw]
    after = restored[y : y + sh, x : x + sw]
    black_f = stamp.black_patch.astype(np.float64)
    white_f = stamp.white_patch.astype(np.float64)
    alpha = (white_f - black_f) / 255.0
    alpha = np.where(np.abs(alpha) < 1e-6, 1.0, alpha)
    black_in = black_f[0, 0]
    expected = black_f + (after.astype(np.float64) - black_in) * alpha
    expected = np.clip(expected, 0, 255)
    err = np.abs(before.astype(np.float64) - expected)[mask]
    return float(err.mean())


def _load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def _is_grey(arr: np.ndarray) -> bool:
    return bool(np.all(arr[:, :, 0] == arr[:, :, 1]) and np.all(arr[:, :, 1] == arr[:, :, 2]))


def save_image(
    arr: np.ndarray,
    path: Path,
    fmt: ImageFormat,
    *,
    optimize: bool = True,
    jpeg_quality: int = 95,
) -> Path:
    ensure_parent(path)
    if fmt is ImageFormat.JPEG:
        out = path.with_suffix(".jpg")
        if optimize and _is_grey(arr):
            Image.fromarray(arr[:, :, 0], mode="L").save(out, format="JPEG", quality=jpeg_quality)
        else:
            Image.fromarray(arr, mode="RGB").save(out, format="JPEG", quality=jpeg_quality)
        return out

    out = path.with_suffix(".png")
    if optimize and _is_grey(arr):
        Image.fromarray(arr[:, :, 0], mode="L").save(out, format="PNG", optimize=True)
    else:
        Image.fromarray(arr, mode="RGB").save(out, format="PNG", optimize=True)
    return out


def load_stamp(path: Path) -> WatermarkStamp | None:
    npz = path if path.suffix == ".npz" else path / "stamp.npz"
    if not npz.exists():
        if path.name != "stamp.npz" or not path.exists():
            return None
        npz = path
    data = np.load(npz)
    mask = data["mask"] if "mask" in data.files else None
    return WatermarkStamp(
        black_patch=data["black_patch"],
        white_patch=data["white_patch"],
        source_size=(int(data["source_size"][0]), int(data["source_size"][1])),
        offset=(int(data["offset"][0]), int(data["offset"][1])),
        mask=mask.astype(bool) if mask is not None else None,
    )


def discover_background_pairs(background_root: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    if not background_root.exists():
        return pairs
    for black in background_root.rglob("black.png"):
        white = black.with_name("white.png")
        if white.exists():
            pairs.append((black, white))
    return pairs


def load_background_pairs(
    pairs: list[tuple[Path, Path]],
) -> dict[tuple[int, int], tuple[np.ndarray, np.ndarray]]:
    result: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
    for black_path, white_path in pairs:
        black = _load_rgb(black_path)
        white = _load_rgb(white_path)
        if black.shape != white.shape:
            raise ValueError(
                f"黑白背景尺寸不一致: {black_path} {black.shape} vs {white_path} {white.shape}"
            )
        h, w = black.shape[:2]
        result[(w, h)] = (black, white)
    return result


def load_stamps_from_pairs(pairs: list[tuple[Path, Path]]) -> list[WatermarkStamp]:
    """从背景目录加载印章；优先 stamp.npz，否则从 black/white 现抠。"""
    stamps: list[WatermarkStamp] = []
    seen_sizes: set[tuple[int, int]] = set()
    for black_path, white_path in pairs:
        stamp = load_stamp(black_path.parent)
        if stamp is None:
            black = _load_rgb(black_path)
            white = _load_rgb(white_path)
            stamp = extract_stamp(black, white)
        if stamp is None:
            continue
        key = (stamp.width, stamp.height)
        if key in seen_sizes:
            continue
        seen_sizes.add(key)
        stamps.append(stamp)
    return stamps


def remove_one(
    img: np.ndarray,
    backgrounds: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]],
    stamps: list[WatermarkStamp],
) -> tuple[np.ndarray, str, float]:
    """单张去水印。返回 (图, mode, residual)。

    策略（水印样式唯一、只在右下角）：
    1. 有同尺寸全图背景 → 全图公式
    2. 否则用印章在右下角定位后局部去除
    """
    h, w = img.shape[:2]
    if (w, h) in backgrounds:
        black, white = backgrounds[(w, h)]
        restored = remove_image_watermark(img, black, white)
        score = residual_score(img, restored, black, white)
        return restored, "full", score

    if stamps:

        def stamp_key(s: WatermarkStamp) -> tuple[int, int]:
            return (
                abs(s.source_size[0] - w) + abs(s.source_size[1] - h),
                -(s.width * s.height),
            )

        stamp = sorted(stamps, key=stamp_key)[0]
        positions = find_stamp_positions(img, stamp, max_positions=1)
        restored = apply_stamp_removal(img, stamp, positions)
        pos = positions[0] if positions else stamp.offset
        score = residual_score_stamp(img, restored, stamp, pos)
        return restored, "stamp", score

    raise FileNotFoundError(f"无可用背景/印章处理 {w}x{h}")


def remove_watermark_batch(
    manga_dir: Path,
    output_dir: Path,
    backgrounds: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]],
    stamps: list[WatermarkStamp] | None = None,
    *,
    fmt: ImageFormat = ImageFormat.JPEG,
    optimize: bool = True,
    max_depth: int | None = None,
    workers: int = 4,
    review_dir: Path | None = None,
    residual_threshold: float = 18.0,
) -> BatchReport:
    """批量去水印（默认 4 线程）。

    可疑页复制到 review_dir，并写入 report.json / report.txt。
    """
    manga_dir = manga_dir.resolve()
    output_dir = output_dir.resolve()
    parent = manga_dir.parent
    stamps = stamps or []
    if review_dir is None:
        review_dir = output_dir / "review"
    review_dir = review_dir.resolve()

    images = list(iter_images(manga_dir, max_depth=max_depth))
    report = BatchReport(total=len(images))
    if not images:
        console.print("[yellow]未找到任何图片[/yellow]")
        return report

    def work(img_path: Path) -> PageResult:
        rel = img_path.relative_to(parent)
        out_path = output_dir / rel
        try:
            arr = _load_rgb(img_path)
        except OSError as e:
            ensure_parent(out_path)
            shutil.copy2(img_path, out_path)
            return PageResult(
                src=str(img_path),
                out=str(out_path),
                status="copy",
                reason=f"无法读取: {e}",
            )

        try:
            restored, mode, score = remove_one(arr, backgrounds, stamps)
            saved = save_image(restored, out_path, fmt, optimize=optimize)
            if score >= residual_threshold:
                # 可疑：复制到 review
                rev = review_dir / "images" / rel
                ensure_parent(rev)
                shutil.copy2(saved, rev.with_suffix(saved.suffix))
                # 同时放一份原图便于对比
                orig_rev = review_dir / "originals" / rel
                ensure_parent(orig_rev)
                shutil.copy2(img_path, orig_rev)
                return PageResult(
                    src=str(img_path),
                    out=str(saved),
                    status="review",
                    mode=mode,
                    residual=score,
                    reason=f"残差 {score:.2f} ≥ 阈值 {residual_threshold}",
                )
            return PageResult(
                src=str(img_path),
                out=str(saved),
                status="ok",
                mode=mode,
                residual=score,
            )
        except Exception as e:
            ensure_parent(out_path)
            shutil.copy2(img_path, out_path)
            rev = review_dir / "images" / rel
            ensure_parent(rev)
            shutil.copy2(img_path, rev)
            return PageResult(
                src=str(img_path),
                out=str(out_path),
                status="fail",
                reason=str(e),
            )

    results: list[PageResult] = []
    with Progress(
        TextColumn("[bold blue]去水印"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("processing", total=len(images))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(work, p) for p in images]
            for fut in as_completed(futures):
                results.append(fut.result())
                progress.advance(task)

    report.pages = sorted(results, key=lambda p: p.src)
    for p in report.pages:
        if p.status == "ok":
            report.ok += 1
        elif p.status == "review":
            report.review += 1
        elif p.status == "fail":
            report.fail += 1
        else:
            report.copy += 1

    # 写报告
    review_dir.mkdir(parents=True, exist_ok=True)
    report_json = review_dir / "report.json"
    report_txt = review_dir / "report.txt"
    report_json.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "哔哩哔哩漫画去水印 — 质量报告",
        f"源目录: {manga_dir}",
        f"输出目录: {output_dir}",
        f"合计: {report.total}",
        f"  成功(ok):    {report.ok}",
        f"  可疑(review): {report.review}",
        f"  复制(copy):  {report.copy}",
        f"  失败(fail):  {report.fail}",
        f"残差阈值: {residual_threshold}",
        "",
        "—— 需要人工复核的页面 ——",
    ]
    issues = [p for p in report.pages if p.status in ("review", "fail")]
    if not issues:
        lines.append("（无）")
    else:
        for p in issues:
            lines.append(
                f"[{p.status}] residual={p.residual:.2f} mode={p.mode} "
                f"reason={p.reason}\n  src: {p.src}\n  out: {p.out}"
            )
    report_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return report
