from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class ImageFormat(StrEnum):
    JPEG = "jpeg"
    PNG = "png"


@dataclass(frozen=True, slots=True)
class RectData:
    """水印大致所在区域（像素坐标，含边界）。"""

    left: int
    top: int
    right: int
    bottom: int

    @classmethod
    def default_for_size(cls, width: int, height: int) -> RectData:
        """B 漫常见水印位置：右下角约 16% × 5% 区域。"""
        return cls(
            left=int(width * 0.835),
            top=int(height * 0.946),
            right=int(width * 0.994),
            bottom=int(height * 0.994),
        )

    def clamp(self, width: int, height: int) -> RectData:
        return RectData(
            left=max(0, min(self.left, width - 1)),
            top=max(0, min(self.top, height - 1)),
            right=max(0, min(self.right, width - 1)),
            bottom=max(0, min(self.bottom, height - 1)),
        )

    def scaled(self, src_w: int, src_h: int, dst_w: int, dst_h: int) -> RectData:
        """按比例缩放到新尺寸。"""
        sx = dst_w / src_w
        sy = dst_h / src_h
        return RectData(
            left=int(self.left * sx),
            top=int(self.top * sy),
            right=int(self.right * sx),
            bottom=int(self.bottom * sy),
        ).clamp(dst_w, dst_h)


@dataclass(frozen=True, slots=True)
class BackgroundPair:
    width: int
    height: int
    black_path: Path
    white_path: Path
    method: str = "unknown"
