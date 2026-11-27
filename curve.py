"""Circular switchback and sliding-window existing-ground grade checks."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import ceil, cos, radians, sin

from qgis.core import QgsGeometry, QgsPointXY


@dataclass(frozen=True)
class Turn:
    entry: QgsPointXY
    bearing: float
    radius: float
    sweep: float  # positive for a right turn, degrees
    tangent: float

    @property
    def arc_length(self):
        return self.radius * radians(abs(self.sweep))

    @property
    def length(self):
        return 2*self.tangent + self.arc_length

    def point(self, station):
        bearing = radians(self.bearing)
        along = station - self.tangent
        side = 1 if self.sweep > 0 else -1
        angle = min(max(along, 0), self.arc_length) / self.radius
        forward = self.radius*sin(angle)
        across = side*self.radius*(1-cos(angle))
        extension = min(along, 0) + max(along-self.arc_length, 0)
        forward += extension*cos(angle)
        across += extension*side*sin(angle)
        return QgsPointXY(self.entry.x()+forward*sin(bearing)+across*cos(bearing),
                          self.entry.y()+forward*cos(bearing)-across*sin(bearing))


@dataclass
class Reading:
    start: float
    end: float
    grade: float


class Evaluation:
    def __init__(self, turn, window, sample):
        self.turn = turn
        # Include the exact tangent points; typical sample spacing <= 1 m.
        n = ceil(turn.length / min(1, window/4, turn.radius/10))
        self.stations = sorted({turn.length*i/n for i in range(n+1)} |
                               {turn.tangent, turn.tangent+turn.arc_length, turn.length})
        self.points = [turn.point(s) for s in self.stations]
        self.geometry = QgsGeometry.fromPolylineXY(self.points)
        gaps = [s for s,p in zip(self.stations,self.points) if sample(p) is None]
        self.readings = []
        for a,b in zip(self.stations,self.stations[1:]):
            start = max(0, min((a+b-window)/2, turn.length-window))
            end = start+window
            grade = None
            if end <= turn.length+1e-9 and bisect_right(gaps,end)==bisect_left(gaps,start):
                z0, z1 = sample(turn.point(start)), sample(turn.point(end))
                if z0 is not None and z1 is not None:
                    grade = 100*(z1-z0)/window
            self.readings.append(Reading(start,end,grade))
        self.worst = max((i for i,r in enumerate(self.readings) if r.grade is not None),
                         key=lambda i: abs(self.readings[i].grade), default=None)

    def lengths(self, limit):
        over = missing = 0
        for i, r in enumerate(self.readings):
            width = self.stations[i+1]-self.stations[i]
            if r.grade is None:
                missing += width
            elif abs(r.grade) > limit+1e-8:
                over += width
        return over, missing
