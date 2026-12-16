"""Offscreen checks with tiny, generated GIFs. No native desktop material."""
from __future__ import annotations

from struct import pack
from time import monotonic
from unittest.mock import patch

import pytest
from PIL import Image
from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QColor, QImage, QMovie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from linguaglass import wallpaper
from linguaglass.wallpaper import Wallpaper


@pytest.fixture(autouse=True)
def _offscreen(qt_application):
    if qt_application.platformName() != "offscreen":
        pytest.skip("Generated GIF checks run exclusively on Qt's offscreen platform")


def _wait_until(condition):
    end = monotonic() + 2
    while not condition() and monotonic() < end:
        QTest.qWait(10)
    assert condition()


class _Root(QWidget):
    def __init__(self):
        super().__init__()
        self.layers = (True,)
        self.frame = None
        self.colors = []
        self.resize(80, 40)

    def set_live_frame(self, image):
        self.frame = image
        if image is not None:
            self.colors.append(image.pixelColor(0, 0).name())


@pytest.fixture
def workspace():
    window = QWidget()
    root = _Root()
    source = Wallpaper(root)
    # Workspace is constructed before it is inserted into the main window.
    root.setParent(window)
    try:
        yield window, root, source
    finally:
        source.clear()
        window.close()
        window.deleteLater()


def _gif(tmp_path, **options):
    path = tmp_path / "玻璃.GIF"
    first = Image.new("RGB", (80, 40), "red")
    second = Image.new("RGB", first.size, "blue")
    first.save(path, save_all=True, append_images=[second], duration=20, **options)
    return path


@pytest.mark.parametrize("options", [{}, {"loop": 0}])
def test_stream_repeats_and_limits_decoding(workspace, tmp_path, options):
    window, root, source = workspace
    path = _gif(tmp_path, **options)
    source.load(path)
    assert source.path == str(path) and not source.active and root.frame is None
    window.show()
    assert source.active and source._movie.cacheMode() == QMovie.CacheNone
    assert source._timer.interval() >= 34
    assert root.frame.format() == QImage.Format_ARGB32_Premultiplied
    _wait_until(lambda: len(root.colors) >= 3)
    assert root.colors[:3] == ["#ff0000", "#0000ff", "#ff0000"]
    device = source._movie.device()
    source.clear()
    assert not source.path and not source.active and root.frame is None
    assert not device.isOpen()
    count = len(root.colors)
    QTest.qWait(80)
    assert len(root.colors) == count


def test_visibility_glass_and_minimizing_pause_the_decoder(workspace, tmp_path):
    window, root, source = workspace
    root.layers = None
    window.show()
    source.load(_gif(tmp_path, loop=0))
    assert not source.active and root.frame is None
    root.layers = (True,)
    source.sync()
    assert source.active and root.frame is not None
    window.showMinimized()
    QApplication.processEvents()
    assert not source.active and root.frame is None
    window.showNormal()
    QApplication.processEvents()
    assert source.active
    root.hide()
    assert not source.active and root.frame is None
    root.show()
    assert source.active
    root.layers = None
    source.sync()
    assert not source.active and source.path and root.frame is None
    root.layers = (True,)
    source.sync()
    assert source.active
    window.close()
    assert not source.active and root.frame is None


@pytest.mark.parametrize("options", [{}, {"loop": 0}])
def test_center_crop_recomputed_on_resize_and_single_frame_stops(workspace, tmp_path, options):
    window, root, source = workspace
    path = tmp_path / "crop.gif"
    image = Image.new("RGB", (80, 40), "lime")
    image.paste("red", (0, 0, 20, 40))
    image.paste("blue", (60, 0, 80, 40))
    image.save(path, **options)
    window.show()
    source.load(path)
    assert root.frame.pixelColor(0, 0).name() == "#ff0000"
    assert root.frame.pixelColor(79, 39).name() == "#0000ff"
    _wait_until(lambda: not source.active)
    assert not source.active and source.path
    root.resize(40, 40)
    assert root.frame.size() == QSize(40, 40)
    assert root.frame.pixelColor(0, 0).name() == "#00ff00"
    assert root.frame.pixelColor(39, 39).name() == "#00ff00"
    assert not source.active
    image = QImage(2400, 1200, QImage.Format_RGB32)
    image.fill(0)
    assert wallpaper._cover(image, QSize(3840, 2160)).size() == QSize(1600, 900)


def test_invalid_replacement_preserves_previous_source(workspace, tmp_path, monkeypatch):
    window, root, source = workspace
    window.show()
    path = _gif(tmp_path, loop=0)
    source.load(path)
    old = root.frame
    for invalid in ("https://example.invalid/a.gif", "//server/share/a.gif",
                    "file:///abc.gif", tmp_path / "missing.gif", tmp_path / "a.png"):
        with pytest.raises(ValueError):
            source.load(invalid)
    bad = tmp_path / "invalid.gif"
    for data in (b"not a gif", path.read_bytes()[:-2],
                 b"GIF89a" + pack("<HH", 16, 16) + bytes(3) + b";",
                 b"GIF89a" + pack("<HH", 8192, 1) + bytes(3),
                 b"GIF89a" + pack("<HH", 4096, 4096) + bytes(3)):
        bad.write_bytes(data)
        with pytest.raises(ValueError):
            source.load(bad)
    monkeypatch.setattr(wallpaper, "_MAX_BYTES", 16)
    with pytest.raises(ValueError, match="64 MiB"):
        source.load(path)
    assert source.active and source.path == str(path) and root.frame is old


