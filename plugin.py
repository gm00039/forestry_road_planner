import math
from itertools import groupby
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateTransform, QgsCsException, QgsGeometry, QgsLineSymbol, QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol, QgsPointXY, QgsProject, QgsUnitTypes,
)
from qgis.gui import QgsMapLayerComboBox, QgsRubberBand
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor, QIcon
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QDockWidget, QDoubleSpinBox, QFormLayout,
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget, QScrollBar,
)

try:
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt 5
    from qgis.PyQt.QtWidgets import QAction

from .model import Road
from .grade_label import grade_label
from .profile import Profile
from .switchback import SwitchbackDock


def percent(value):
    return "NoData" if value is None else f"{value:+.1f}%"


def visible_chainage(line, footprint):
    """Walk in road order so repeated visits to the same location stay distinct."""
    bounds = footprint.boundingBox()
    vertices = line.asPolyline()
    distance = 0.0
    first = last = None
    for a, b in zip(vertices, vertices[1:]):
        length = a.distance(b)
        if length:
            segment = QgsGeometry.fromPolylineXY([a, b])
            if bounds.intersects(segment.boundingBox()):
                clipped = segment.intersection(footprint)
                for vertex in clipped.vertices():
                    along = distance + min(length, math.hypot(vertex.x()-a.x(), vertex.y()-a.y()))
                    first = along if first is None else min(first, along)
                    last = along if last is None else max(last, along)
        distance += length
    if first is not None and last-first > 1e-7:
        scale = line.length()/distance
        return first*scale, min(line.length(), last*scale)


class RoadPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.planner = None

    def initGui(self):
        icon = QIcon(str(Path(__file__).with_name("icon.png")))
        self.action = QAction(icon, "Gradient Checker", self.iface.mainWindow())
        self.action.triggered.connect(self.show)
        self.iface.addPluginToMenu("Forestry Road Planner", self.action)
        self.iface.addToolBarIcon(self.action)
        curve_icon = QIcon(str(Path(__file__).with_name("switchback.png")))
        self.switch_action = QAction(curve_icon,
                                     "Switchback Planner", self.iface.mainWindow())
        self.switch_action.triggered.connect(self.show_planner)
        self.iface.addPluginToMenu("Forestry Road Planner", self.switch_action)
        self.iface.addToolBarIcon(self.switch_action)

    def show_planner(self):
        if self.planner is None:
            self.planner = SwitchbackDock(self.iface)
            self.planner.setWindowIcon(self.switch_action.icon())
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.planner)
        self.planner.show()
        self.planner.raise_()

    def show(self):
        if self.dock is None:
            self.dock = RoadDock(self.iface)
            self.dock.setWindowIcon(self.action.icon())
            self.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock)
        self.dock.show()
        self.dock.raise_()

    def unload(self):
        self.iface.removeToolBarIcon(self.switch_action)
        self.iface.removePluginMenu("Forestry Road Planner", self.switch_action)
        self.switch_action.deleteLater()
        if self.planner:
            self.planner.dispose()
            self.iface.removeDockWidget(self.planner)
            self.planner.deleteLater()
            self.planner = None
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginMenu("Forestry Road Planner", self.action)
        self.action.deleteLater()
        if self.dock:
            self.dock.dispose()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None


