"""In-window tag picker shared by file list and tile gestures."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QWidget

from ui.i18n import tr
from ui.tag_icons import TagIcons


class TagRing(QWidget):
    PAGE_SIZE = 6
    hovered = pyqtSignal(str)
    picked = pyqtSignal(str)
    search_requested = pyqtSignal()
    cancelled = pyqtSignal()
    page_changed = pyqtSignal(int)

    def __init__(self, parent: QWidget, icons: TagIcons):
        super().__init__(parent)
        self.icons = icons
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()
        self.tags = []
        self.page = 0
        self.dragging = False
        self.hot = ""
        self._blocked_at = None
        self._wheel_delta = 0
        self._thumb = QPixmap()
        self.chosen = set()

    @property
    def pages(self):
        return max(1, (len(self.tags) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)

    def set_thumbnail(self, pixmap):
        self._thumb = pixmap
        self.update()

    def present(self, anchor, tags, page, thumb, count, dragging, chosen):
        self.tags = tags
        self.page = min(page, self.pages - 1)
        self._thumb = thumb
        self.count = count
        self.dragging = dragging
        self.chosen = chosen
        self.hot = ""
        self._blocked_at = None
        self._wheel_delta = 0
        self.unsetCursor()
        self.setGeometry(self.parentWidget().rect())
        self._layout_at(anchor)
        self.show()
        self.raise_()
        self.setFocus()
        self.update()

    def _layout_at(self, anchor):
        # Coordinates are logical pixels, independent of Windows display scaling.
        scale = min(1.0, self.width() / 458, self.height() / 386)
        self.scale = scale

        def s(value):
            return round(value * scale)

        x = max(s(226), min(anchor.x(), self.width() - s(226)))
        y = max(s(191), min(anchor.y(), self.height() - s(191)))
        self.center = QPoint(x, y)

        def box(dx, dy, w, h):
            rect = QRect(0, 0, s(w), s(h))
            rect.moveCenter(self.center + QPoint(s(dx), s(dy)))
            return rect

        self.slots = [box(dx, dy, 154, 54) for dx, dy in
                      [(0, -103), (142, -40), (142, 64), (0, 116), (-142, 64), (-142, -40)]]
        self.pager = box(0, -158, 120, 28)
        self.back = box(-46, -158, 34, 38)
        self.forward = box(46, -158, 34, 38)
        self.search = box(0, 54, 122, 32)
        self.hint = box(0, 167, 268 if self.dragging else 368, 26)
        self.photo = box(0, 0, 88, 58)

    def visible_tags(self):
        start = self.page * self.PAGE_SIZE
        return self.tags[start:start + self.PAGE_SIZE]

    def hit(self, pos):
        if self.pages > 1:
            if self.page > 0 and self.back.contains(pos):
                return "back"
            if self.page + 1 < self.pages and self.forward.contains(pos):
                return "forward"
        if self.search.contains(pos):
            return "search"
        for i, rect in enumerate(self.slots[:len(self.visible_tags())]):
            if rect.contains(pos):
                return str(i)
        return ""

    def start_pointer(self, anchor, pos):
        # At an edge the entire ring is shifted into the window. A small
        # movement that opens the picker must not also select a shifted pill.
        if (anchor - pos).manhattanLength() < 30 and self.hit(pos):
            self._blocked_at = pos
        else:
            self.move_pointer(pos)

    def move_pointer(self, pos):
        if self._blocked_at is not None and (pos - self._blocked_at).manhattanLength() < 4:
            return
        self._blocked_at = None
        hot = self.hit(pos)
        if hot == self.hot:
            return
        self.hot = hot
        self.setCursor(Qt.CursorShape.PointingHandCursor if hot else Qt.CursorShape.ArrowCursor)
        self.hovered.emit(self.visible_tags()[int(hot)] if hot.isdigit() else "")
        self.update()

    def change_page(self, step, pos=None):
        page = max(0, min(self.page + step, self.pages - 1))
        if page == self.page:
            return
        self.hot = ""
        self._blocked_at = pos
        self.unsetCursor()
        self.page = page
        self.hovered.emit("")
        self.page_changed.emit(page)
        self.update()

    def scroll(self, event, pos):
        delta = event.angleDelta().y()
        if not delta and event.pixelDelta().y():
            delta = event.pixelDelta().y() * 3
        self._wheel_delta += delta
        steps = int(self._wheel_delta / 120)
        if steps:
            self._wheel_delta -= steps * 120
            self.change_page(-steps, pos)
        event.accept()

    def release_at(self, pos):
        self.move_pointer(pos)
        if self.hot == "search":
            self.search_requested.emit()
        elif self.hot.isdigit():
            self.picked.emit(self.visible_tags()[int(self.hot)])
        elif self.dragging:
            self.cancelled.emit()
        elif self.hot in ("back", "forward"):
            self.change_page(1 if self.hot == "forward" else -1, pos)

    def mouseMoveEvent(self, event):
        self.move_pointer(event.position().toPoint())

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        hit = self.hit(pos)
        if not self.dragging:
            # A deliberate new click works even at the same arrow coordinates.
            self._blocked_at = None
        if event.button() == Qt.MouseButton.RightButton and hit.isdigit() and not self.dragging:
            self.icons.choose(self, self.visible_tags()[int(hit)], event.globalPosition().toPoint())
            self.update()
        elif not hit and not self.dragging and not (self.pages > 1 and self.pager.contains(pos)):
            self.cancelled.emit()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.release_at(event.position().toPoint())
        event.accept()

    def wheelEvent(self, event):
        self.scroll(event, event.position().toPoint())

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.cancelled.emit()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp, Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self.change_page(-1 if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp) else 1,
                             self.mapFromGlobal(self.cursor().pos()))
        elif not self.dragging and key == Qt.Key.Key_Slash:
            self.search_requested.emit()
        elif not self.dragging and Qt.Key.Key_1 <= key < Qt.Key.Key_1 + len(self.visible_tags()):
            if not event.isAutoRepeat():
                self.picked.emit(self.visible_tags()[key - Qt.Key.Key_1])
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        dark = self.palette().window().color().lightness() < 128
        ink = QColor("#f7f9ff" if dark else "#172033")
        muted = QColor("#c2cbd6" if dark else "#49586a")
        mint = QColor("#7aebbc")
        wash = QRadialGradient(self.center.x(), self.center.y(), 285 * self.scale)
        wash.setColorAt(0, QColor(4, 10, 18, 225 if dark else 105))
        wash.setColorAt(0.64, QColor(4, 10, 18, 164 if dark else 70))
        wash.setColorAt(1, QColor(4, 10, 18, 0))
        p.fillRect(self.rect(), wash)

        def font(px, bold=False):
            f = self.font()
            f.setPixelSize(max(10, round(px * self.scale)))
            f.setBold(bold)
            p.setFont(f)

        def pill(rect, active=False, marked=False):
            shape = QRectF(rect)
            r = shape.height() / 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 45))
            p.drawRoundedRect(shape.translated(0, 3), r, r)
            fill = QLinearGradient(shape.topLeft(), shape.bottomLeft())
            if active:
                fill.setColorAt(0, QColor("#9af6d4"))
                fill.setColorAt(1, QColor("#56e7ab"))
            elif dark:
                fill.setColorAt(0, QColor(49, 61, 74, 242))
                fill.setColorAt(1, QColor(20, 29, 39, 239))
            else:
                fill.setColorAt(0, QColor(255, 255, 255, 250))
                fill.setColorAt(1, QColor(239, 245, 251, 242))
            p.setBrush(fill)
            edge = (QColor("#6ee2b4" if dark else "#18805c") if marked or active
                    else QColor("#778490" if dark else "#a0acbd"))
            p.setPen(QPen(edge, 2 if marked else 1))
            p.drawRoundedRect(shape, r, r)
            p.setPen(QColor("#10251e") if active else ink)

        if self.pages > 1:
            pill(self.pager)
            font(13, True)
            number = str(self.page + 1)
            total = tr("of {count}", count=self.pages)
            width = p.fontMetrics().horizontalAdvance(number)
            font(12)
            tx = self.pager.center().x() - (width + 5 + p.fontMetrics().horizontalAdvance(total)) // 2
            p.setPen(muted)
            p.drawText(QRect(tx + width + 5, self.pager.top(), 52, self.pager.height()),
                       Qt.AlignmentFlag.AlignVCenter, total)
            font(13, True)
            p.setPen(mint if dark else QColor("#0b6950"))
            p.drawText(QRect(tx, self.pager.top(), width + 2, self.pager.height()),
                       Qt.AlignmentFlag.AlignVCenter, number)
            for rect, sign, enabled in [(self.back, -1, self.page > 0),
                                        (self.forward, 1, self.page < self.pages - 1)]:
                c = rect.center()
                p.setPen(QPen(ink if enabled else QColor("#778490"), 1.7))
                a = c + QPoint(sign * 2, 0)
                p.drawLine(a, c + QPoint(-sign * 2, -4))
                p.drawLine(a, c + QPoint(-sign * 2, 4))

        for i, tag in enumerate(self.visible_tags()):
            rect = self.slots[i]
            active = self.hot == str(i)
            marked = tag in self.chosen
            pill(rect, active, marked)
            font(16, active)
            icon = self.icons.icon(tag, "#10251e" if active else None)
            inset = 27 if not icon.isNull() else 0
            available = rect.width() - 24 - inset - (13 if marked else 0)
            label = p.fontMetrics().elidedText(tag, Qt.TextElideMode.ElideRight, available)
            width = p.fontMetrics().horizontalAdvance(label)
            left = rect.center().x() - (width + inset) // 2
            if inset:
                icon.paint(p, left, rect.center().y() - 10, 21, 21)
            p.drawText(QRect(left + inset, rect.top(), width + 3, rect.height()),
                       Qt.AlignmentFlag.AlignVCenter, label)
            if marked:
                c = QPoint(rect.right() - 15, rect.center().y())
                p.drawLine(c + QPoint(-4, 0), c + QPoint(-1, 3))
                p.drawLine(c + QPoint(-1, 3), c + QPoint(4, -3))

        p.save()
        p.translate(self.photo.center())
        p.rotate(7)
        frame = QRect(self.photo)
        frame.moveCenter(QPoint())
        p.setBrush(QColor("#283748"))
        p.setPen(QPen(QColor("#f0f5ff"), 2))
        p.drawRoundedRect(frame, 6, 6)
        if not self._thumb.isNull():
            path = QPainterPath()
            path.addRoundedRect(QRectF(frame.adjusted(1, 1, -1, -1)), 5, 5)
            p.setClipPath(path)
            src = self._thumb.rect()
            size = src.size().scaled(frame.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            dest = QRect(QPoint(), size)
            dest.moveCenter(QPoint())
            p.drawPixmap(dest, self._thumb, src)
        p.restore()
        if self.count > 1:
            counter = QRect(self.photo.right() - 14, self.photo.top() - 8, 34, 22)
            pill(counter, True)
            font(12, True)
            p.drawText(counter, Qt.AlignmentFlag.AlignCenter, str(self.count) if self.count < 100 else "99+")

        pill(self.search, self.hot == "search")
        font(12)
        caption = tr("All tags") + " " + str(len(self.tags)) if self.tags else tr("Add tag")
        p.drawText(self.search.adjusted(15, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, caption)
        c = self.search.center() + QPoint(-self.search.width() // 2 + 15, 0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, 5, 5)
        p.drawLine(c + QPoint(4, 4), c + QPoint(8, 8))

        font(12)
        if self.dragging:
            hint = tr("Mouse wheel to change page") if self.pages > 1 else tr("Drop on a tag or search")
        else:
            hint = tr("1–6 to add · Right-click for icons · Esc to close")
        pill(self.hint)
        p.drawText(self.hint, Qt.AlignmentFlag.AlignCenter, hint)
        p.end()
