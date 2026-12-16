"""Shared values. Boxes are physical pixels relative to the capture region."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h


@dataclass(frozen=True)
class OCRLine:
    text: str
    box: Box
    confidence: float = 1.0


@dataclass(frozen=True)
class TranslatedLine:
    source: str
    text: str
    box: Box
    is_unit: bool = False


@dataclass(frozen=True)
class CaptureRegion:
    left: int
    top: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("采集区域的宽度和高度必须大于 0")

    def as_mss(self) -> dict[str, int]:
        return {"left": self.left, "top": self.top,
                "width": self.width, "height": self.height}
