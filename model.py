import math

from qgis.core import (
    Qgis,
    QgsCoordinateTransform, QgsGeometry, QgsPointXY, QgsProject,
)
from functools import lru_cache
from .stationing import smart_stations


def side_segments(profiles, reach, baseline):
    """Summarize the mean lateral profile using one or two endpoint grades."""
    single = [(baseline, reach)]
    if baseline is None or not profiles or any(None in p for p in profiles):
        return single
    heights = [sum(group) / len(profiles) for group in zip(*profiles)]
    n = len(heights) - 1
    step = reach / n
    mean_slope = (heights[-1] - heights[0]) / reach
    errors = [z - heights[0] - mean_slope*i*step for i, z in enumerate(heights)]
    best_error = 0.25 * sum(e*e for e in errors)
    result = single
    for i in range(2, n-1):
        inner = (heights[i]-heights[0]) / (i*step)
        outer = (heights[-1]-heights[i]) / ((n-i)*step)
        if abs(inner-outer) <= 0.100001:
            continue
        # A straight segment on each side of the candidate break removes a
        # triangular deviation from the single endpoint-to-endpoint line.
        error = sum((v-errors[i]*min(j/i, (n-j)/(n-i)))**2
                    for j, v in enumerate(errors))
        if error < best_error:
            best_error = error
            result = [(100*inner, i*step), (100*outer, (n-i)*step)]
    return result


class DEMSampler:
    def __init__(self, dem, crs):
        self.to_dem = QgsCoordinateTransform(crs, dem.crs(), QgsProject.instance())
        self.dem = dem
        self.cell_x = dem.rasterUnitsPerPixelX()
        self.cell_y = dem.rasterUnitsPerPixelY()
        self.grid_origin = dem.extent()
        self.cell_height = lru_cache(maxsize=16384)(self._cell_height)

    def elevation(self, point):
        p = self.to_dem.transform(point)
        return self.raster_height(p)

    def raster_height(self, p):
        provider = self.dem.dataProvider()
        value, ok = provider.sample(p, 1)
        if not ok or not math.isfinite(value):
            return None
        if provider.useSourceNoDataValue(1) and value == provider.sourceNoDataValue(1):
            return None
        if any(r.contains(value) for r in provider.userNoDataValues(1)):
            return None
        return value

    def _cell_height(self, col, row):
        return self.raster_height(QgsPointXY(
            self.grid_origin.xMinimum() + (col+0.5)*self.cell_x,
            self.grid_origin.yMaximum() - (row+0.5)*self.cell_y))

    def interpolated_height(self, p):
        # Interpolate at cell centres to avoid detecting raster steps on a plane.
        x = (p.x()-self.grid_origin.xMinimum()) / self.cell_x - 0.5
        y = (self.grid_origin.yMaximum()-p.y()) / self.cell_y - 0.5
        col, row = math.floor(x), math.floor(y)
        total = 0.0
        for c, wx in ((col, 1-(x-col)), (col+1, x-col)):
            for r, wy in ((row, 1-(y-row)), (row+1, y-row)):
                if wx*wy > 1e-10:
                    z = self.cell_height(c, r)
                    if z is None:
                        return None
                    total += wx*wy*z
        return total


