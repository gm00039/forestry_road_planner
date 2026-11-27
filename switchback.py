from math import atan2, degrees, radians, sin, cos
from itertools import groupby

from qgis.core import (
    Qgis,
    QgsApplication, QgsCoordinateTransform, QgsCsException, QgsFeature, QgsGeometry,
    QgsPointXY, QgsProject, QgsVectorLayer,
)
from qgis.gui import QgsCollapsibleGroupBox, QgsMapLayerComboBox, QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox, QDockWidget, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout, QWidget,
)

from .grade_label import grade_label
from .curve import Evaluation, Turn
from .model import DEMSampler
from .sites import SiteSearch, measure


def grade_colour(grade, limit):
    if grade is None:
        return QColor("#797d82")
    excess = abs(grade)-limit
    if excess <= 1e-8:
        return QColor("#20804d")
    # Fixed scale shared by all candidates, rounded to quarter-point colour steps.
    t = round(min(1, excess/5)*20)/20
    return QColor.fromRgbF(1-.35*t, .72*(1-t)+.04*t, .10)


class Placement(QgsMapTool):
    def __init__(self, dock):
        super().__init__(dock.canvas)
        self.dock = dock
        self.drag = None

    def canvasPressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        p = self.dock.work_point(event.mapPoint())
        if p is None:
            return
        d = self.dock
        if d.phase == "entry":
            d.entry = p
            d.phase = "bearing"
            d.prompt.setText("Click along the incoming direction of travel.")
        elif d.phase == "bearing":
            if p.distance(d.entry) < .01:
                return
            d.set_heading(p)
            d.phase = "sweep"
            d.prompt.setText("Move around the turn and click to set the exit.")
        elif d.phase == "sweep":
            d.set_sweep(p)
            d.phase = "ready"
            d.prompt.setText("Drag to move the curve. Adjust bearing to rotate. Hover to inspect grade.")
        elif d.phase == "ready":
            self.drag = (p, d.entry)
        d.schedule()

    def canvasMoveEvent(self, event):
        d = self.dock
        if d.entry is None:
            return
        p = d.work_point(event.mapPoint())
        if p is None:
            return
        if d.phase == "bearing":
            d.set_heading(p)
        elif d.phase == "sweep":
            d.set_sweep(p)
        elif self.drag:
            origin, entry = self.drag
            d.entry = QgsPointXY(entry.x()+p.x()-origin.x(), entry.y()+p.y()-origin.y())
        else:
            d.inspect(p)
            return
        d.schedule()

    def canvasReleaseEvent(self,event):
        if self.drag and event.button() == Qt.MouseButton.LeftButton:
            self.canvasMoveEvent(event)
            self.drag = None

    def deactivate(self):
        self.drag = None
        super().deactivate()


