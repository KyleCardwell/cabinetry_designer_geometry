"""Convert labeled DXF fixture views into inch-based profile geometry."""

from __future__ import annotations

from collections import defaultdict
from math import hypot

from .reader import Segment, WELD_TOLERANCE, read_dxf


VIEW_NAMES = {"FRONT": "front", "BACK": "back", "RIGHT": "side", "LEFT": "left", "TOP": "plan"}
VIEW_AXES = {"front": ("x", "z"), "back": ("x", "z"), "side": ("y", "z"),
             "left": ("y", "z"), "plan": ("x", "y")}


def _rounded(value):
    return round(value, 4) or 0


def _bounds(segments):
    points = [point for segment in segments for point in segment.extent_points()]
    return (min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points))


def _adjacency(segments):
    adjacency = defaultdict(list)
    for i, segment in enumerate(segments):
        adjacency[segment.start].append(i)
        adjacency[segment.end].append(i)
    return adjacency


def _groups(segments):
    adjacency = _adjacency(segments)
    seen = set()
    for i in range(len(segments)):
        if i in seen:
            continue
        pending, group = [i], []
        seen.add(i)
        while pending:
            index = pending.pop()
            segment = segments[index]
            group.append(segment)
            for point in (segment.start, segment.end):
                for neighbor in adjacency[point]:
                    if neighbor not in seen:
                        seen.add(neighbor)
                        pending.append(neighbor)
        yield group


def _distance_to_box(point, box):
    x, y = point
    min_x, min_y, max_x, max_y = box
    return hypot(max(min_x - x, 0, x - max_x), max(min_y - y, 0, y - max_y))


def _base_center(segments):
    bottom = _bounds(segments)[1]
    contact = [point[0] for segment in segments for point in (segment.start, segment.end)
               if point[1] <= bottom + WELD_TOLERANCE]
    if not contact:
        raise ValueError("No bottom contact points within 0.01 inches")
    return (min(contact) + max(contact)) / 2


def _runs(segments):
    """Walk branch-to-branch runs first, then the remaining degree-two cycles."""
    adjacency = _adjacency(segments)
    used = set()

    def walk(start, index):
        run = []
        point = start
        while index not in used:
            used.add(index)
            segment = segments[index]
            if segment.start != point:
                segment = segment.reversed()
            run.append(segment)
            point = segment.end
            if point == start or len(adjacency[point]) != 2:
                break
            index = next(i for i in adjacency[point] if i not in used)
        return run

    for point, neighbors in adjacency.items():
        if len(neighbors) != 2:
            for index in neighbors:
                if index not in used:
                    yield walk(point, index)
    for index, segment in enumerate(segments):
        if index not in used:
            yield walk(segment.start, index)


def _geometry(segments, view, mount, back_offset):
    min_s, min_t, max_s, max_t = _bounds(segments)
    s0 = (min_s + max_s) / 2
    if view in ("side", "left"):
        s0 = _base_center(segments) if mount == "deck" else (max_s if view == "side" else min_s)
    t0 = (min_t + max_t) / 2 if mount == "wall" else min_t
    if view == "plan":
        t0 = max_t - back_offset if mount == "deck" else max_t
    mirror = view in ("back", "left")

    def transform(point):
        return [_rounded((point[0] - s0) * (-1 if mirror else 1)), _rounded(point[1] - t0)]

    points, loops = {}, []
    for i, run in enumerate(_runs(segments)):
        loop_id = f"l{i}"
        closed = run[0].start == run[-1].end
        first_id = f"{loop_id}p0"
        points[first_id] = transform(run[0].start)
        previous, segs = first_id, []
        for j, segment in enumerate(run):
            end_id = first_id if closed and j == len(run) - 1 else f"{loop_id}p{j + 1}"
            points[end_id] = transform(segment.end)
            entry = {"type": "arc" if segment.center is not None else "line", "from": previous, "to": end_id}
            if segment.center is not None:
                entry.update(center=transform(segment.center), ccw=segment.ccw != mirror)
            segs.append(entry)
            previous = end_id
        loops.append({"id": loop_id, "closed": closed, "segs": segs})
    return {"units": "in", "points": points, "loops": loops}


