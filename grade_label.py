from math import cos, hypot, radians, sin
from qgis.gui import QgsVertexMarker
from qgis.PyQt.QtGui import QColor, QBrush, QPen
from qgis.PyQt.QtWidgets import QGraphicsRectItem, QGraphicsSimpleTextItem


def grade_label(canvas, point, grade, colour, tangent=None):
    marker = QgsVertexMarker(canvas)
    marker.setCenter(point)
    marker.setIconType(QgsVertexMarker.IconType.ICON_NONE if tangent else QgsVertexMarker.IconType.ICON_CIRCLE)
    marker.setIconSize(4)
    marker.setColor(colour)
    marker.setZValue(1000)
    box = QGraphicsRectItem(marker)
    label = QGraphicsSimpleTextItem(f"{grade:+.1f}%", box)
    label.setBrush(QBrush(QColor("#791021")))
    rect = label.boundingRect().adjusted(-3, -1, 3, 1)
    box.setRect(rect)
    box.setBrush(QBrush(QColor(255, 255, 255, 235)))
    box.setPen(QPen(colour))
    if tangent:
        a, b = tangent
        east, north = b.x()-a.x(), b.y()-a.y()
        angle = radians(canvas.rotation())
        dx = east*cos(angle) + north*sin(angle)
        dy = east*sin(angle) - north*cos(angle)
        length = hypot(dx, dy)
        nx, ny = (dy/length, -dx/length) if length else (0, -1)
        if ny > 0 or (ny == 0 and nx < 0):
            nx, ny = -nx, -ny
        # Allow for the full box projected onto the normal, plus a clear gap.
        distance = 14 + (abs(nx)*rect.width()+abs(ny)*rect.height())/2
        box.setPos(nx*distance-rect.center().x(), ny*distance-rect.center().y())
    else:
        box.setPos(9 if grade > 0 else -rect.width()-5, -rect.height()/2)
    return marker
