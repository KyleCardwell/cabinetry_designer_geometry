"""Render a wall face and its labels as an elevation DXF."""

from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from src.dxf.writer import DIMSTYLE_PAPER, TEXT_FONT, TEXT_STYLE, add_dimstyle, create_dxf_document, doc_to_bytes, frame_drawing, write_arcs_to_layer, write_lines_to_layer
from src.projection.hlr import EPSILON, HlrShape, hidden_line_removal, rect_polygon, visible_regions

from .arcs import flatten_outline, rejoin_arcs
from .dimensions import DEFAULT_PLOT_SCALE, add_dimensions
from .marks import add_callouts, add_marks
from .models import PayloadElevation, PayloadRoom
from .part_numbers import add_part_numbers


KIND_LAYERS = {
    "cabinet": "CABINETS",
    "face": "FACES",
    "filler": "FILLERS",
    "end_panel": "PANELS",
    "panel": "PANELS",
    "frame": "FRAMES",
    "shelf": "SHELVES",
    "toe_kick": "MOLDINGS",
    "furniture_base": "MOLDINGS",
    "countertop": "COUNTERTOPS",
    "top_mold": "MOLDINGS",
    "crown": "MOLDINGS",
    "light_rail": "MOLDINGS",
    "light_trough": "MOLDINGS",
    "bottom_cap": "MOLDINGS",
    "corbels": "MOLDINGS",
    "wall_end_panel": "PANELS",
    "opening": "OPENINGS",
    "casing": "OPENINGS",
    "soffit": "WALLS",
    "recess": "WALLS",
    "projection": "WALLS",
    "wing_wall": "WALLS",
    "section": "SECTIONS",
    "profile": "CABINETS",
    "accessory": "ACCESSORIES",
    "leg": "LEGS",
    "fixture": "FIXTURES",
}

# Kinds drawn hatched where they show (SPEC-42.2): a neighbour cut where it meets this wall face.
HATCHED = {"section"}
# ANSI31 lines are 1/8" apart at scale 1; 8 puts them 1" apart in the drawing (1/24" on paper at 1/2" = 1'-0").
HATCH_SCALE = 8

# Kinds whose hidden edges are left out rather than dashed (SPEC-42).
NEVER_DASHED = {"toe_kick", "furniture_base", "top_mold", "crown"}


def _edge_lines(part) -> tuple:
    """A part's own lines, plus its rectangle's sides when some are left open (SPEC-42.1)."""
    lines = tuple(((line.x1, line.z1), (line.x2, line.z2)) for line in part.lines)
    if not part.openEdges:
        return lines
    left, right, bottom, top = part.x, part.x + part.width, part.z, part.z + part.height
    sides = {
        "bottom": ((left, bottom), (right, bottom)),
        "right": ((right, bottom), (right, top)),
        "top": ((left, top), (right, top)),
        "left": ((left, bottom), (left, top)),
    }
    return tuple(side for name, side in sides.items() if name not in part.openEdges) + lines


def _opening_lines(openings) -> tuple:
    """The four sides of each door opening or profile line rectangle, in wall coordinates (SPEC-46.4, SPEC-50)."""
    lines = []
    for opening in openings:
        left, right = opening.x, opening.x + opening.width
        bottom, top = opening.z, opening.z + opening.height
        lines.extend([
            ((left, bottom), (right, bottom)),
            ((right, bottom), (right, top)),
            ((left, top), (right, top)),
            ((left, bottom), (left, top)),
        ])
    return tuple(lines)


def _add_tags(modelspace, details, by_id, plot_scale) -> None:
    """Style labels in each part's top-left corner, sized for paper (SPEC-46.4)."""
    for detail in details:
        if not detail.tag:
            continue
        h = DIMSTYLE_PAPER["dimtxt"] * plot_scale
        part = by_id[detail.partId]
        if part.width < 4 * h - 1e-9 or part.height < 2 * h - 1e-9:
            continue
        modelspace.add_text(
            detail.tag,
            height=h,
            dxfattribs={"layer": "DOOR_TAGS", "style": TEXT_STYLE},
        ).set_placement(
            (part.x + h / 2, part.z + part.height - h / 2), align=TextEntityAlignment.TOP_LEFT,
        )