def _box(views):
    extents = defaultdict(list)
    for view, geometry in views.items():
        points = geometry["points"]
        segments = [Segment(tuple(points[s["from"]]), tuple(points[s["to"]]),
                            tuple(s["center"]) if s["type"] == "arc" else None, s.get("ccw", True))
                    for loop in geometry["loops"] for s in loop["segs"]]
        min_a, min_b, max_a, max_b = _bounds(segments)
        a, b = VIEW_AXES[view]
        extents[a].extend((min_a, max_a))
        extents[b].extend((min_b, max_b))
    result = {}
    for axis, size in (("x", "w"), ("y", "d"), ("z", "h")):
        values = extents[axis] or [0]
        result[axis] = _rounded(min(values))
        result[size] = _rounded(max(values) - min(values))
    return result


def fixture_shapes(paths, options):
    """Convert one or more files using repeated LABEL=Name:mount options."""
    settings = {}
    for option in options:
        try:
            label, value = option.split("=", 1)
            name, mount = value.rsplit(":", 1)
        except ValueError:
            raise ValueError(f"Invalid fixture option {option!r}; expected LABEL=Name:mount") from None
        if not label.strip() or not name.strip() or mount not in ("deck", "wall", "floor"):
            raise ValueError(f"Invalid fixture option {option!r}; mount must be deck, wall or floor")
        settings[label.strip().upper()] = (name.strip(), mount)

    fixtures, warnings = [], []
    for path in paths:
        source = read_dxf(path)
        warnings.extend(source.warnings)
        labels = [text for text in source.texts if text.text.strip().upper() in VIEW_NAMES]
        names = [text for text in source.texts if text.text.strip().upper() not in VIEW_NAMES]
        found = list(dict.fromkeys(text.text.strip().upper() for text in names)) if names else ["*"]
        missing = [name for name in found if name not in settings]
        if missing:
            raise ValueError(f"Missing --fixture for {', '.join(missing)}; labels found: {', '.join(found)}")
        if not labels:
            raise ValueError(f"{path}: no view labels; fixture requires FRONT")
        owners = [min(names, key=lambda name: hypot(label.point[0] - name.point[0],
                                                   label.point[1] - name.point[1])).text.strip().upper()
                  if names else "*" for label in labels]
        assigned = [[] for _ in labels]
        for group in _groups(source.segments):
            box = _bounds(group)
            index = min(range(len(labels)), key=lambda i: _distance_to_box(labels[i].point, box))
            assigned[index].extend(group)
        by_fixture = {name: defaultdict(list) for name in found}
        for label, owner, segments in zip(labels, owners, assigned):
            view = VIEW_NAMES[label.text.strip().upper()]
            if not segments:
                warnings.append(f"{owner}: {label.text.strip().upper()} has no geometry")
            else:
                by_fixture[owner][view].extend(segments)
        for label, view_segments in by_fixture.items():
            name, mount = settings[label]
            if "front" not in view_segments:
                raise ValueError(f"{label}: fixture requires FRONT geometry")
            back_offset = 0
            if mount == "deck":
                if "side" in view_segments:
                    side = view_segments["side"]
                    back_offset = _bounds(side)[2] - _base_center(side)
                elif "left" in view_segments:
                    left = view_segments["left"]
                    back_offset = _base_center(left) - _bounds(left)[0]
            views = {view: _geometry(view_segments[view], view, mount, back_offset)
                     for view in VIEW_AXES if view in view_segments}
            fixtures.append({"name": name, "box": _box(views), "views": views})
    return {"fixtures": fixtures, "warnings": warnings}
