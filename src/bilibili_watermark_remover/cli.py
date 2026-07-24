from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from bilibili_watermark_remover import __version__
from bilibili_watermark_remover.background import generate_all_backgrounds, generate_background
from bilibili_watermark_remover.types import ImageFormat, RectData
from bilibili_watermark_remover.utils import background_dir, collect_size_counts
from bilibili_watermark_remover.watermark import (
    discover_background_pairs,
    load_background_pairs,
    load_stamps_from_pairs,
    remove_watermark_batch,
)

app = typer.Typer(
    name="bili-wm",
    help="哔哩哔哩漫画去水印（右下角固定样式；默认 JPG；4 线程；背景缓存；可疑页进 review）",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"bilibili-watermark-remover {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True),
    ] = None,
) -> None:
    """哔哩哔哩漫画去水印。"""


@app.command("info")
def info_cmd(
    manga_dir: Annotated[Path, typer.Argument(help="漫画目录", exists=True, file_okay=False)],
    max_depth: Annotated[int, typer.Option("--max-depth", help="扫描深度，0=不限制")] = 2,
) -> None:
    """统计各尺寸各有多少张图（尺寸完全相同为一组）。"""
    depth = None if max_depth == 0 else max_depth
    sizes = collect_size_counts(manga_dir, max_depth=depth)
    if not sizes:
        console.print("[yellow]未找到图片[/yellow]")
        raise typer.Exit(1)

    table = Table(title=f"同尺寸统计 — {manga_dir.resolve().name}")
    table.add_column("宽度", justify="right")
    table.add_column("高度", justify="right")
    table.add_column("张数", justify="right")
    total = 0
    for w, h, c in sizes:
        table.add_row(str(w), str(h), str(c))
        total += c
    console.print(table)
    console.print(f"合计 [bold]{total}[/bold] 张，[bold]{len(sizes)}[/bold] 种尺寸")
    console.print("[dim]水印：单一样式，仅右下角（位置可轻微偏移）[/dim]")


@app.command("gen-bg")
def gen_bg_cmd(
    manga_dir: Annotated[Path, typer.Argument(help="漫画目录", exists=True, file_okay=False)],
    output_base: Annotated[
        Path,
        typer.Option("--output-base", "-o", help="背景水印图根目录"),
    ] = Path("."),
    width: Annotated[int | None, typer.Option("--width", "-W")] = None,
    height: Annotated[int | None, typer.Option("--height", "-H")] = None,
    left: Annotated[int | None, typer.Option(help="水印区域 left")] = None,
    top: Annotated[int | None, typer.Option(help="水印区域 top")] = None,
    right: Annotated[int | None, typer.Option(help="水印区域 right")] = None,
    bottom: Annotated[int | None, typer.Option(help="水印区域 bottom")] = None,
    max_depth: Annotated[int, typer.Option("--max-depth", help="扫描深度，0=不限制")] = 2,
    workers: Annotated[int, typer.Option("--workers", "-j", help="线程数")] = 4,
    force: Annotated[bool, typer.Option("--force", help="忽略缓存强制重生成")] = False,
) -> None:
    """生成黑/白背景与固定印章（默认复用缓存）。"""
    depth = None if max_depth == 0 else max_depth
    rect: RectData | None = None
    if all(v is not None for v in (left, top, right, bottom)):
        rect = RectData(left=left, top=top, right=right, bottom=bottom)  # type: ignore[arg-type]

    if width is not None and height is not None:
        try:
            black, white, method = generate_background(
                manga_dir,
                width,
                height,
                output_base=output_base,
                rect=rect,
                max_depth=depth,
                workers=workers,
                force=force,
            )
            console.print(
                f"[green]完成[/green] method={method}\n  black: {black}\n  white: {white}"
            )
        except FileNotFoundError as e:
            console.print(f"[red]失败[/red] {e}")
            raise typer.Exit(1) from e
        return

    if (width is None) ^ (height is None):
        console.print("[red]--width 与 --height 需要同时指定[/red]")
        raise typer.Exit(2)

    results = generate_all_backgrounds(
        manga_dir,
        output_base=output_base,
        max_depth=depth,
        workers=workers,
        force=force,
    )
    if not results:
        console.print("[red]未能生成任何背景水印图[/red]")
        raise typer.Exit(1)
    console.print(f"[green]共就绪 {len(results)} 组背景[/green]")


