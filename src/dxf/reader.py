"""Read modelspace geometry in DXF coordinates, without application-specific labels."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import atan2, cos, floor, hypot, pi, sin
from pathlib import Path

import ezdxf


Point = tuple[float, float]
WELD_TOLERANCE = 0.01


@dataclass(frozen=True)
class Segment:
    start: Point
    end: Point
    center: Point | None = None
    ccw: bool = True

    def reversed(self) -> Segment:
        return Segment(self.end, self.start, self.center, not self.ccw)

    def extent_points(self) -> list[Point]:
        """Endpoints and cardinal extremes lying on this arc's sweep."""
        points = [self.start, self.end]
        if self.center is not None:
            cx, cy = self.center
            radius = hypot(self.start[0] - cx, self.start[1] - cy)
            start = atan2(self.start[1] - cy, self.start[0] - cx)
            end = atan2(self.end[1] - cy, self.end[0] - cx)
            direction = 1 if self.ccw else -1
            sweep = (direction * (end - start)) % (2 * pi)
            for angle in (0, pi / 2, pi, 3 * pi / 2):
                if (direction * (angle - start)) % (2 * pi) <= sweep + 1e-10:
                    points.append((cx + radius * cos(angle), cy + radius * sin(angle)))
        return points


@dataclass(frozen=True)
class Text:
    text: str
    point: Point


@dataclass
class ReadResult:
    segments: list[Segment]
    texts: list[Text]
    warnings: list[str]


class _Welder:
    def __init__(self):
        self.cells = defaultdict(list)
        self.count = 0

    def point(self, point: Point) -> Point:
        x, y = (floor(v / WELD_TOLERANCE) for v in point)
        matches = [
            (order, candidate)
            for dx in (-1, 0, 1) for dy in (-1, 0, 1)
            for order, candidate in self.cells[x + dx, y + dy]
            if hypot(point[0] - candidate[0], point[1] - candidate[1]) <= WELD_TOLERANCE
        ]
        if matches:
            return min(matches)[1]
        self.cells[x, y].append((self.count, point))
        self.count += 1
        return point


def _xy(point) -> Point:
    return float(point[0]), float(point[1])


def _entity_segments(entity):
    kind = entity.dxftype()
    if kind == "LINE":
        yield Segment(_xy(entity.dxf.start), _xy(entity.dxf.end))
    elif kind in ("LWPOLYLINE", "POLYLINE"):
        for part in entity.virtual_entities():
            yield from _entity_segments(part)
    else:
        center = _xy(entity.ocs().to_wcs(entity.dxf.center))
        ccw = entity.dxf.extrusion.z >= 0
        if kind == "ARC":
            yield Segment(_xy(entity.start_point), _xy(entity.end_point), center, ccw)
        else:  # A circle is two semicircles, so its endpoints survive graph splitting.
            start, end = map(_xy, entity.vertices([90, 270]))
            yield Segment(start, end, center, ccw)
            yield Segment(end, start, center, ccw)


def read_dxf(path: str | Path) -> ReadResult:
    """Read supported 2D entities; weld endpoints, then remove zeroes and duplicates."""
    welder = _Welder()
    segments, texts = [], []
    seen = set()
    skipped = Counter()
    for entity in ezdxf.readfile(path).modelspace():
        kind = entity.dxftype()
        if kind in ("TEXT", "MTEXT"):
            texts.append(Text(entity.plain_text(), _xy(entity.dxf.insert)))
            continue
        if kind not in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE") or (
            kind == "POLYLINE" and not entity.is_2d_polyline
        ):
            skipped[kind] += 1
            continue
        for raw in _entity_segments(entity):
            start, end = welder.point(raw.start), welder.point(raw.end)
            if start == end:
                continue
            segment = Segment(start, end, raw.center, raw.ccw)
            a, b = sorted((start, end))
            key = (a, b, raw.center, (raw.ccw if start == a else not raw.ccw)
                   if raw.center is not None else None)
            if key not in seen:
                seen.add(key)
                segments.append(segment)
    warnings = ["Skipped " + ", ".join(f"{count} {kind}" for kind, count in skipped.items())] if skipped else []
    return ReadResult(segments, texts, warnings)
