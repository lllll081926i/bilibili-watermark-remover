from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from PIL import Image

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def is_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS


def iter_images(manga_dir: Path, *, max_depth: int | None = 2) -> Iterator[Path]:
    """遍历漫画目录下的图片。

    max_depth:
      - None: 不限制深度
      - 2: 常见结构「漫画/章节/图片」
    """
    manga_dir = manga_dir.resolve()
    if max_depth is None:
        for path in manga_dir.rglob("*"):
            if is_image(path):
                yield path
        return

    base_parts = len(manga_dir.parts)
    for path in manga_dir.rglob("*"):
        if not is_image(path):
            continue
        depth = len(path.parts) - base_parts
        if depth <= max_depth:
            yield path


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        return img.size  # (width, height)


def collect_size_counts(
    manga_dir: Path, *, max_depth: int | None = 2
) -> list[tuple[int, int, int]]:
    """统计各尺寸图片数量，按数量降序返回 [(w, h, count), ...]。"""
    counter: Counter[tuple[int, int]] = Counter()
    for path in iter_images(manga_dir, max_depth=max_depth):
        try:
            counter[image_size(path)] += 1
        except OSError:
            continue
    items = [(w, h, c) for (w, h), c in counter.items()]
    items.sort(key=lambda x: x[2], reverse=True)
    return items


def background_dir(base: Path, manga_dir: Path, width: int, height: int) -> Path:
    """背景水印图存放目录：base/背景水印图/<漫画名><w>x<h>/"""
    name = manga_dir.resolve().name
    return base / "背景水印图" / f"{name}{width}x{height}"


def group_images_by_parent(paths: Iterable[Path]) -> dict[Path, list[Path]]:
    groups: dict[Path, list[Path]] = defaultdict(list)
    for path in paths:
        groups[path.parent].append(path)
    return dict(groups)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
