from bisect import bisect_left
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QPainter, QPainterPath, QPen
from qgis.PyQt.QtWidgets import QWidget


class Profile(QWidget):
    moved = pyqtSignal(int, float, bool)
    windowChanged = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(370, 200)
        self.road = None
        self.active = None
        self.focus_section = None
        self.window = None
        self.pan_origin = None
        self.setToolTip("Scroll to zoom at the pointer. Middle-drag to pan. Drag a station with the left button.")

    def plot(self):
        bottom_margin = 2 * self.fontMetrics().height() + 12
        return QRectF(55, 20, self.width()-85, self.height()-20-bottom_margin)

    def limits(self):
        return self.window or (0, self.road.length)

    def set_window(self, start, span):
        span = min(span, self.road.length)
        start = max(0, min(self.road.length-span, start))
        self.window = (start, start+span) if span < self.road.length else None
        self.windowChanged.emit()
        self.update()

    def zoom(self, factor, fraction=0.5):
        if self.road and self.active is None:
            start, end = self.limits()
            span = min(self.road.length, max(min(1, self.road.length), (end-start)*factor))
            self.set_window(start+fraction*(end-start-span), span)

    def x(self, station):
        start, end = self.limits()
        return self.plot().left() + (station-start)/(end-start)*self.plot().width()

    def marker_indices(self):
        start, end = self.limits()
        visible = []
        for i, s in enumerate(self.road.stations[1:-1], 1):
            if start <= s <= end:
                if visible and self.x(s)-self.x(self.road.stations[visible[-1]]) < 22:
                    previous = visible[-1]
                    if i == self.active or (i in self.road.breaks and previous not in self.road.breaks and previous != self.active):
                        visible[-1] = i
                else:
                    visible.append(i)
        return visible

    def wheelEvent(self, event):
        position = event.position()
        if self.road and self.plot().contains(position):
            fraction = (position.x()-self.plot().left())/self.plot().width()
            self.zoom(0.75 ** (event.angleDelta().y()/120), fraction)
            event.accept()
        else:
            event.ignore()

    def draw_chainage_axis(self, painter, area):
        metrics = painter.fontMetrics()
        baseline = area.bottom() + 6 + metrics.ascent()
        start, end = self.limits()
        stations = [start] + [s for s in self.road.stations if start < s < end] + [end]

        def label(index):
            caption = f"{stations[index]:.1f}".rstrip("0").rstrip(".")
            width = metrics.horizontalAdvance(caption)
            left = max(2, min(self.x(stations[index])-width/2, self.width()-width-2))
            return caption, left, left+width

        # Reserve space for the endpoints and the station being dragged.
        priority = [0, len(stations)-1]
        active = None
        if self.active is not None and self.road.stations[self.active] in stations:
            active = stations.index(self.road.stations[self.active])
            priority.insert(0, active)
        reserved = []
        last_right = -100
        for i in priority + list(range(1, len(stations)-1)):
            if i == active and reserved:
                continue
            caption, left, right = label(i)
            if left < last_right + 7 or any(left < end+7 and right > start-7 for start,end in reserved):
                continue
            if i in priority:
                reserved.append((left, right))
            else:
                last_right = right
            painter.setPen(QColor("#b65924" if i == active else "#46534e"))
            x = self.x(stations[i])
            painter.drawLine(QPointF(x, area.bottom()), QPointF(x, area.bottom()+4))
            painter.drawText(QPointF(left, baseline), caption)
        painter.setPen(QColor("#46534e"))
        title = "Chainage (m)"
        painter.drawText(QPointF(area.center().x()-metrics.horizontalAdvance(title)/2,
                                 baseline+metrics.height()+2), title)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        if not self.road:
            painter.drawText(20, 40, "Select a road and analyse it to view the ground profile.")
            return
        area = self.plot()
        start, end = self.limits()
        profile = self.road.profile
        # Include adjacent samples so the line continues to both plot edges.
        profile = profile[max(0, bisect_left(profile, (start,))-1):
                          bisect_left(profile, (end,))+1]
        values = [z for _, z in profile if z is not None]
        low, high = (min(values), max(values)) if values else (0, 1)
        if high-low < 0.01:
            low, high = low-0.5, high+0.5
        if self.focus_section is not None:
            a, b = self.road.stations[self.focus_section:self.focus_section+2]
            painter.fillRect(area.intersected(QRectF(self.x(a), area.top(), self.x(b)-self.x(a), area.height())), QColor("#e5f1ec"))
        painter.setPen(QColor("#46534e"))
        painter.drawRect(area)
        painter.drawText(2, int(area.top()+10), f"{high:.1f}")
        painter.drawText(2, int(area.bottom()), f"{low:.1f}")
        painter.drawText(4, 14, "Elev. (m)")
        self.draw_chainage_axis(painter, area)
        path = QPainterPath()
        restart = True
        for distance, z in profile:
            if z is None:
                restart = True
                continue
            point = QPointF(self.x(distance), area.bottom()-(z-low)/(high-low)*area.height())
            if restart:
                path.moveTo(point)
            else:
                path.lineTo(point)
            restart = False
        painter.setPen(QPen(QColor("#15634e"), 2))
        painter.save()
        painter.setClipRect(area)
        painter.drawPath(path)
        painter.restore()
        for i in self.marker_indices():
            x = self.x(self.road.stations[i])
            detected = i in self.road.breaks
            painter.setPen(QColor("#b65924" if detected or i == self.active else "#94aaa0"))
            painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            if detected:
                painter.fillRect(QRectF(x-4, area.top()-4, 8, 8), QColor("#b65924"))
            else:
                painter.drawEllipse(QPointF(x, area.top()), 3, 3)

    def mousePressEvent(self, event):
        if self.road and event.button() == Qt.MouseButton.MiddleButton:
            self.pan_origin = (event.pos().x(), self.limits())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if not self.road or event.button() != Qt.MouseButton.LeftButton or len(self.road.stations) < 3:
            return
        x = event.pos().x()
        indices = self.marker_indices()
        if not indices:
            return
        i = min(indices, key=lambda n: abs(self.x(self.road.stations[n])-x))
        if abs(self.x(self.road.stations[i])-x) <= 7:
            self.active = i
            self.moved.emit(i, self.road.stations[i], False)
            self.update()

    def drag(self, event, final):
        if self.active is None:
            return
        i = self.active
        a, b = self.road.stations[i-1], self.road.stations[i+1]
        gap = min(0.1, (b-a)/4)
        start, end = self.limits()
        distance = start+(event.pos().x()-self.plot().left()) / self.plot().width() * (end-start)
        low, high = a+gap, b-gap
        if self.road.minimum is not None:
            low = max(a+self.road.minimum, b-self.road.maximum)
            high = min(b-self.road.minimum, a+self.road.maximum)
        self.moved.emit(i, max(low, min(high, distance)), final)
        if final:
            self.active = None
        self.update()

    def mouseMoveEvent(self, event):
        if self.pan_origin:
            x, (a,b) = self.pan_origin
            self.set_window(a+(x-event.pos().x())*(b-a)/self.plot().width(), b-a)
            return
        self.drag(event, False)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            if self.pan_origin:
                self.mouseMoveEvent(event)
            self.pan_origin = None
            self.unsetCursor()
            return
        self.drag(event, True)