class RoadDock(QDockWidget):
    def __init__(self, iface):
        super().__init__("Gradient Checker", iface.mainWindow())
        self.setObjectName("ForestryRoadGradientDock")
        self.iface = iface
        self.road = None
        self.band = QgsRubberBand(iface.mapCanvas(), Qgis.GeometryType.Line)
        self.band.setColor(QColor(225, 112, 32, 205))
        self.band.setWidth(4)
        self.matches = QgsRubberBand(iface.mapCanvas(), Qgis.GeometryType.Line)
        self.matches.setColor(QColor("#d32f53"))
        self.matches.setWidth(7)
        self.grade_labels = []
        iface.mapCanvas().destinationCrsChanged.connect(self.refresh_filter)
        iface.mapCanvas().rotationChanged.connect(self.refresh_filter)
        self.matches.setZValue(self.band.zValue()-1)
        self.arrows = QgsRubberBand(iface.mapCanvas(), Qgis.GeometryType.Line)
        markers = QgsMarkerLineSymbolLayer(True, 24)
        markers.setSubSymbol(QgsMarkerSymbol.createSimple({
            "name": "filled_arrowhead", "size": "4", "color": "#174c40",
            "outline_color": "white", "outline_width": "0.3",
        }))
        self.arrows.setSymbol(QgsLineSymbol([markers]))
        self.arrows.setZValue(self.band.zValue() + 1)
        self.visibilityChanged.connect(self.visibility)
        panel = QWidget()
        self.setWidget(panel)
        layout = QVBoxLayout(panel)
        form = QFormLayout()
        layout.addLayout(form)
        self.line = QgsMapLayerComboBox()
        self.line.setFilters(Qgis.LayerFilter.LineLayer)
        self.dem = QgsMapLayerComboBox()
        self.dem.setFilters(Qgis.LayerFilter.RasterLayer)
        form.addRow("Road layer (one selected feature)", self.line)
        dem_row = QHBoxLayout()
        dem_row.addWidget(self.dem, 1)
        self.pixel_size = QLabel()
        dem_row.addWidget(self.pixel_size)
        form.addRow("Ground DEM (band 1, elevations in m)", dem_row)
        self.dem.layerChanged.connect(self.show_pixel_size)
        self.show_pixel_size(self.dem.currentLayer())
        self.interval = self.distance_box(50)
        self.reach = self.distance_box(15)
        self.smart = QCheckBox("Smart stations")
        form.addRow(self.smart)
        interval_label = QLabel("Initial station interval")
        form.addRow(interval_label, self.interval)
        self.minimum = self.distance_box(5)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.1, 1000)
        self.threshold.setValue(5)
        self.threshold.setSuffix(" percentage points")
        for caption, box in (("Minimum section length", self.minimum),
                             ("Grade change", self.threshold)):
            label = QLabel(caption)
            form.addRow(label, box)
            box.hide()
            label.hide()
            self.smart.toggled.connect(box.setVisible)
            self.smart.toggled.connect(label.setVisible)
        self.smart.toggled.connect(lambda on: interval_label.setText(
            "Maximum station interval" if on else "Initial station interval"))
        form.addRow("Side-slope reach on each side", self.reach)
        run = QPushButton("Analyse selected road")
        run.clicked.connect(self.analyse)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addWidget(run, 1)
        self.reverse_button = QPushButton("Reverse direction")
        self.reverse_button.setEnabled(False)
        self.reverse_button.setToolTip("Start chainage at the opposite end of the analysed road.")
        self.reverse_button.clicked.connect(self.reverse_direction)
        actions.addWidget(self.reverse_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.profile = Profile()
        self.profile.moved.connect(self.move_station)
        profile_page = QWidget()
        profile_layout = QVBoxLayout(profile_page)
        controls = QHBoxLayout()
        for caption, factor in (("Zoom in", 0.5), ("Zoom out", 2), ("Full road", float("inf"))):
            button = QPushButton(caption)
            button.clicked.connect(lambda checked=False, f=factor: self.profile.zoom(f))
            controls.addWidget(button)
        self.map_extent_button = QPushButton("Zoom to map extent")
        self.map_extent_button.setToolTip("Fit the profile to the road visible in the current map view.")
        self.map_extent_button.setEnabled(False)
        self.map_extent_button.clicked.connect(self.zoom_to_map_extent)
        controls.addWidget(self.map_extent_button)
        controls.addStretch()
        profile_layout.addLayout(controls)
        profile_layout.addWidget(self.profile)
        self.chainage_scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.chainage_scroll.setAccessibleName("Pan along road chainage")
        self.chainage_scroll.setToolTip("Drag to browse the road at the current zoom.")
        self.chainage_scroll.setRange(0, 0)
        self.chainage_scroll.setEnabled(False)
        profile_layout.addWidget(self.chainage_scroll)
        self.chainage_scroll.valueChanged.connect(self.pan_to_chainage)
        self.profile.windowChanged.connect(self.sync_chainage_scroll)
        self.tabs.addTab(profile_page, "Profile")
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["From (m)", "To (m)", "Length (m)", "Road grade", "LSS1", "LSS2", "RSS1", "RSS2"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.currentCellChanged.connect(self.select_row)
        table_page = QWidget()
        table_layout = QVBoxLayout(table_page)
        filters = QHBoxLayout()
        self.grade_limit = QDoubleSpinBox()
        self.grade_limit.setRange(0, 10000)
        self.grade_limit.setDecimals(1)
        self.grade_limit.setSuffix("%")
        self.grade_limit.setValue(10)
        self.direction = QComboBox()
        self.direction.addItems(["Either direction", "Uphill", "Downhill"])
        self.filter_button = QPushButton("Highlight matches")
        self.filter_button.setCheckable(True)
        self.filter_button.setEnabled(False)
        self.filter_count = QLabel()
        for widget in (QLabel("Road grade over"), self.grade_limit, self.direction,
                       self.filter_button, self.filter_count):
            filters.addWidget(widget)
        filters.addStretch()
        self.table_extent = QPushButton("Zoom to map extent")
        self.table_extent.setCheckable(True)
        self.table_extent.setEnabled(False)
        self.table_extent.toggled.connect(self.table_map_extent)
        filters.addWidget(self.table_extent)
        self.table_footprint = None
        table_layout.addLayout(filters)
        table_layout.addWidget(self.table)
        self.tabs.addTab(table_page, "Table")
        self.filter_button.toggled.connect(self.refresh_filter)
        self.grade_limit.valueChanged.connect(self.refresh_filter)
        self.direction.currentIndexChanged.connect(self.refresh_filter)
        self.status = QLabel("Select one road feature in QGIS, choose the DEM, then analyse.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        for signal in (self.line.layerChanged, self.dem.layerChanged, self.interval.valueChanged,
                       self.reach.valueChanged, self.smart.toggled, self.minimum.valueChanged,
                       self.threshold.valueChanged):
            signal.connect(self.clear)
        QgsProject.instance().layersWillBeRemoved.connect(self.removing)

    def show_pixel_size(self, raster):
        caption = "Pixel size: —"
        if raster and raster.isValid() and raster.width() > 0 and raster.height() > 0:
            sizes = (abs(raster.rasterUnitsPerPixelX()), abs(raster.rasterUnitsPerPixelY()))
            if all(math.isfinite(size) and size > 0 for size in sizes):
                unit = QgsUnitTypes.toAbbreviatedString(raster.crs().mapUnits())
                dimensions = [f"{size:.2f}".rstrip("0").rstrip(".") if size >= 0.01
                              else f"{size:.3g}" for size in sizes]
                caption = f"Pixel size: {' × '.join(dimensions)} {unit}"
        self.pixel_size.setText(caption)

    @staticmethod
    def distance_box(default):
        box = QDoubleSpinBox()
        box.setRange(0.1, 100000)
        box.setDecimals(1)
        box.setSuffix(" m")
        box.setValue(default)
        return box

    def visibility(self, visible):
        for label in self.grade_labels:
            label.setVisible(visible)
        self.band.setVisible(visible and self.road is not None)
        self.arrows.setVisible(visible and self.road is not None)
        self.matches.setVisible(visible and self.filter_button.isChecked() and self.road is not None)

    def removing(self, ids):
        if self.road and self.road.dem.id() in ids:
            self.clear()

    def dispose(self):
        self.iface.mapCanvas().destinationCrsChanged.disconnect(self.refresh_filter)
        self.iface.mapCanvas().rotationChanged.disconnect(self.refresh_filter)
        self.clear_grade_labels()
        QgsProject.instance().layersWillBeRemoved.disconnect(self.removing)
        self.visibilityChanged.disconnect(self.visibility)
        self.iface.mapCanvas().scene().removeItem(self.band)
        self.iface.mapCanvas().scene().removeItem(self.arrows)
        self.iface.mapCanvas().scene().removeItem(self.matches)

    def sync_chainage_scroll(self):
        bar = self.chainage_scroll
        bar.blockSignals(True)
        try:
            if self.profile.window:
                start, end = self.profile.window
                fraction = (end-start)/self.road.length
                page = max(1, round(1_000_000*fraction))
                bar.setRange(0, max(1, 1_000_000-page))
                bar.setPageStep(page)
                bar.setSingleStep(max(1, page//10))
                bar.setValue(round(bar.maximum()*start/(self.road.length-(end-start))))
                bar.setEnabled(True)
            else:
                bar.setRange(0, 0)
                bar.setEnabled(False)
        finally:
            bar.blockSignals(False)

    def pan_to_chainage(self, value):
        if self.profile.window and self.chainage_scroll.maximum():
            start, end = self.profile.window
            span = end-start
            offset = (self.road.length-span)*value/self.chainage_scroll.maximum()
            self.profile.set_window(offset, span)

    def clear(self, *_):
        self.table_extent.setChecked(False)
        self.table_extent.setEnabled(False)
        self.map_extent_button.setEnabled(False)
        self.clear_grade_labels()
        self.reverse_button.setEnabled(False)
        self.road = self.profile.road = None
        self.profile.active = self.profile.focus_section = None
        self.profile.window = self.profile.pan_origin = None
        self.sync_chainage_scroll()
        self.profile.unsetCursor()
        self.profile.update()
        self.table.setRowCount(0)
        self.filter_button.setEnabled(False)
        self.matches.reset(Qgis.GeometryType.Line)
        self.filter_count.clear()
        self.arrows.reset(Qgis.GeometryType.Line)
        self.band.reset(Qgis.GeometryType.Line)
        self.status.setText("Select one road feature, then analyse with the current settings.")

    def analyse(self):
        self.clear()
        line, dem = self.line.currentLayer(), self.dem.currentLayer()
        if not line or not dem:
            self.status.setText("Choose a line layer and a ground DEM.")
            return
        try:
            self.road = Road(line, dem, self.interval.value(), self.reach.value(),
                             self.minimum.value() if self.smart.isChecked() else None,
                             self.threshold.value())
        except (ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        self.profile.road = self.road
        self.map_extent_button.setEnabled(True)
        self.table_extent.setEnabled(True)
        self.arrows.setToGeometry(self.road.geom, self.road.crs)
        self.reverse_button.setEnabled(True)
        self.table.setRowCount(len(self.road.rows))
        for i in range(len(self.road.rows)):
            self.write_row(i)
        self.table.resizeColumnsToContents()
        self.filter_button.setEnabled(True)
        self.refresh_filter()
        self.profile.update()
        self.status.setText(f"{len(self.road.rows)} sections. Drag an interior station on the profile to inspect adjoining grades.")
        if self.smart.isChecked():
            self.status.setText(f"{len(self.road.rows)} sections. {len(self.road.breaks)} suggested grade breaks (amber markers).")

    def map_footprint(self):
        settings = self.iface.mapCanvas().mapSettings()
        corners = [QgsPointXY(p.x(), p.y()) for p in settings.visiblePolygon()]
        footprint = QgsGeometry.fromPolygonXY([corners])
        if settings.destinationCrs() != self.road.crs:
            footprint = footprint.densifyByCount(16)
            try:
                footprint.transform(QgsCoordinateTransform(settings.destinationCrs(), self.road.crs,
                                                           QgsProject.instance()))
            except QgsCsException:
                self.status.setText("Could not transform the map extent to the road CRS.")
                return
        return footprint

    def table_map_extent(self, enabled):
        self.table_footprint = self.map_footprint() if enabled and self.road else None
        self.table_extent.setText("Show full table" if enabled else "Zoom to map extent")
        self.refresh_filter()
        self.table.scrollToTop()

    def zoom_to_map_extent(self):
        if not self.road:
            return
        footprint = self.map_footprint()
        if footprint is None:
            return
        limits = visible_chainage(self.road.geom, footprint)
        if limits is None:
            self.status.setText("No road length is visible in the current map extent.")
            return
        start, end = limits
        self.profile.set_window(start, end-start)
        self.status.setText(f"Profile fitted to visible chainage {start:.2f}–{end:.2f} m.")

    def reverse_direction(self):
        selected = self.profile.focus_section
        if self.profile.window:
            a, b = self.profile.window
            self.profile.set_window(self.road.length-b, b-a)
        self.road.reverse_direction()
        self.arrows.setToGeometry(self.road.geom, self.road.crs)
        self.profile.active = None
        for i in range(len(self.road.rows)):
            self.write_row(i)
        if selected is None:
            self.band.reset(Qgis.GeometryType.Line)
            self.table.setCurrentCell(-1, -1)
        else:
            row = len(self.road.rows) - 1 - selected
            self.table.setCurrentCell(row, 0)
            self.select_row(row)
        self.profile.update()
        self.status.setText("Direction reversed. Chainage starts at the opposite end.")
        self.refresh_filter()

    def clear_grade_labels(self):
        for label in self.grade_labels:
            self.iface.mapCanvas().scene().removeItem(label)
        self.grade_labels.clear()

    def refresh_filter(self, *_):
        self.clear_grade_labels()
        self.matches.reset(Qgis.GeometryType.Line)
        if not self.road:
            return
        enabled = self.filter_button.isChecked()
        self.filter_button.setText("Clear filter" if enabled else "Highlight matches")
        limit = self.grade_limit.value()
        mode = self.direction.currentText()
        indices = []
        for i, row in enumerate(self.road.rows):
            grade = row[3]
            match = False
            if enabled and grade is not None:
                value = {"Either direction": abs(grade), "Uphill": grade, "Downhill": -grade}[mode]
                match = value > limit
            in_extent = True
            if self.table_footprint is not None:
                section = QgsGeometry(self.road.geom.constGet().curveSubstring(row[0],row[1]))
                in_extent = section.intersection(self.table_footprint).length()>0
            if match and in_extent:
                indices.append(i)
            self.table.setRowHidden(i, not in_extent or (enabled and not match))
        self.filter_count.setText(f"{len(indices)} of {len(self.road.rows)}" if enabled else "")
        if enabled:
            focus = self.profile.focus_section
            if focus is None or self.table.isRowHidden(focus):
                self.table.setCurrentCell(-1, -1)
                self.profile.focus_section = None
                self.band.reset(Qgis.GeometryType.Line)
                self.profile.update()
        parts = []
        for _, group in groupby(enumerate(indices), key=lambda item: item[1]-item[0]):
            run = [i for _, i in group]
            start = self.road.stations[run[0]]
            end = self.road.stations[run[-1]+1]
            parts.append(QgsGeometry(self.road.geom.constGet().curveSubstring(start, end)))
        if parts:
            self.matches.setToGeometry(QgsGeometry.collectGeometry(parts), self.road.crs)
            self.matches.setVisible(self.isVisible())
            canvas = self.iface.mapCanvas()
            transform = QgsCoordinateTransform(self.road.crs, canvas.mapSettings().destinationCrs(), QgsProject.instance())
            colour = QColor("#d32f53")
            for i in indices:
                start, end, _, grade = self.road.rows[i][:4]
                try:
                    mid = (start + end) / 2
                    step = min(0.5, (end-start)/2)
                    centre = transform.transform(self.road.point(mid))
                    tangent = tuple(transform.transform(self.road.point(s)) for s in (mid-step, mid+step))
                except QgsCsException:
                    continue
                label = grade_label(canvas, centre, grade, colour, tangent)
                label.setVisible(self.isVisible())
                self.grade_labels.append(label)

    def write_row(self, i):
        start, end, run, grade, left, right = self.road.rows[i]
        def side(segments):
            cells = ["NoData" if value is None else f"{round(value):+d}% over {round(width)} m"
                     for value, width in segments]
            return cells + [""] * (2-len(cells))
        values = [f"{s:.2f}" for s in (start, end, run)] + [percent(grade), *side(left), *side(right)]
        for col, value in enumerate(values):
            self.table.setItem(i, col, QTableWidgetItem(value))

    def highlight(self, start, end):
        geometry = self.road.geom.constGet().curveSubstring(start, end)
        self.band.setToGeometry(QgsGeometry(geometry), self.road.crs)

    def select_row(self, row, *_):
        if self.road and 0 <= row < len(self.road.rows):
            self.profile.focus_section = row
            self.highlight(*self.road.stations[row:row+2])
            self.profile.update()

    def move_station(self, i, distance, final):
        road = self.road
        road.stations[i] = distance
        a, b = road.stations[i-1], road.stations[i+1]
        self.profile.focus_section = None
        self.highlight(a, b)
        self.status.setText(f"Station {distance:.2f} m    |    Incoming {percent(road.road_grade(a, distance))}    |    Outgoing {percent(road.road_grade(distance, b))}")
        if final:
            for row in (i-1, i):
                road.rows[row] = road.section(row)
                self.write_row(row)
            if self.filter_button.isChecked():
                self.refresh_filter()