class Road(DEMSampler):
    def __init__(self, line, dem, interval, reach, minimum=None, threshold=5):
        selected = line.selectedFeatures()
        if len(selected) != 1:
            raise ValueError("Select exactly one road feature in the chosen line layer.")
        self.geom = QgsGeometry(selected[0].geometry())
        if self.geom.isMultipart():
            self.geom = self.geom.mergeLines()
        if self.geom.isEmpty() or self.geom.isMultipart():
            raise ValueError("Use a single continuous road line.")
        self.crs = next((crs for crs in (line.crs(), dem.crs())
                         if crs.isValid() and not crs.isGeographic()
                         and crs.mapUnits() == Qgis.DistanceUnit.Meters), None)
        if self.crs is None or not line.crs().isValid() or not dem.crs().isValid():
            raise ValueError("Both layers need a valid CRS. Use a projected metre CRS for the road or DEM.")
        project = QgsProject.instance()
        self.geom.transform(QgsCoordinateTransform(line.crs(), self.crs, project))
        super().__init__(dem, self.crs)
        self.reach = reach
        self.length = self.geom.length()
        if not math.isfinite(self.length) or self.length < 0.01:
            raise ValueError("The road has no measurable length.")
        if self.length / interval > 5000:
            raise ValueError("Choose an interval producing at most 5,000 full sections.")
        self.stations = [i * interval for i in range(math.ceil(self.length / interval))
                         if i == 0 or self.length - i * interval > 0.000001] + [self.length]
        count = min(2500, max(2, math.ceil(self.length)))
        self.profile = [(self.length*i/count, self.centre(self.length*i/count))
                        for i in range(count + 1)]
        self.breaks = set()
        self.minimum = minimum
        self.maximum = interval
        if minimum is not None:
            spacing = min(1, minimum/4)
            count = max(4, min(50000, math.ceil(self.length/spacing)))
            heights = [self.interpolated_height(self.to_dem.transform(self.point(self.length*i/count)))
                       for i in range(count+1)]
            self.stations, self.breaks = smart_stations(heights, self.length, minimum, interval, threshold)
        self.rows = [self.section(i) for i in range(len(self.stations)-1)]

    def reverse_direction(self):
        self.breaks = {len(self.stations)-1-i for i in self.breaks}
        self.geom = QgsGeometry(self.geom.constGet().reversed())
        self.stations = [self.length - s for s in reversed(self.stations)]
        self.profile = [(self.length - s, z) for s, z in reversed(self.profile)]
        self.rows = [(self.length - end, self.length - start, run,
                      -grade if grade is not None else None, right, left)
                     for start, end, run, grade, left, right in reversed(self.rows)]

    def point(self, distance):
        return self.geom.interpolate(distance).asPoint()

    def centre(self, distance):
        return self.elevation(self.point(distance))

    def cross(self, distance):
        p = self.point(distance)
        z = self.elevation(p)
        angle = self.geom.interpolateAngle(distance)
        # QGIS bearings are clockwise from north. Rotate the tangent left.
        dx = -math.cos(angle) * self.reach
        dy = math.sin(angle) * self.reach
        centre = self.to_dem.transform(p)
        result = []
        for sign in (1, -1):
            outer = self.to_dem.transform(QgsPointXY(p.x()+sign*dx, p.y()+sign*dy))
            grade = self.grade(z, self.raster_height(outer), self.reach)
            cells = math.hypot((outer.x()-centre.x())/self.cell_x,
                               (outer.y()-centre.y())/self.cell_y)
            result.append((grade, centre, outer, cells))
        return result

    @staticmethod
    def grade(start, end, run):
        if start is not None and end is not None:
            return 100 * (end-start) / run

    def road_grade(self, start, end):
        return self.grade(self.centre(start), self.centre(end), end-start)

    def section(self, index):
        start, end = self.stations[index:index+2]
        samples = [self.cross(s) for s in (start, (start+end)/2, end)]
        sides = []
        for transects in zip(*samples):
            grades = [t[0] for t in transects]
            baseline = None if None in grades else sum(grades)/3
            count = min(48, math.floor(min(t[3] for t in transects)+1e-8))
            profiles = []
            if baseline is not None and count >= 4:
                for _, centre, outer, _ in transects:
                    profiles.append([self.interpolated_height(QgsPointXY(
                        centre.x()+(outer.x()-centre.x())*i/count,
                        centre.y()+(outer.y()-centre.y())*i/count))
                        for i in range(count+1)])
            sides.append(side_segments(profiles, self.reach, baseline))
        return start, end, end-start, self.road_grade(start, end), *sides