def _polygons(region) -> list:
    """The non-empty polygons in a shapely region (a Polygon, MultiPolygon or GeometryCollection)."""
    if isinstance(region, Polygon):
        return [] if region.is_empty else [region]
    return [part for geom in getattr(region, "geoms", []) for part in _polygons(geom)]


def _shape_geometry(loops) -> tuple:
    """Flatten all loop edges and union outer closed loops as solid occluders."""
    segments, sources, polygons = [], [], []
    for loop in loops:
        points, arcs = flatten_outline(loop.points, closed=loop.closed)
        segments.extend(zip(points, points[1:] + (points[:1] if loop.closed else [])))
        sources.extend(arcs)
        if loop.closed:
            polygons.append(Polygon(points))
    # Inner loops are drawn, but only outer loops contribute opaque area.
    outer = [polygon for polygon in polygons if not any(
        other.area > polygon.area and other.contains(polygon) for other in polygons
    )]
    return unary_union(outer) if outer else Polygon(), tuple(segments), sources


def _all_segments_visible(segments, visible) -> bool:
    """Compare HLR coverage, allowing segments split at a touching boundary."""
    original = unary_union([LineString(segment) for segment in segments])
    shown = unary_union([
        LineString([(line.start.x, line.start.y), (line.end.x, line.end.y)])
        for line in visible
    ])
    return original.equals(shown)


def _add_interior_labels(modelspace, interiors, plot_scale) -> None:
    """Centre accessory text in boxes that fit its paper-scaled height and estimated width."""
    h = DIMSTYLE_PAPER["dimtxt"] * plot_scale
    for interior in interiors:
        for label in interior.labels:
            if label.height < h or label.width < 0.6 * h * len(label.text):
                continue
            modelspace.add_text(
                label.text,
                height=h,
                dxfattribs={"layer": "INTERIORS", "style": TEXT_STYLE},
            ).set_placement(
                (label.x + label.width / 2, label.z + label.height / 2),
                align=TextEntityAlignment.MIDDLE_CENTER,
            )


def _add_hatch(modelspace, layer, region, solid: bool = False) -> None:
    """One ANSI31 hatch per polygon of a region, holes included, or solid when asked (SPEC-44.1)."""
    for polygon in _polygons(region):
        if polygon.area <= EPSILON:
            continue
        hatch = modelspace.add_hatch(dxfattribs={"layer": layer})
        if solid:
            hatch.set_solid_fill(color=256)
        else:
            hatch.set_pattern_fill("ANSI31", scale=HATCH_SCALE)
        hatch.paths.add_polyline_path(list(polygon.exterior.coords)[:-1], is_closed=True, flags=1)
        for ring in polygon.interiors:
            hatch.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=16)


def _add_face_outline(modelspace, x0, x1, height, hidden=None, *, trim_left=False, trim_right=False) -> None:
    """A face's wall span, omitting trimmed sides (SL5.3.1) and hidden side spans (CS3)."""
    if not (trim_left or trim_right) and (hidden is None or not (hidden.left or hidden.right)):
        modelspace.add_lwpolyline(
            [(x0, 0), (x1, 0), (x1, height), (x0, height)],
            close=True,
            dxfattribs={"layer": "WALLS"},
        )
        return
    edges = [((x0, 0), (x1, 0)), ((x0, height), (x1, height))]
    for edge_x, trimmed, spans in (
        (x0, trim_left, hidden.left if hidden is not None else []),
        (x1, trim_right, hidden.right if hidden is not None else []),
    ):
        if trimmed:
            continue
        side = LineString([(edge_x, 0), (edge_x, height)])
        covered = unary_union([LineString([(edge_x, span.bottom), (edge_x, span.top)]) for span in spans])
        shown = side.difference(covered) if spans else side
        for line in getattr(shown, "geoms", [shown]):
            if not line.is_empty and line.length > EPSILON:
                edges.append(tuple(line.coords)[:2])
    for start, end in edges:
        modelspace.add_line(start, end, dxfattribs={"layer": "WALLS"})


