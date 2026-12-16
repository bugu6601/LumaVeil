"""Local wheel handling for the settings controls. Never intercept desktop input."""
from PySide6.QtCore import QEvent, QObject, Qt


class _PassWheel(QObject):
    def eventFilter(self, target, event):
        if event.type() == QEvent.Wheel:
            # Stop the value-changing handler, but allow Qt to try the parent scroll area.
            event.ignore()
            return True
        return False


def pass_wheel_to_page(widget):
    widget.installEventFilter(_PassWheel(widget))


class PopupWheel(QObject):
    """Move the popup highlight only. Native click/Enter commits, Esc cancels."""

    def __init__(self, combo):
        super().__init__(combo)
        self.pending = self.unit = 0
        view = combo.view()
        view.viewport().installEventFilter(self)
        view.installEventFilter(self)
        view.window().installEventFilter(self)

    def eventFilter(self, target, event):
        if event.type() == QEvent.Show:
            self.pending = 0
        if event.type() != QEvent.Wheel:
            return False
        combo = self.parent()
        view = combo.view()
        if not view.isVisible():
            return False
        # Qt can redirect a wheel over the just-clicked field to the popup
        # shell. Ignore gestures over unrelated parts of the window.
        if (target is view.window() and not target.rect().contains(event.position().toPoint())
                and not combo.rect().contains(combo.mapFromGlobal(event.globalPosition().toPoint()))):
            return False
        # Accumulate integer deltas, including fine wheel and trackpad steps.
        delta, unit = event.angleDelta().y(), 120
        if not delta and event.pixelDelta().y():
            delta, unit = event.pixelDelta().y(), max(1, view.sizeHintForRow(0))
        if event.phase() == Qt.ScrollBegin or self.unit != unit or self.pending * delta < 0:
            self.pending = 0
        if not delta:
            return False
        self.unit = unit
        self.pending += delta
        steps = int(self.pending / unit)
        self.pending -= steps * unit
        if steps:
            self._move(view, steps)
        event.accept()
        return True

    @staticmethod
    def _move(view, steps):
        current = view.currentIndex()
        model, root = view.model(), view.rootIndex()
        direction = 1 if steps < 0 else -1
        count = model.rowCount(root)
        row = current.row() if current.isValid() else (-1 if direction > 0 else count)
        remaining = abs(steps)
        while remaining and 0 <= row + direction < count:
            row += direction
            index = model.index(row, view.modelColumn(), root)
            flags = index.flags()
            if (flags & Qt.ItemIsEnabled and flags & Qt.ItemIsSelectable
                    and not view.isRowHidden(row)):
                current = index
                remaining -= 1
        if current.isValid() and current != view.currentIndex():
            view.setCurrentIndex(current)
            view.scrollTo(current)
