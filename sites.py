"""Screen circular road alignments against ground elevations at both tie-ins."""
from dataclasses import dataclass
from math import atan2, ceil, degrees, floor, sin, cos, radians

from qgis.core import (
    Qgis,QgsCoordinateTransform, QgsCsException, QgsFeature, QgsField,
                       QgsGeometry, QgsLineSymbol, QgsPointXY, QgsProject, QgsRectangle,
                       QgsRendererRange, QgsGraduatedSymbolRenderer, QgsVectorLayer)
from qgis.PyQt.QtCore import Qt, QMetaType, QTimer, QPointF, QRectF
from qgis.PyQt.QtGui import QPainter, QColor, QPen
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QLabel,
                                 QPushButton, QVBoxLayout, QWidget)
from qgis.gui import QgsMapTool, QgsRubberBand

from .curve import Turn
from .model import DEMSampler
from .prism import prism_volumes
from qgis.PyQt.QtWidgets import QDialogButtonBox


def candidate_layers():
    required = {"rank","bearing","turn_deg","radius_m","approach_m","grade_pct","cut_m","fill_m","excess_pp"}
    return [layer for layer in QgsProject.instance().mapLayers().values()
            if isinstance(layer,QgsVectorLayer) and layer.geometryType()==Qgis.GeometryType.Line
            and required.issubset(layer.fields().names())]


@dataclass
class Site:
    turn: Turn
    stations: list
    ground: list
    grade: float
    cut: float
    fill: float

    def design(self, station):
        return self.ground[0] + self.grade * station / 100


GEOMETRY_CHANGED = "Geometry differs from generated candidate; rerun the site finder."


def turn_stations(turn):
    count = ceil(turn.length)
    return sorted({turn.length*i/count for i in range(count+1)} |
                  {turn.tangent, turn.tangent+turn.arc_length})


def matches_turn(geometry, turn):
    if geometry.isEmpty() or geometry.isMultipart():
        return False
    points = geometry.asPolyline()
    stations = turn_stations(turn)
    return len(points)==len(stations) and all(
        point.distance(turn.point(s))<=0.001 for point,s in zip(points,stations))


def measure(turn, bounds, height, minimum_drop):
    stations = turn_stations(turn)
    first, last = turn.point(0), turn.point(turn.length)
    if not bounds.contains(first) or not bounds.contains(last):
        return
    z0, z1 = height(first), height(last)
    if z0 is None or z1 is None or z0-z1 < minimum_drop-1e-8:
        return
    grade = 100*(z1-z0)/turn.length
    ground = []
    cut = fill = 0
    for s in stations:
        point = turn.point(s)
        if not bounds.contains(point):
            return
        z = height(point)
        if z is None:
            return
        ground.append(z)
        difference = z-(z0+grade*s/100)
        cut = max(cut, difference)
        fill = max(fill, -difference)
    return Site(turn, stations, ground, grade, cut, fill)


class SiteProfile(QWidget):
    def __init__(self):
        super().__init__()
        self.site = None
        self.setMinimumHeight(120)

    def paintEvent(self, event):
        site = self.site
        if not site:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        low, high = min(site.ground), max(site.ground)
        plot = QRectF(55, 10, max(1,self.width()-70), max(1,self.height()-38))
        def point(s,z):
            return QPointF(plot.left()+plot.width()*s/site.turn.length,
                           plot.bottom()-plot.height()*(z-low)/max(0.1, high-low))
        painter.drawText(1, 16, f"{high:.1f} m")
        painter.drawText(1, int(plot.bottom()), f"{low:.1f} m")
        painter.drawText(55, self.height()-5, f"0 m     Chainage     {site.turn.length:.1f} m")
        pts = [point(s,z) for s,z in zip(site.stations,site.ground)]
        painter.setPen(QPen(QColor("#18724b"),2))
        for a,b in zip(pts,pts[1:]):
            painter.drawLine(a,b)
        painter.setPen(QPen(QColor("#a44218"),2,Qt.PenStyle.DashLine))
        painter.drawLine(pts[0],pts[-1])
        delta = [z-site.design(s) for s,z in zip(site.stations,site.ground)]
        for depth, index, tag in [(site.cut, delta.index(max(delta)), "C"),
                                  (site.fill, delta.index(min(delta)), "F")]:
            if depth > 0.01:
                p = pts[index]
                painter.drawEllipse(p,3,3)
                painter.drawText(p+QPointF(4,12 if p.y()<25 else -4),tag)