def make_elevation_doc(
    elevation: PayloadElevation, room: PayloadRoom, plot_scale: float = DEFAULT_PLOT_SCALE,
    *, titles: bool = True,
) -> Drawing:
    doc = create_dxf_document(
        include_accessories=any(record.kind == "accessory" for record in elevation.shapes),
        include_legs=any(record.kind == "leg" for record in elevation.shapes),
        include_fixtures=any(record.kind == "fixture" for record in elevation.shapes),
        include_notes=bool(elevation.notes or elevation.callouts),
    )
    add_dimstyle(doc, plot_scale)
    # Dashes 1/4" and gaps 1/8" on paper at any plot scale (SPEC-43.1): DASHED is 1/2" + 1/4" at LTSCALE 1.
    doc.header["$LTSCALE"] = plot_scale / 2
    modelspace = doc.modelspace()
    wall_outlines = [(0, elevation, None)] if elevation.faces is None else [
        (face.dx, face, face.note) for face in elevation.faces
    ]
    for dx, face, note in wall_outlines:
        trim_left = face.trim is not None and face.trim.left is not None
        trim_right = face.trim is not None and face.trim.right is not None
        x0 = dx + (face.trim.left if trim_left else 0)
        x1 = dx + (face.trim.right if trim_right else face.length)
        if x1 - x0 <= EPSILON:
            continue
        _add_face_outline(
            modelspace, x0, x1, face.height, face.hiddenEdges,
            trim_left=trim_left, trim_right=trim_right,
        )
        if note is not None:
            modelspace.add_text(
                note,
                height=DIMSTYLE_PAPER["dimtxt"] * plot_scale,
                dxfattribs={"layer": "DIMENSIONS", "style": TEXT_STYLE},
            ).set_placement(
                ((x0 + x1) / 2, face.height - 0.25 * plot_scale),
                align=TextEntityAlignment.MIDDLE_CENTER,
            )

    parts = [
        part for part in elevation.parts
        if part.width > EPSILON and part.height > EPSILON
    ]
    outlines = {part.id: flatten_outline(part.outline) for part in parts if part.outline is not None}
    shapes = [
        HlrShape(
            id=part.id,
            polygon=Polygon(
                outlines[part.id][0],
                [[
                    (hole.x, hole.z), (hole.x + hole.width, hole.z),
                    (hole.x + hole.width, hole.z + hole.height), (hole.x, hole.z + hole.height),
                ] for hole in part.holes],
            ) if part.outline is not None else rect_polygon(
                part.x, part.z, part.width, part.height,
                [(hole.x, hole.z, hole.width, hole.height) for hole in part.holes],
            ),
            front=part.front,
            is_box=part.kind == "cabinet",
            covers_box_edges=part.coversBoxEdges,
            drop_hidden=part.kind in NEVER_DASHED,
            lines=_edge_lines(part),
            opaque=part.opaque,
            outlined=not part.openEdges,
            strips=tuple((strip.z1, strip.z2, strip.front) for strip in part.strips),
        )
        for part in parts
    ]
    by_id = {part.id: part for part in parts}
    detail_shapes = [
        HlrShape(
            id=f"{part.id}#door",
            polygon=rect_polygon(part.x, part.z, part.width, part.height),
            front=part.front,
            drop_hidden=True,
            lines=_opening_lines([*detail.openings, *detail.profileLines]) + tuple(
                ((line.x1, line.z1), (line.x2, line.z2)) for line in detail.miters
            ),
            opaque=False,
            outlined=False,
        )
        for detail in elevation.doorDetails if detail.openings or detail.profileLines or detail.miters
        for part in [by_id[detail.partId]]
    ]
    swing_shapes = [
        HlrShape(
            id=f"{part.id}#swing",
            polygon=rect_polygon(part.x, part.z, part.width, part.height),
            front=part.front,
            drop_hidden=True,
            lines=tuple(((line.x1, line.z1), (line.x2, line.z2)) for line in mark.lines),
            opaque=False,
            outlined=False,
        )
        for mark in elevation.swingMarks
        for part in [by_id[mark.partId]]
    ]
    interior_shapes = [
        HlrShape(
            id=f"{part.id}#interior",
            polygon=rect_polygon(part.x, part.z, part.width, part.height),
            front=part.front,
            drop_hidden=True,
            lines=tuple(((line.x1, line.z1), (line.x2, line.z2)) for line in record.lines),
            opaque=False,
            outlined=False,
        )
        for record in elevation.interiors
        for part in [by_id[record.partId]]
    ]
    glass_shapes = []
    for record in elevation.glassMarks:
        part = by_id[record.partId]
        by_weight = {}
        for line in record.lines:
            by_weight.setdefault(line.weight, []).append(((line.x1, line.z1), (line.x2, line.z2)))
        for weight, segments in by_weight.items():
            glass_shapes.append((HlrShape(
                id=f"{part.id}#glass{weight}" if weight is not None else f"{part.id}#glass",
                polygon=rect_polygon(part.x, part.z, part.width, part.height),
                front=part.front,
                drop_hidden=True,
                lines=tuple(segments),
                opaque=False,
                outlined=False,
            ), weight))
    pull_shapes = []
    pull_sources = {}
    for pull in elevation.pulls:
        part = by_id[pull.partId]
        for outline in pull.outlines:
            points, sources = flatten_outline(outline)
            shape_id = f"{part.id}#pull{len(pull_shapes)}"
            pull_sources[shape_id] = sources
            pull_shapes.append(HlrShape(
                id=shape_id,
                polygon=rect_polygon(part.x, part.z, part.width, part.height),
                front=part.front,
                drop_hidden=True,
                lines=tuple(zip(points, points[1:] + points[:1])),
                opaque=False,
                outlined=False,
            ))
    record_shapes = []
    record_sources = {}
    for record in elevation.shapes:
        part = by_id[record.partId]
        polygon, segments, sources = _shape_geometry(record.loops)
        shape_id = f"{part.id}#shape{len(record_shapes)}"
        record_sources[shape_id] = sources
        record_shapes.append(HlrShape(
            id=shape_id,
            polygon=polygon,
            front=part.front,
            drop_hidden=True,
            lines=segments,
            opaque=record.kind in {"leg", "fixture"},
            outlined=False,
            group=part.id if record.kind == "accessory" else None,
            group_front=-record.depth if record.kind == "accessory" else 0,
            group_opaque=record.kind == "accessory" and not polygon.is_empty,
        ))
    lines = hidden_line_removal(
        shapes + detail_shapes + swing_shapes + pull_shapes + interior_shapes
        + [shape for shape, _ in glass_shapes] + record_shapes
    )
    for part in parts:
        visible, hidden = lines[part.id]
        sources = outlines[part.id][1] if part.outline is not None else []
        visible, visible_arcs = rejoin_arcs(visible, sources)
        hidden, hidden_arcs = rejoin_arcs(hidden, sources)
        write_lines_to_layer(doc, KIND_LAYERS[part.kind], visible)
        write_lines_to_layer(doc, "HIDDEN", hidden)
        write_arcs_to_layer(doc, KIND_LAYERS[part.kind], visible_arcs)
        write_arcs_to_layer(doc, "HIDDEN", hidden_arcs)

    for shape in detail_shapes:
        write_lines_to_layer(doc, "DOOR_DETAILS", lines[shape.id][0])
    for shape in swing_shapes:
        write_lines_to_layer(doc, "SWING_MARKS", lines[shape.id][0])
    for shape in interior_shapes:
        write_lines_to_layer(doc, "INTERIORS", lines[shape.id][0])
    for shape, weight in glass_shapes:
        write_lines_to_layer(doc, "GLASS_MARKS", lines[shape.id][0], lineweight=weight)
    for shape in pull_shapes:
        visible, arcs = rejoin_arcs(lines[shape.id][0], pull_sources[shape.id])
        write_lines_to_layer(doc, "PULLS", visible)
        write_arcs_to_layer(doc, "PULLS", arcs)
    for record, shape in zip(elevation.shapes, record_shapes):
        block = record.block
        if block is not None and _all_segments_visible(shape.lines, lines[shape.id][0]):
            scale = -1 if block.mirror else 1
            if block.name not in doc.blocks:
                definition = doc.blocks.new(block.name)
                for loop in record.loops:
                    definition.add_lwpolyline([
                        ((point[0] - block.x) * scale, point[1] - block.z,
                         (point[2] if len(point) == 3 else 0) * scale)
                        for point in loop.points
                    ], format="xyb", close=loop.closed, dxfattribs={"layer": "0"})
            modelspace.add_blockref(
                block.name, (block.x, block.z),
                dxfattribs={"layer": KIND_LAYERS[record.kind], "xscale": scale},
            )
            continue
        visible, arcs = rejoin_arcs(lines[shape.id][0], record_sources[shape.id])
        write_lines_to_layer(doc, KIND_LAYERS[record.kind], visible)
        write_arcs_to_layer(doc, KIND_LAYERS[record.kind], arcs)
    _add_tags(modelspace, elevation.doorDetails, by_id, plot_scale)
    _add_interior_labels(modelspace, elevation.interiors, plot_scale)

    regions = visible_regions(shapes + record_shapes, {part.id for part in parts if part.kind in HATCHED})
    for part in parts:
        if part.id in regions:
            _add_hatch(modelspace, KIND_LAYERS[part.kind], regions[part.id])

    add_dimensions(modelspace, elevation.dimensions)
    add_marks(modelspace, elevation.marks, plot_scale)

    if titles:
        # The title sits under the lowest horizontal dimension line or moved text (SPEC-43, 43.1, 43.2); with none, where it always has.
        low = min([
            0.0,
            *(dimension.at for dimension in elevation.dimensions if dimension.orientation == "horizontal"),
            *(dimension.textZ for dimension in elevation.dimensions
              if dimension.orientation == "horizontal" and dimension.textZ is not None),
        ])

        wall_label = elevation.wallLabel
        if elevation.side == "back":
            wall_label += " (back)"
        for text, position, height in [
            (elevation.title.upper(), (0, low - 12), 4),
            (wall_label, (0, low - 18), 3),
            (room.name, (0, low - 23), 3),
        ]:
            modelspace.add_text(
                text,
                dxfattribs={"layer": "TEXT", "style": TEXT_STYLE, "insert": position, "height": height},
            )

    add_part_numbers(modelspace, elevation.partNumbers)
    if elevation.notes:
        h = DIMSTYLE_PAPER["dimtxt"] * plot_scale
        font = fonts.make_font(TEXT_FONT, h)
        for note in elevation.notes:
            measured = font.text_width(note.text)
            width_factor = max(0.5, min(1, note.maxWidth / measured)) if measured > 0 else 1
            modelspace.add_text(
                note.text,
                height=h,
                dxfattribs={"layer": "NOTES", "style": TEXT_STYLE, "width": width_factor},
            ).set_placement((note.x, note.z), align=TextEntityAlignment.MIDDLE_CENTER)
    add_callouts(modelspace, elevation.callouts, plot_scale)
    frame_drawing(doc, plot_scale)
    doc.update_extents()
    return doc


def build_elevation_dxf(
    elevation: PayloadElevation, room: PayloadRoom, plot_scale: float = DEFAULT_PLOT_SCALE,
) -> bytes:
    return doc_to_bytes(make_elevation_doc(elevation, room, plot_scale))