def test_later_frame_error_clears_and_reports_once(workspace, tmp_path, monkeypatch):
    window, root, source = workspace
    window.show()
    source.load(_gif(tmp_path, loop=0))
    errors = []
    source.failed.connect(errors.append)

    def invalid_size(*_):
        raise ValueError("坏帧")

    monkeypatch.setattr(wallpaper, "_check_size", invalid_size)
    _wait_until(lambda: bool(errors))
    assert errors == ["坏帧"]
    assert not source.path and not source.active and root.frame is None


def test_shared_frame_contains_the_gif_during_sky_animation(tmp_path):
    from linguaglass.glass import Workspace

    root = Workspace()
    source = Wallpaper(root)
    try:
        root.resize(360, 180)
        root.set_surface(True, True)
        root.show()
        source.load(_gif(tmp_path, loop=0))
        root.sky.begin(seed=13)
        root.sky.elapsed = 2.3
        # Hold the sky's time constant. Only the GIF changes in this pair.
        red = root.live_frame().pixelColor(10, 10)
        source._timer.stop()
        source._advance()
        blue = root.live_frame().pixelColor(10, 10)
        assert source.active and root.sky.timer.isActive()
        assert red.red() > blue.red() + 25 and blue.blue() > red.blue() + 25
        root.sky.stop()
        restored = root.live_frame().pixelColor(0, 0)
        assert restored.blue() > restored.red() + 50
        source.clear()
        assert root.live_frame() is None
    finally:
        source.clear()
        root.set_surface(False, False)
        root.close()
        root.deleteLater()


def test_main_window_picker_theme_pause_and_session_reset(tmp_path):
    from test_glass import _open, _settle

    profile = tmp_path / "session.ini"
    path = _gif(tmp_path, loop=0)
    with _open(profile) as w:
        w.navigation.button(2).click()
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        w.glass_switch.click()
        _settle()
        root = w.workspace.widget()
        picker = w.wallpaper
        source = picker.source
        assert picker.pick.isVisible() and not picker.reset.isVisible()
        w.settings.written.clear()
        # Replace only the native chooser. The real button and decoder run.
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")) as choose, \
                patch.object(QMessageBox, "warning") as warning:
            QTest.mouseClick(picker.pick, Qt.LeftButton)
            _settle()
            choose.assert_called_once()
            warning.assert_not_called()
        assert source.active and source.path == str(path)
        assert picker.reset.isVisible() and not w.settings.written
        assert root.dark and root.live_frame().pixelColor(0, 0).green() < 10
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("light"))
        _settle()
        # Both generated frames have zero green before the light-theme lift.
        assert not root.dark and source.active
        assert root.live_frame().pixelColor(0, 0).green() > 130
        w.glass_switch.click()
        _settle()
        assert not picker.isVisible() and not source.active and source.path == str(path)
        assert root.live_frame() is None and root._art is None
        w.glass_switch.click()
        _settle()
        assert picker.reset.isVisible() and source.active and root.live_frame() is not None
        QTest.mouseClick(picker.reset, Qt.LeftButton)
        _settle()
        QTest.qWait(80)
        assert not picker.reset.isVisible() and not source.active and not source.path
        assert root.live_frame() is None and root._art is None
        assert set(w.settings.written) <= {"ui/glass_opt_in", "theme"}
    stored = QSettings(str(profile), QSettings.IniFormat)
    assert not any(".gif" in str(stored.value(k)).lower() for k in stored.allKeys())


def test_workspace_exposure_keeps_black_white_contrast_and_alpha_across_themes():
    from linguaglass.glass import Workspace

    root = Workspace()
    original = QImage(5, 1, QImage.Format_ARGB32_Premultiplied)
    for i, (level, alpha) in enumerate(((255, 255), (0, 255), (255, 128), (0, 128), (255, 0))):
        original.setPixelColor(i, 0, QColor(level, level, level, alpha))
    try:
        root.set_surface(True, True)
        root.set_live_frame(original)
        # Reuse the same artwork on theme changes to catch double tonemapping.
        for dark in (True, False, True):
            root.set_surface(True, dark)
            frame = root.live_frame()
            pixels = [frame.pixelColor(i, 0) for i in range(5)]
            assert [p.alpha() for p in pixels] == [255, 255, 128, 128, 0]
            assert all(p.red() == p.green() == p.blue() for p in pixels)
            white, black, half_white, half_black, _ = (p.red() for p in pixels)
            assert abs(white - half_white) <= 2 and abs(black - half_black) <= 2
            assert white - black > 65
            if dark:
                assert white < 130 and black == 0
            else:
                assert white == 255 and black > 130
    finally:
        root.set_surface(False, False)
        root.deleteLater()