class PickSite(QgsMapTool):
    def __init__(self, dialog):
        super().__init__(dialog.canvas)
        self.dialog = dialog

    def canvasReleaseEvent(self,event):
        d = self.dialog
        if not d.layer or not d.choices.count() or event.button()!=Qt.MouseButton.LeftButton:
            return
        try:
            p = QgsCoordinateTransform(d.canvas.mapSettings().destinationCrs(),d.layer.crs(),
                                       QgsProject.instance()).transform(event.mapPoint())
        except QgsCsException:
            return
        g = QgsGeometry.fromPointXY(p)
        site = min((d.choices.itemData(i) for i in range(d.choices.count())),
                   key=lambda fid: d.layer.getFeature(fid).geometry().distance(g))
        transform = QgsCoordinateTransform(d.layer.crs(),d.canvas.mapSettings().destinationCrs(),QgsProject.instance())
        near = d.layer.getFeature(site).geometry().nearestPoint(g)
        if not near.isEmpty() and transform.transform(near.asPoint()).distance(event.mapPoint()) <= self.searchRadiusMU(d.canvas):
            d.layer.selectByIds([site])


class FacingTool(QgsMapTool):
    def __init__(self, dialog):
        super().__init__(dialog.canvas)
        self.dialog = dialog
        self.origin = None
        self.line = QgsRubberBand(dialog.canvas,Qgis.GeometryType.Line)
        self.line.setColor(QColor("#125b96"))
        self.line.setWidth(3)

    def deactivate(self):
        self.origin = None
        self.line.reset(Qgis.GeometryType.Line)
        super().deactivate()

    def canvasMoveEvent(self,event):
        if self.origin is not None:
            self.line.setToGeometry(QgsGeometry.fromPolylineXY([self.origin,event.mapPoint()]),None)

    def canvasReleaseEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:
            return
        p = event.mapPoint()
        if self.origin is None:
            self.origin = QgsPointXY(p)
            self.dialog.status.setText("Click toward the nose of the bend.")
        elif self.origin.distance(p)>0:
            bearing = degrees(atan2(p.x()-self.origin.x(),p.y()-self.origin.y()))%360
            self.dialog.stop()
            self.dialog.facing.setValue(bearing)
            self.dialog.status.setText("Facing set. Search the current map extent.")