@app.command("remove")
def remove_cmd(
    manga_dir: Annotated[Path, typer.Argument(help="漫画目录", exists=True, file_okay=False)],
    output_dir: Annotated[
        Path,
        typer.Option("--output", "-o", help="输出目录"),
    ] = Path("./output"),
    bg_base: Annotated[
        Path,
        typer.Option("--bg-base", help="背景根目录（含「背景水印图」）"),
    ] = Path("."),
    format: Annotated[
        ImageFormat,
        typer.Option(
            "--format",
            "-f",
            help="输出格式：jpeg（默认）或 png",
        ),
    ] = ImageFormat.JPEG,
    no_optimize: Annotated[bool, typer.Option("--no-optimize")] = False,
    auto_bg: Annotated[
        bool,
        typer.Option("--auto-bg/--no-auto-bg", help="自动生成/复用背景"),
    ] = True,
    force_bg: Annotated[
        bool,
        typer.Option("--force-bg", help="强制重生成背景（忽略缓存）"),
    ] = False,
    max_depth: Annotated[int, typer.Option("--max-depth", help="0=不限制")] = 0,
    workers: Annotated[int, typer.Option("--workers", "-j", help="线程数（默认 4）")] = 4,
    review_dir: Annotated[
        Path | None,
        typer.Option("--review-dir", help="可疑页与报告目录（默认 <output>/review）"),
    ] = None,
    residual_threshold: Annotated[
        float,
        typer.Option(
            "--residual-threshold",
            help="正向一致性残差阈值，超过则进入 review（JPEG 噪声下约 8~20）",
        ),
    ] = 18.0,
) -> None:
    """去水印。

    - 默认输出 JPG；`-f png` 可改 PNG
    - 默认 4 线程
    - 背景默认缓存复用；`--force-bg` 强制重建
    - 可疑/失败页写入 review/，并生成 report.txt / report.json
    """
    depth = None if max_depth == 0 else max_depth
    manga_dir = manga_dir.resolve()
    review_path = review_dir or (output_dir / "review")

    if auto_bg:
        console.print("[bold]背景水印图（优先缓存复用）...[/bold]")
        generate_all_backgrounds(
            manga_dir,
            output_base=bg_base,
            max_depth=2 if depth is None else min(depth, 3),
            workers=workers,
            force=force_bg,
        )

    bg_root = bg_base / "背景水印图"
    pairs = discover_background_pairs(bg_root) or discover_background_pairs(bg_base)
    if not pairs:
        console.print(
            "[red]未找到背景水印图[/red]\n请先: [bold]bili-wm gen-bg <漫画目录>[/bold]"
        )
        raise typer.Exit(1)

    backgrounds = load_background_pairs(pairs)
    stamps = load_stamps_from_pairs(pairs)
    console.print(
        f"背景组 [bold]{len(backgrounds)}[/bold]，"
        f"印章 [bold]{len(stamps)}[/bold]（样式唯一，仅右下角）"
    )
    for w, h in sorted(backgrounds.keys(), key=lambda x: (-x[0] * x[1], -x[0])):
        console.print(f"  · 全图背景 {w}x{h}")
    for s in stamps:
        src = f"{s.source_size[0]}x{s.source_size[1]}"
        console.print(f"  · 印章 {s.width}x{s.height} @ 右下附近（来自 {src}）")

    console.print(
        f"[bold]开始去水印[/bold] format={format.value} workers={workers} → {output_dir.resolve()}"
    )
    report = remove_watermark_batch(
        manga_dir,
        output_dir,
        backgrounds,
        stamps,
        fmt=format,
        optimize=not no_optimize,
        max_depth=depth,
        workers=workers,
        review_dir=review_path,
        residual_threshold=residual_threshold,
    )
    console.print(
        f"[green]完成[/green] ok={report.ok}  review={report.review}  "
        f"copy={report.copy}  fail={report.fail}\n"
        f"输出: {output_dir.resolve()}\n"
        f"复核: {review_path.resolve()}  （report.txt / report.json）"
    )
    if report.review or report.fail:
        console.print(
            f"[yellow]有 {report.review + report.fail} 张需人工看 review/[/yellow]"
        )


@app.command("bg-path")
def bg_path_cmd(
    manga_dir: Annotated[Path, typer.Argument()],
    width: Annotated[int, typer.Argument()],
    height: Annotated[int, typer.Argument()],
    output_base: Annotated[Path, typer.Option("--output-base", "-o")] = Path("."),
) -> None:
    """打印背景目录路径。"""
    console.print(background_dir(output_base, manga_dir, width, height))


if __name__ == "__main__":
    app()
