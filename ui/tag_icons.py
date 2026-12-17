"""Small local symbols. They are presentation only and never become filename text."""

from __future__ import annotations

import hashlib
import math

from PyQt6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QMenu

from ui.i18n import tr

SYMBOLS = {
    "heart": ("Heart", "#fb7185"),
    "star": ("Star", "#fbbf24"),
    "circle": ("Circle", "#38bdf8"),
    "diamond": ("Diamond", "#c084fc"),
    "square": ("Square", "#60a5fa"),
    "triangle": ("Triangle", "#34d399"),
    "plus": ("Plus", "#f59e0b"),
    "check": ("Check mark", "#4ade80"),
}


def symbol_icon(key: str, *, ink: str | None = None) -> QIcon:
    if key not in SYMBOLS:
        return QIcon()
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(3.2, 3.2)
    color = QColor(ink or SYMBOLS[key][1])
    painter.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if key == "heart":
        heart = QPainterPath(QPointF(10, 17.5))
        heart.cubicTo(-7, 6, 6, -2, 10, 6)
        heart.cubicTo(14, -2, 27, 6, 10, 17.5)
        painter.drawPath(heart)
    elif key == "circle":
        painter.drawEllipse(QRectF(2.5, 2.5, 15, 15))
    elif key == "square":
        painter.drawRoundedRect(QRectF(3, 3, 14, 14), 2, 2)
    elif key == "plus":
        painter.drawLine(3, 10, 17, 10)
        painter.drawLine(10, 3, 10, 17)
    elif key == "check":
        painter.drawPolyline(QPolygonF([QPointF(2, 10), QPointF(8, 16), QPointF(18, 4)]))
    else:
        sides = {"star": 10, "triangle": 3, "diamond": 4}[key]
        polygon = QPolygonF()
        for i in range(sides):
            radius = 4.2 if key == "star" and i % 2 else 8.5
            angle = i * math.tau / sides
            polygon.append(QPointF(10 + radius * math.sin(angle), 10 - radius * math.cos(angle)))
        painter.drawPolygon(polygon)
    painter.end()
    return QIcon(pixmap)


class TagIcons(QObject):
    changed = pyqtSignal(str)

    def __init__(self, parent=None, settings=None):
        super().__init__(parent)
        self.settings = settings if settings is not None else QSettings()
        self._symbols = {}
        self._icons = {}

    @staticmethod
    def _key(tag: str) -> str:
        # Avoid writing tag names or paths to the registry.
        return "tagIcons/" + hashlib.sha256(tag.encode("utf-8")).hexdigest()

    def symbol(self, tag: str) -> str:
        if tag not in self._symbols:
            value = str(self.settings.value(self._key(tag), ""))
            self._symbols[tag] = value if value in SYMBOLS else ""
        return self._symbols[tag]

    def icon(self, tag: str, ink: str | None = None) -> QIcon:
        key = self.symbol(tag)
        if (key, ink) not in self._icons:
            self._icons[key, ink] = symbol_icon(key, ink=ink)
        return self._icons[key, ink]

    def assign(self, tag: str, symbol: str) -> None:
        if symbol and symbol not in SYMBOLS:
            raise ValueError(symbol)
        if symbol:
            self.settings.setValue(self._key(tag), symbol)
        else:
            self.settings.remove(self._key(tag))
        self._symbols[tag] = symbol
        self.changed.emit(tag)

    def choose(self, parent, tag, position):
        menu = QMenu(parent)
        menu.addSection(tr("Tag icon"))
        current = self.symbol(tag)
        for key, (label, _) in SYMBOLS.items():
            action = menu.addAction(symbol_icon(key), tr(label))
            action.setData(key)
            action.setCheckable(True)
            action.setChecked(key == current)
        menu.addSeparator()
        clear = menu.addAction(tr("No icon"))
        clear.setData("")
        choice = menu.exec(position)
        if choice and choice.data() is not None:
            self.assign(tag, choice.data())
        menu.deleteLater()

    def bind(self, button, tag):
        button.setIcon(self.icon(tag))
        button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def select(position):
            self.choose(button, tag, button.mapToGlobal(position))

        button.customContextMenuRequested.connect(select)
