"""A consistent set of monochrome sidebar symbols."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

# Coordinates are in a shared 20-pixel square. Each tuple is a pen stroke.
STROKES = {
    "extract": (((2, 15), (2, 5), (8, 5), (10, 7), (18, 7), (18, 15), (2, 15)),),
    "transfer": (((2, 7), (17, 7), (13, 3)), ((17, 7), (13, 11)),
                 ((18, 13), (3, 13), (7, 9)), ((3, 13), (7, 17))),
    "lists": (((7, 5), (17, 5)), ((7, 10), (17, 10)), ((7, 15), (17, 15)),
              ((3, 5), (3.5, 5)), ((3, 10), (3.5, 10)), ((3, 15), (3.5, 15))),
    "chd": (((10, 8), (10, 12)), ((8, 10), (12, 10))),
    "iso": (((10, 7), (13, 12), (7, 12), (10, 7)),),
    "m3u": (((4, 4), (16, 4), (16, 16), (4, 16), (4, 4)),
            ((7, 8), (13, 8)), ((7, 12), (13, 12))),
    "settings": (((3, 5), (17, 5)), ((3, 10), (17, 10)), ((3, 15), (17, 15)),
                 ((7, 3), (7, 7)), ((13, 8), (13, 12)), ((9, 13), (9, 17))),
}


def navigation_icon(key):
    icon = QIcon()
    for mode, color in (
        (QIcon.Mode.Normal, "#777F8E"),
        (QIcon.Mode.Selected, "#777F8E"),
        (QIcon.Mode.Disabled, "#858B95"),
    ):
        for density in (1, 2, 3):
            pixmap = QPixmap(20 * density, 20 * density)
            pixmap.setDevicePixelRatio(density)
            pixmap.fill(Qt.GlobalColor.transparent)
            with QPainter(pixmap) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QBrush(QColor(color)), 1.65, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                for stroke in STROKES[key]:
                    painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in stroke]))
                if key in {"chd", "iso"}:
                    painter.drawEllipse(QRectF(2.5, 2.5, 15, 15))
            icon.addPixmap(pixmap, mode)
    return icon