class SiteSearch(QDialog):
    def __init__(self, planner, results_layout):
        super().__init__(planner)
        self.setWindowTitle("Find switchback sites")
        self.planner = planner
        self.canvas = planner.canvas
        self.layer = None
        self.sites = {}
        self.geometry_mismatches = set()
        self.pick = PickSite(self)
        self.direction_tool = FacingTool(self)
        self.previous = None
        self.jobs = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.step)
        layout = QVBoxLayout(self)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        form = QFormLayout()
        layout.addLayout(form)
        def number(label, low, high, value, suffix):
            control = QDoubleSpinBox()
            control.setRange(low, high)
            control.setValue(value)
            control.setSuffix(suffix)
            form.addRow(label,control)
            return control
        self.facing = number("Bend nose facing (grid bearing)", -1, 360, -1, "°")
        self.facing.setSpecialValueText("Choose a direction")
        pick_direction = QPushButton("Point toward bend on map…")
        pick_direction.clicked.connect(self.point_direction)
        form.addRow(pick_direction)
        self.opposite = QCheckBox("Also search the opposite facing")
        form.addRow(self.opposite)
        self.spacing = number("Placement grid spacing", 2, 200, 20, " m")
        self.variation = number("Try bearing either side of input", 0, 90, 15, "°")
        self.drop = number("Minimum drop from entry to exit tie-in", 0, 500, 0, " m")
        self.run = QPushButton("Search current map extent")
        self.run.clicked.connect(self.start)
        layout.addWidget(self.run)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.status.setWordWrap(True)
        form = QFormLayout()
        results_layout.addLayout(form)
        self.layers = QComboBox()
        self.layers.activated.connect(self.switch_layer)
        form.addRow("Candidate layer",self.layers)
        self.choices = QComboBox()
        self.choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.choices.setMinimumContentsLength(15)
        self.choices.activated.connect(self.choose)
        form.addRow("Site",self.choices)
        self.compare = QPushButton("Compare cut and fill volumes…")
        self.compare.setEnabled(False)
        self.compare.clicked.connect(self.volume_dialog)
        results_layout.addWidget(self.compare)
        self.result_status = QLabel()
        self.detail = QLabel()
        for label in (self.result_status,self.detail):
            label.setWordWrap(True)
            results_layout.addWidget(label)
        self.profile = SiteProfile()
        results_layout.addWidget(self.profile,1)
        self.finished.connect(self.dialog_finished)
        project = QgsProject.instance()
        project.layersWillBeRemoved.connect(self.layers_removed)
        project.layersAdded.connect(self.sync_layers)
        project.layersRemoved.connect(self.sync_layers)
        self.sync_layers()
        self.note.setText("Zoom to the search area, then choose the bend facing. Both left and right turns are tested.")
        self.resize(450,260)

    def dialog_finished(self,*_):
        self.stop()
        if self.planner.isVisible() and self.planner.inspecting and self.layer:
            self.activate_pick()

    def sync_layers(self,*_):
        self.layers.clear()
        self.layers.addItem("Choose a candidate layer",None)
        for layer in sorted(candidate_layers(),key=lambda layer:layer.name()):
            self.layers.addItem(layer.name(),layer.id())
        if self.layer:
            self.layers.setCurrentIndex(max(0,self.layers.findData(self.layer.id())))

    def switch_layer(self,index):
        layer = QgsProject.instance().mapLayer(self.layers.itemData(index) or "")
        if layer:
            self.load_result_layer(layer)
        else:
            self.leave_inspection()
            self.planner.mode(False)

    def leave_inspection(self):
        self.stop()
        if self.layer:
            self.disconnect_results()
        self.layer = None
        self.layers.setCurrentIndex(0)
        self.choices.clear()
        self.detail.clear()
        self.result_status.clear()
        self.compare.setEnabled(False)
        self.profile.site = None
        self.profile.update()
        self.sites = {}
        self.geometry_mismatches = set()

    def activate_pick(self):
        self.planner.mode(True)
        if self.canvas.mapTool()!=self.pick:
            self.previous = self.canvas.mapTool()
            self.canvas.setMapTool(self.pick)

    def stop(self,*_):
        self.timer.stop()
        self.jobs = None
        self.run.setText("Search current map extent")
        if self.canvas.mapTool() in (self.pick,self.direction_tool):
            self.canvas.unsetMapTool(self.canvas.mapTool())
            if self.previous:
                self.canvas.setMapTool(self.previous)
        self.previous = None

    def point_direction(self):
        self.stop()
        if self.canvas.mapSettings().destinationCrs().mapUnits()!=Qgis.DistanceUnit.Meters:
            self.status.setText("Use a projected metre project CRS to point a grid bearing on the map.")
            return
        self.previous = self.canvas.mapTool()
        self.canvas.setMapTool(self.direction_tool)
        self.status.setText("Click the open side of the U, then click toward its rounded nose.")

    def layers_removed(self, ids):
        if self.jobs is not None and self.dem_id in ids:
            self.stop()
            self.status.setText("Search stopped because the DEM was removed.")
        if self.layer and self.layer.id() in ids:
            self.compare.setEnabled(False)
            self.stop()
            self.layer = None
            self.sites = {}
            self.geometry_mismatches = set()
            self.choices.clear()
            self.profile.site = None
            self.profile.update()
            self.detail.clear()
            self.result_status.clear()
            self.planner.mode(False)

    def start(self):
        if self.jobs is not None:
            self.stop()
            self.status.setText("Search cancelled.")
            return
        p = self.planner
        dem = p.dem.currentLayer()
        crs = self.canvas.mapSettings().destinationCrs()
        if not dem or not dem.isValid() or not dem.crs().isValid() or crs.mapUnits()!=Qgis.DistanceUnit.Meters or crs.isGeographic():
            self.status.setText("Choose a ground DEM and use a projected metre project CRS.")
            return
        bounds = QgsRectangle(self.canvas.extent())
        if self.facing.value()<0:
            self.point_direction()
            return
        step = self.spacing.value()
        nx, ny = floor(bounds.width()/step)+1, floor(bounds.height()/step)+1
        offsets = sorted({-self.variation.value(),0,self.variation.value()})
        facings = [self.facing.value()%360]
        if self.opposite.isChecked():
            facings.append((facings[0]+180)%360)
        self.total = nx*ny*len(offsets)*2*len(facings)
        if self.total > 12000:
            self.status.setText(f"{self.total:,} placements. Zoom in or increase the grid spacing (maximum 12,000).")
            return
        self.stop()
        self.crs = crs
        self.bounds = bounds
        self.dem_id = dem.id()
        self.sampler = DEMSampler(dem,crs)
        self.limit = p.limit.value()
        self.minimum_drop = self.drop.value()
        radius, sweep, tangent = p.radius.value(), p.sweep.value(), p.tangent.value()
        x0 = bounds.center().x()-(nx-1)*step/2
        y0 = bounds.center().y()-(ny-1)*step/2
        # The arc midpoint points out from the chord at bearing + sign*(sweep/2-90).
        self.jobs = ((facing, Turn(QgsPointXY(x0+x*step,y0+y*step),
                      (facing+offset-sign*(sweep/2-90))%360, radius, sign*sweep, tangent))
                     for y in range(ny) for x in range(nx) for facing in facings
                     for offset in offsets for sign in (-1,1))
        self.by_facing = {facing: [] for facing in facings}
        self.tried = self.valid = 0
        self.run.setText("Cancel search")
        self.status.setText(f"Checking {self.total:,} placements…")
        self.timer.start(1)

    def step(self):
        from time import monotonic
        deadline = monotonic()+0.025
        while self.jobs is not None and monotonic()<deadline:
            job = next(self.jobs,None)
            if job is None:
                groups = list(self.by_facing.values())
                quota = 10//len(groups)
                picked = [pair for group in groups for pair in group[:quota]]
                extras = sorted((pair for group in groups for pair in group[quota:]), key=lambda pair:pair[0])
                self.best = sorted(picked+extras[:10-len(picked)],key=lambda pair:pair[0])
                self.finish_search()
                return
            facing, turn = job
            self.tried += 1
            try:
                site = measure(turn, self.bounds, lambda pt: self.sampler.interpolated_height(
                    self.sampler.to_dem.transform(pt)), self.minimum_drop)
            except QgsCsException:
                site = None
            if site:
                self.valid += 1
                excess = max(0, abs(site.grade)-self.limit-1e-8)
                rank = (excess,max(site.cut,site.fill),abs(site.grade))
                group = self.by_facing[facing]
                group.append((rank,site))
                group.sort(key=lambda pair:pair[0])
                del group[10:]
        self.status.setText(f"Checked {self.tried:,} of {self.total:,} placements.")

    def finish_search(self):
        self.stop()
        if not self.best:
            self.status.setText("No complete downhill or level candidate met the minimum drop within the extent and DEM coverage.")
            return
        self.compare.setEnabled(False)
        if self.layer:
            self.disconnect_results()
            self.layer = None
        self.sites = {}
        self.geometry_mismatches = set()
        self.choices.clear()
        self.profile.site = None
        self.profile.update()
        self.detail.clear()
        project = QgsProject.instance()
        number = 1
        while project.mapLayersByName(f"Switchback site candidates {number}"):
            number += 1
        layer = QgsVectorLayer("LineString",f"Switchback site candidates {number}","memory")
        layer.setCustomProperty("forestry/dem",self.dem_id)
        layer.setCrs(self.crs)
        provider = layer.dataProvider()
        names = ["rank","grade_pct","drop_m","length_m","cut_m","fill_m","bearing","turn_deg","radius_m","approach_m","excess_pp","facing_deg","entry_x","entry_y"]
        provider.addAttributes([QgsField(name,QMetaType.Type.Int if name=="rank" else QMetaType.Type.Double) for name in names])
        layer.updateFields()
        for rank, (_,site) in enumerate(self.best,1):
            t = site.turn
            nose = (t.bearing+t.sweep/2-(90 if t.sweep>0 else -90))%360
            f = QgsFeature(layer.fields())
            f.setGeometry(QgsGeometry.fromPolylineXY([t.point(s) for s in site.stations]))
            f.setAttributes([rank,site.grade,site.ground[0]-site.ground[-1],t.length,site.cut,site.fill,
                             t.bearing,t.sweep,t.radius,t.tangent,max(0,abs(site.grade)-self.limit),nose,
                             t.entry.x(),t.entry.y()])
            ok, added = provider.addFeatures([f])
            if ok:
                self.sites[added[0].id()] = site
                self.choices.addItem(f"Site {rank}   Facing {nose:g}°   {site.grade:+.1f}%   Cut {site.cut:.1f} m   Fill {site.fill:.1f} m",added[0].id())
        layer.updateExtents()
        ranges = []
        for a,b,colour,label in [(-1,1e-8,"#188657","Within target"),(1e-8,2.5,"#eaa01a","Up to 2.5 points over"),
                                 (2.5,5,"#da581f","Up to 5 points over"),(5,1e12,"#ab152e","More than 5 points over")]:
            if not any(a < max(0,abs(site.grade)-self.limit) <= b for site in self.sites.values()):
                continue
            symbol = QgsLineSymbol.createSimple({"line_color":colour,"line_width":"1.2"})
            ranges.append(QgsRendererRange(a,b,symbol,label))
        layer.setRenderer(QgsGraduatedSymbolRenderer("excess_pp",ranges))
        self.layer = layer
        self.result_sampler = self.sampler
        self.result_dem_id = self.dem_id
        QgsProject.instance().addMapLayer(layer)
        if not self.sites:
            self.status.setText("QGIS could not create candidate features.")
            return
        self.connect_results()
        self.compare.setEnabled(True)
        self.result_status.setText(f"Showing {len(self.sites)} of {self.valid:,} complete candidates. Click a curve to inspect. "
                            "Rank uses grade excess, then maximum cut or fill depth.")
        self.hide()
        self.sync_layers()
        self.activate_pick()
        layer.selectByIds([next(iter(self.sites))])

    def load_result_layer(self, layer):
        self.stop()
        if self.layer:
            self.disconnect_results()
        self.layer = layer
        self.sync_layers()
        self.choices.clear()
        self.sites = {}
        self.geometry_mismatches = set()
        self.profile.site = None
        self.profile.update()
        self.detail.clear()
        project = QgsProject.instance()
        dem_id = layer.customProperty("forestry/dem","")
        dem = project.mapLayer(dem_id) if dem_id else self.planner.dem.currentLayer()
        self.result_dem_id = dem.id() if dem else ""
        self.result_sampler = DEMSampler(dem,layer.crs()) if dem else None
        fields = layer.fields().names()
        for f in sorted(layer.getFeatures(),key=lambda f:f["rank"]):
            caption = (f"Site {f['rank']}   {f['grade_pct']:+.1f}%   "
                       f"Cut {f['cut_m']:.1f} m   Fill {f['fill_m']:.1f} m")
            if "vol_status" in fields and f["vol_status"]=="Complete":
                caption += f"   |   Cut {f['cut_m3']:,.0f} m³   Fill {f['fill_m3']:,.0f} m³"
            elif "vol_status" in fields:
                caption += f"   |   {f['vol_status']}"
            self.choices.addItem(caption,f.id())
            if dem and layer.crs().mapUnits()==Qgis.DistanceUnit.Meters and not f.geometry().isEmpty():
                p = f.geometry().vertexAt(0)
                bearing, tangent = f["bearing"], f["approach_m"]
                entry = QgsPointXY(p.x()+tangent*sin(radians(bearing)),p.y()+tangent*cos(radians(bearing)))
                if "entry_x" in fields and "entry_y" in fields:
                    entry = QgsPointXY(f["entry_x"],f["entry_y"])
                turn = Turn(entry,bearing,f["radius_m"],f["turn_deg"],tangent)
                if not matches_turn(f.geometry(),turn):
                    self.geometry_mismatches.add(f.id())
                    self.choices.setItemText(self.choices.count()-1,f"Site {f['rank']}   |   "+GEOMETRY_CHANGED)
                    continue
                try:
                    site = measure(turn,f.geometry().boundingBox().buffered(1),
                        lambda pt:self.result_sampler.interpolated_height(self.result_sampler.to_dem.transform(pt)),
                        float("-inf"))
                except QgsCsException:
                    site = None
                if site:
                    self.sites[f.id()] = site
        self.compare.setEnabled(bool(dem) and self.choices.count()>0)
        self.connect_results()
        for candidate in candidate_layers():
            node = project.layerTreeRoot().findLayer(candidate.id())
            if node:
                node.setItemVisibilityChecked(candidate==layer)
        self.result_status.setText(f"{layer.name()} · {self.choices.count()} candidates. " +
            ("Legacy layer: profiles use the DEM selected in the planner." if not dem_id else ""))
        if self.choices.count():
            self.activate_pick()
            fid = next(iter(layer.selectedFeatureIds()),self.choices.itemData(0))
            layer.selectByIds([fid])
            self.selected_site(fid)

    def volume_dialog(self):
        dialog = QDialog(self.planner)
        dialog.setWindowTitle("Compare candidate earthworks")
        form = QFormLayout(dialog)
        form.addRow(QLabel("Level formation across the road; constant grade between tie-ins."))
        controls = []
        defaults = getattr(self,"prism_settings",(5,1,1.5,30))
        for title,value in zip(("Formation width (m)", "Cut batter (H:1V)", "Fill batter (H:1V)",
                                "Maximum reach beyond each edge (m)"), defaults):
            box = QDoubleSpinBox()
            box.setRange(.1,100)
            box.setValue(value)
            form.addRow(title, box)
            controls.append(box)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec()==QDialog.DialogCode.Accepted and self.layer:
            self.calculate_volumes(tuple(box.value() for box in controls))

    def calculate_volumes(self, settings):
        sampler = self.result_sampler
        if QgsProject.instance().mapLayer(self.result_dem_id) is None:
            self.result_status.setText("Reload the search DEM and run the site search again.")
            return
        if self.layer.isEditable():
            self.result_status.setText("Finish editing the candidate layer before writing volumes.")
            return
        self.prism_settings = settings
        names = ["cut_m3","fill_m3","width_m","cut_hv","fill_hv","reach_m","vol_status"]
        provider = self.layer.dataProvider()
        missing = [QgsField(n,QMetaType.Type.QString if n=="vol_status" else QMetaType.Type.Double)
                   for n in names if self.layer.fields().indexFromName(n)<0]
        if missing and not provider.addAttributes(missing):
            self.result_status.setText("Could not add volume fields to the candidate layer.")
            return
        self.layer.updateFields()
        indices = [self.layer.fields().indexFromName(n) for n in names]
        changes = {}
        captions = {}
        for feature in self.layer.getFeatures():
            fid = feature.id()
            site = self.sites.get(fid)
            try:
                if site and matches_turn(feature.geometry(),site.turn):
                    cut,fill,status = prism_volumes(site,lambda p: sampler.interpolated_height(
                        sampler.to_dem.transform(p)), *settings)
                else:
                    status = GEOMETRY_CHANGED if site or fid in self.geometry_mismatches or feature.geometry().isEmpty() else "Ground profile unavailable"
                    cut = fill = None
            except QgsCsException:
                cut,fill,status = None,None,"DEM transform failed"
            changes[fid] = dict(zip(indices,(cut,fill,*settings,status)))
            captions[fid] = (f"Cut {cut:,.0f} m³   Fill {fill:,.0f} m³" if cut is not None else status)
        if not provider.changeAttributeValues(changes):
            self.result_status.setText("Could not write volumes to the candidate layer.")
            return
        for i in range(self.choices.count()):
            fid = self.choices.itemData(i)
            base = self.choices.itemText(i).split("   |   ")[0]
            if fid in captions:
                self.choices.setItemText(i,base+"   |   "+captions[fid])
        self.selected()
        self.result_status.setText("Compare cut_m3 and fill_m3 in the candidate layer attribute table. Incomplete estimates have blank volumes and a reason in vol_status.")

    def connect_results(self):
        self.layer.selectionChanged.connect(self.selected)
        self.layer.geometryChanged.connect(self.selected)
        self.layer.editingStopped.connect(self.selected)

    def disconnect_results(self):
        self.layer.selectionChanged.disconnect(self.selected)
        self.layer.geometryChanged.disconnect(self.selected)
        self.layer.editingStopped.disconnect(self.selected)

    def choose(self,index):
        if self.layer and index>=0:
            self.layer.selectByIds([self.choices.itemData(index)])

    def selected(self,*_):
        ids = self.layer.selectedFeatureIds()
        if ids:
            self.selected_site(ids[0])
        else:
            self.detail.clear()
            self.profile.site = None
            self.profile.update()

    def selected_site(self,fid):
        site = self.sites.get(fid)
        self.choices.setCurrentIndex(self.choices.findData(fid))
        feature = self.layer.getFeature(fid)
        if (site and not matches_turn(feature.geometry(),site.turn)) or fid in self.geometry_mismatches:
            self.profile.site = None
            self.profile.update()
            self.detail.setText(GEOMETRY_CHANGED)
            return
        if not site:
            self.profile.site = None
            self.profile.update()
            self.detail.setText("Stored attributes are shown above. A ground profile is unavailable.")
        if site:
            volumes = ""
            if "vol_status" in feature.fields().names():
                volumes = (f" Cut {feature['cut_m3']:,.0f} m³ · fill {feature['fill_m3']:,.0f} m³."
                           if feature["vol_status"]=="Complete" else f" Volume: {feature['vol_status']}.")
            self.profile.site = site
            self.profile.update()
            self.detail.setText(f"Site {self.layer.getFeature(fid)['rank']} · tie-ins {site.ground[0]:.1f} → "
                                f"{site.ground[-1]:.1f} m · grade {site.grade:+.1f}% over {site.turn.length:.1f} m. "
                                f"Peak centreline cut (C) {site.cut:.1f} m · fill (F) {site.fill:.1f} m. "
                                "Solid green: ground. Dashed: preliminary road profile."+volumes)