class SwitchbackDock(QDockWidget):
    def __init__(self, iface):
        super().__init__("Switchback Planner", iface.mainWindow())
        self.setObjectName("ForestrySwitchbackDock")
        self.canvas = iface.mapCanvas()
        self.tool = Placement(self)
        self.previous = None
        self.entry = self.crs = self.sampler = self.kept = self.result = None
        self.kept_result = None
        self.phase = "entry"
        self.bands = []
        self.site_search = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        form = QFormLayout()
        layout.addLayout(form)
        self.dem = QgsMapLayerComboBox()
        self.dem.setFilters(Qgis.LayerFilter.RasterLayer)
        form.addRow("Ground DEM (band 1, elevations in m)", self.dem)
        self.settings = QgsCollapsibleGroupBox("Curve settings")
        self.settings.setSaveCollapsedState(False)
        self.settings.setCollapsed(False)
        layout.addWidget(self.settings)
        form = QFormLayout(self.settings)
        def number(label, low, high, value, unit):
            box = QDoubleSpinBox()
            box.setRange(low, high)
            box.setDecimals(1)
            box.setSuffix(unit)
            box.setValue(value)
            form.addRow(label, box)
            box.valueChanged.connect(self.schedule)
            return box
        self.radius = number("Centreline radius", 2, 250, 20, " m")
        self.heading = number("Incoming grid bearing", 0, 360, 0, "°")
        self.side = QComboBox()
        self.side.addItems(["Right", "Left"])
        form.addRow("Turn direction", self.side)
        self.side.currentIndexChanged.connect(self.schedule)
        self.sweep = number("Turn angle", 5, 300, 180, "°")
        self.tangent = number("Approach length at each end", 0, 200, 20, " m")
        self.window = number("Grade-check distance", 1, 100, 10, " m")
        self.limit = number("Ground-grade limit (both directions)", 0, 100, 8, "%")
        actions = QHBoxLayout()
        layout.addLayout(actions)
        place = QPushButton("Place curve")
        place.clicked.connect(self.place)
        self.pin = QPushButton("Pin reference curve")
        self.pin.setCheckable(True)
        self.pin.clicked.connect(self.keep)
        export = QPushButton("Create temporary line layer")
        export.clicked.connect(self.export)
        for button in (place,self.pin,export):
            actions.addWidget(button)
        self.manual_buttons = (self.pin,export)
        for control in (self.radius,self.sweep,self.limit):
            control.valueChanged.connect(self.settings_title)
        self.settings.collapsedStateChanged.connect(self.settings_title)
        self.prompt = QLabel("Choose a DEM and place the beginning of the circular curve.")
        self.summary = QLabel()
        self.detail = QLabel()
        legend = QLabel('<span style="color:#20804d">● Within limit</span>　'
                        '<span style="color:#b47a00">● Over</span> → '
                        '<span style="color:#ba470b">● +2.5 points</span> → '
                        '<span style="color:#a60a19">● +5 or more</span>　● NoData')
        for label in (legend,self.prompt,self.summary,self.detail):
            label.setWordWrap(True)
            layout.addWidget(label)
        self.manual_info = (legend,self.prompt,self.summary,self.detail)
        self.inspecting = False
        self.find_sites = QPushButton(QgsApplication.getThemeIcon("/mActionZoomToLayer.svg"),
                                      "Find switchback sites…")
        self.find_sites.clicked.connect(self.open_site_search)
        layout.addWidget(self.find_sites)
        self.site_search = SiteSearch(self,layout)
        self.dem.layerChanged.connect(self.reset)
        self.visibilityChanged.connect(self.visibility)
        self.canvas.destinationCrsChanged.connect(self.reset)

    def open_site_search(self):
        self.site_search.show()
        self.site_search.raise_()

    def settings_title(self,*_):
        title = "Curve settings"
        if self.settings.isCollapsed():
            title += f"   R {self.radius.value():g} m · {self.sweep.value():g}° · target {self.limit.value():g}%"
        self.settings.setTitle(title)

    def mode(self, inspecting):
        self.inspecting = inspecting
        for widget in self.manual_info:
            widget.setVisible(not inspecting)
        for button in self.manual_buttons:
            button.setEnabled(not inspecting)
        for band in self.bands:
            band.setVisible(not inspecting and self.isVisible())
        if inspecting:
            self.release_tool()

    def reset(self,*_):
        if not self.inspecting:
            self.site_search.profile.site = None
            self.site_search.profile.update()
        self.release_tool()
        self.timer.stop()
        self.clear_bands()
        self.entry = self.crs = self.sampler = self.result = self.kept = self.kept_result = None
        self.pin.setChecked(False)
        self.summary.clear()
        self.detail.clear()
        self.prompt.setText("Choose Place curve to start.")

    def release_tool(self):
        if self.canvas.mapTool() == self.tool:
            self.canvas.unsetMapTool(self.tool)
            if self.previous:
                self.canvas.setMapTool(self.previous)
        self.previous = None

    def visibility(self,visible):
        if not visible:
            self.site_search.hide()
            self.site_search.stop()
            self.release_tool()
        elif self.inspecting and self.site_search.layer:
            self.site_search.activate_pick()
        elif self.entry is not None:
            self.activate()
        for band in self.bands:
            band.setVisible(visible and not self.inspecting)

    def dispose(self):
        if self.site_search:
            self.site_search.close()
            self.site_search.stop()
            QgsProject.instance().layersWillBeRemoved.disconnect(self.site_search.layers_removed)
            QgsProject.instance().layersAdded.disconnect(self.site_search.sync_layers)
            QgsProject.instance().layersRemoved.disconnect(self.site_search.sync_layers)
            if self.site_search.layer:
                self.site_search.disconnect_results()
        self.visibilityChanged.disconnect(self.visibility)
        self.canvas.destinationCrsChanged.disconnect(self.reset)
        self.reset()

    def activate(self):
        if self.canvas.mapTool() != self.tool:
            self.previous = self.canvas.mapTool()
            self.canvas.setMapTool(self.tool)

    def place(self):
        dem = self.dem.currentLayer()
        if not dem or not dem.isValid() or not dem.crs().isValid():
            self.prompt.setText("Choose a valid DEM with a known CRS.")
            return
        self.crs = next((c for c in (self.canvas.mapSettings().destinationCrs(), dem.crs())
                         if c.isValid() and not c.isGeographic() and c.mapUnits()==Qgis.DistanceUnit.Meters),None)
        if self.crs is None:
            self.prompt.setText("Use a projected metre CRS for the project or DEM.")
            return
        self.site_search.leave_inspection()
        self.mode(False)
        self.sampler = DEMSampler(dem,self.crs)
        self.entry = self.result = None
        self.phase = "entry"
        self.detail.clear()
        self.refresh()
        self.activate()
        self.prompt.setText("Click the beginning of the circular curve on the map.")

    def work_point(self,p):
        try:
            return QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(),self.crs,
                                          QgsProject.instance()).transform(p)
        except QgsCsException:
            self.prompt.setText("Coordinate transformation failed at this location.")
            return None

    def set_heading(self,p):
        self.heading.setValue(degrees(atan2(p.x()-self.entry.x(),p.y()-self.entry.y()))%360)

    def set_sweep(self,p):
        sign = 1 if self.side.currentIndex()==0 else -1
        b = radians(self.heading.value())
        dx,dy = p.x()-self.entry.x(),p.y()-self.entry.y()
        along = dx*sin(b)+dy*cos(b)
        inward = sign*(dx*cos(b)-dy*sin(b))
        angle = degrees(atan2(along,self.radius.value()-inward))%360
        self.sweep.setValue(max(5,min(300,angle)))

    def schedule(self,*_):
        if self.crs and not self.timer.isActive():
            self.timer.start(45)

    def evaluate(self,turn):
        def height(p):
            return self.sampler.interpolated_height(self.sampler.to_dem.transform(p))
        return Evaluation(turn,self.window.value(),height)

    def clear_bands(self):
        for band in self.bands:
            self.canvas.scene().removeItem(band)
        self.bands.clear()

    def draw(self,points,colour,width,style=Qt.PenStyle.SolidLine):
        band = QgsRubberBand(self.canvas,Qgis.GeometryType.Line)
        band.setColor(colour)
        band.setWidth(width)
        band.setLineStyle(style)
        band.setToGeometry(QgsGeometry.fromPolylineXY(points),self.crs)
        band.setVisible(self.isVisible() and not self.inspecting)
        self.bands.append(band)

    def refresh(self):
        self.timer.stop()
        self.clear_bands()
        self.result = None
        lines = []
        try:
            if self.kept:
                if self.kept_result is None or self.kept_window != self.window.value():
                    self.kept_result = self.evaluate(self.kept)
                    self.kept_window = self.window.value()
                self.render(self.kept_result,True)
                lines.append(self.describe("Reference (dashed)",self.kept_result))
            if self.entry is not None:
                sign = 1 if self.side.currentIndex()==0 else -1
                turn = Turn(self.entry,self.heading.value(),self.radius.value(),
                            sign*self.sweep.value(),self.tangent.value())
                self.result = self.evaluate(turn)
                self.render(self.result,False)
                if not self.inspecting and self.phase=="ready":
                    bounds = self.result.geometry.boundingBox().buffered(1)
                    self.site_search.profile.site = measure(turn,bounds,lambda p:
                        self.sampler.interpolated_height(self.sampler.to_dem.transform(p)),float("-inf"))
                    self.site_search.profile.update()
                lines.append(self.describe("Current",self.result))
        except QgsCsException:
            lines.append("Coordinate transformation failed. Check the project and DEM coordinate systems.")
        self.summary.setText("\n".join(lines))

    def render(self,result,kept):
        start = 0
        colours = [grade_colour(r.grade,self.limit.value()) for r in result.readings]
        for i, colour in enumerate(colours):
            if i+1==len(colours) or colours[i+1]!=colour:
                self.draw(result.points[start:i+2],colour,3 if kept else 5,
                          Qt.PenStyle.DashLine if kept else Qt.PenStyle.SolidLine)
                start = i+1
        if not kept:
            self.label_red_sections(result, colours)
        if not kept and result.worst is not None:
            r = result.readings[result.worst]
            marker = QgsRubberBand(self.canvas,Qgis.GeometryType.Point)
            marker.setIcon(QgsRubberBand.IconType.ICON_CIRCLE)
            marker.setIconSize(10)
            marker.setColor(QColor("#212121"))
            marker.setToGeometry(QgsGeometry.fromPointXY(result.turn.point((r.start+r.end)/2)),self.crs)
            marker.setVisible(self.isVisible() and not self.inspecting)
            self.bands.append(marker)

    def label_red_sections(self, result, colours):
        red = grade_colour(self.limit.value()+5, self.limit.value())

        def direction(index):
            if colours[index] == red:
                return 1 if result.readings[index].grade > 0 else -1
            return 0

        transform = QgsCoordinateTransform(self.crs, self.canvas.mapSettings().destinationCrs(),
                                           QgsProject.instance())
        for sign, indices in groupby(range(len(colours)), direction):
            if not sign:
                continue
            peak = max(indices, key=lambda i: abs(result.readings[i].grade))
            station = (result.stations[peak]+result.stations[peak+1])/2
            point = transform.transform(result.turn.point(station))
            marker = grade_label(self.canvas, point, result.readings[peak].grade, red)
            marker.setVisible(self.isVisible() and not self.inspecting)
            self.bands.append(marker)

    def describe(self,name,result):
        over, missing = result.lengths(self.limit.value())
        worst = "unavailable"
        if result.worst is not None:
            r = result.readings[result.worst]
            worst = f"{r.grade:+.1f}% at {r.start:.1f}–{r.end:.1f} m"
        return (f"{name} · R {result.turn.radius:g} m · worst {worst} · "
                f"approx. {over:.1f} m over limit · {missing:.1f} m unassessed")

    def inspect(self,p):
        if not self.result:
            return
        geom = QgsGeometry.fromPointXY(p)
        if self.result.geometry.distance(geom)>max(1,self.radius.value()/4):
            self.detail.clear()
            return
        from bisect import bisect_right
        s = self.result.geometry.lineLocatePoint(geom)
        i = min(len(self.result.readings)-1,max(0,bisect_right(self.result.stations,s)-1))
        r = self.result.readings[i]
        self.detail.setText("Insufficient DEM coverage or check length" if r.grade is None else
                            f"{r.start:.1f}–{r.end:.1f} m · {r.grade:+.1f}% · "
                            f"{max(0,abs(r.grade)-self.limit.value()):.1f} points over limit")

    def keep(self, checked=True):
        if not checked:
            self.kept = self.kept_result = None
            self.refresh()
            return
        self.refresh()
        if self.result and self.phase=="ready":
            self.pin.setChecked(True)
            self.kept = self.result.turn
            self.kept_result = self.result
            self.kept_window = self.window.value()
            self.refresh()
        else:
            self.pin.setChecked(False)
            self.prompt.setText("Finish placing the curve before keeping a candidate.")

    def export(self):
        self.refresh()
        if not self.result or self.phase!="ready":
            self.prompt.setText("Finish placing the curve before adding its centreline.")
            return
        layer = QgsVectorLayer("LineString", "Switchback centreline", "memory")
        layer.setCrs(self.crs)
        feature = QgsFeature()
        feature.setGeometry(self.result.geometry)
        ok,_ = layer.dataProvider().addFeatures([feature])
        if ok:
            layer.updateExtents()
            QgsProject.instance().addMapLayer(layer)
            layer.selectAll()
            self.prompt.setText("Centreline added as a temporary line layer.")
