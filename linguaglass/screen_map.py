"""Resolve Qt screen-local units to a physical Windows desktop without taking a screenshot."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from . import native


Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class ScreenMatch:
    physical: Rect | None
    device: str
    detail: str


def _valid(rect):
    return bool(rect and len(rect) == 4 and min(rect[2:]) > 0)


def _aligned(logical, physical, dpr):
    return all(abs(logical[i] * dpr - physical[i]) <= max(2, dpr) for i in (2, 3))


def _proportional(logical, physical):
    # A driver may expose a rounded/custom scale. Derive each axis from the
    # actual desktop edges, but don't accept a rotation or unrelated video mode.
    width, height = logical[2:]
    w, h = physical[2:]
    sx, sy = w / width, h / height
    return abs(sx - sy) <= max(2, sx, sy) / min(width, height)


def _size(rect):
    return f"{rect[2]}×{rect[3]}"


def match_screen(screen, screens, *, lookup=None, windows=True):
    """An invalid or ambiguous mapping never silently redirects a crop elsewhere."""
    try:
        logical = screen.geometry().getRect()
        dpr = screen.devicePixelRatio()
        name = screen.name() or ""
        if not _valid(logical) or not isfinite(dpr) or dpr <= 0:
            return ScreenMatch(None, "", "界面尺寸或缩放比例尚不可用")
        caption = f"界面 {_size(logical)}，缩放 {dpr:.1%}"
        try:
            direct = (lookup or native.monitor_rect)(name) if name else None
        except (OSError, RuntimeError):
            direct = None
        if _valid(direct) and (not windows or
                (direct[:2] == logical[:2] and _aligned(logical, direct, dpr))):
            return ScreenMatch(direct, name, f"{caption}，物理 {_size(direct)}")
        if not windows:
            return ScreenMatch(None, "", f"{caption}，未匹配到物理屏幕")

        # Windows keeps each display's origin in physical pixels even when the
        # logical widths differ. Never use the position of a screen in a list.
        try:
            monitors = [(key, rect) for key, rect in native.monitor_list() if _valid(rect)]
        except (OSError, RuntimeError):
            monitors = []
        source = "桌面位置匹配"
        if not monitors and len(screens) == 1 and logical[:2] == (0, 0):
            primary = native.primary_rect()
            if _valid(primary):
                monitors = [("", primary)]
                source = "主屏尺寸匹配"
        sizes = "、".join(_size(rect) for _, rect in monitors) or "未读到尺寸"
        candidates = {(key, rect) for key, rect in monitors if rect[:2] == logical[:2]}
        if len(candidates) != 1 or any(
                other is not screen and other.geometry().getRect()[:2] == logical[:2]
                for other in screens):
            return ScreenMatch(None, "", f"{caption}，Windows {sizes}，无法唯一确定屏幕位置")
        key, physical = candidates.pop()
        if _valid(direct) and direct != physical:
            return ScreenMatch(None, "", f"{caption}，Windows {sizes}，屏幕布局正在变化")
        if not _aligned(logical, physical, dpr):
            if not _proportional(logical, physical):
                return ScreenMatch(None, "", f"{caption}，物理 {_size(physical)}，长宽比或方向不一致")
            source += "，已按实际宽高换算"
        return ScreenMatch(physical, key or name, f"{caption}，物理 {_size(physical)}（{source}）")
    except (RuntimeError, OSError):
        return ScreenMatch(None, "", "读取显示器时连接已变化")


def display_status(screens):
    if not screens:
        return "error", "未检测到桌面显示器。请连接显示器并进入 Windows 桌面后重试。"
    rows = [match_screen(s, screens) for s in screens]
    details = "\n".join(f"显示器 {index} · {row.detail}" for index, row in enumerate(rows, 1))
    valid = sum(row.physical is not None for row in rows)
    if not valid:
        return "error", f"{details}\n请等待桌面稳定后重试。若仍失败，请复制报告以便排查。"
    if valid < len(rows):
        return "warning", f"{details}\n有 {valid} 台显示器可用，请选择可用的屏幕。"
    return "ok", details
