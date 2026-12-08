"""
Core DXF document builder using ezdxf.

Manages layer creation, line styles, and provides helpers
for writing Line2D segments to named layers.
"""

from __future__ import annotations
from math import degrees
from pathlib import Path
from typing import TYPE_CHECKING
import ezdxf
from ezdxf import bbox
from ezdxf import units
from ezdxf.document import Drawing
from ezdxf.fonts import fonts
from ..models.geometry import Line2D

if TYPE_CHECKING:
    from ..drawing.arcs import OutlineArc


# Standard layer definitions: (color_index, linetype, lineweight)
# AutoCAD Color Index: 1=red, 7=black on paper/white on dark screens, 8=dark grey.
# Lineweights are in 1/100 mm (SPEC-43.1): walls heaviest, countertops next, openings and markers medium,
# panels/fillers/frames/moldings and dimensions/text/hidden lines fine (0.18 mm ≈ 0.5 pt), sections lighter,
# cabinet boxes, door/drawer face outlines and door details finest (0.09 mm ≈ 0.25 pt, SPEC-50.16, 50.17).
LAYER_DEFS = {
    "WALLS":      (7, "CONTINUOUS", 50),
    "CABINETS":   (7, "CONTINUOUS", 9),
    "FACES":      (7, "CONTINUOUS", 9),
    "FILLERS":    (7, "CONTINUOUS", 18),
    "PANELS":     (7, "CONTINUOUS", 18),
    "FRAMES":     (7, "CONTINUOUS", 18),
    "SHELVES":    (7, "CONTINUOUS", 18),
    "COUNTERTOPS": (7, "CONTINUOUS", 35),
    "MOLDINGS":   (7, "CONTINUOUS", 18),
    "OPENINGS":   (7, "CONTINUOUS", 25),
    "SECTIONS":   (8, "CONTINUOUS", 13),
    "HIDDEN":     (8, "DASHED", 18),
    "DIMENSIONS": (7, "CONTINUOUS", 18),
    # Centrelines are as light as dimensions (SPEC-43.3).
    "CENTERLINES": (7, "CENTER", 18),
    "TEXT":       (7, "CONTINUOUS", 18),
    # Elevation markers in plan (SPEC-45.1).
    "MARKERS":    (7, "CONTINUOUS", 25),
    # finest, same as face outlines (SPEC-46.4, 50.16)
    "DOOR_DETAILS": (7, "CONTINUOUS", 9),
    "SWING_MARKS":  (7, "DASHED", 9),
    "INTERIORS":    (7, "CONTINUOUS", 9),
    "GLASS_MARKS":  (7, "CONTINUOUS", 9),
    "PULLS":        (7, "CONTINUOUS", 13),
    "DOOR_TAGS":    (7, "CONTINUOUS", 18),
    "PART_NUMBERS": (1, "CONTINUOUS", 18),
    "FRAME":      (7, "CONTINUOUS", 0),
}

# Optional layers stay separate so documents without shapes keep their bytes.
ACCESSORY_LAYER_DEFS = {"ACCESSORIES": (7, "CONTINUOUS", 13)}
LEG_LAYER_DEFS = {"LEGS": (7, "CONTINUOUS", 18)}
FIXTURE_LAYER_DEFS = {"FIXTURES": (7, "CONTINUOUS", 13)}
NOTE_LAYER_DEFS = {"NOTES": (7, "CONTINUOUS", 18)}
SHEET_LAYER_DEFS = {
    "BORDER": (7, "CONTINUOUS", 35), "TITLE": (7, "CONTINUOUS", 18),
    "LOGO": (7, "CONTINUOUS", 18), "SPEC": (7, "CONTINUOUS", 18),
    "DIVIDER": (7, "CONTINUOUS", 25),
}

# Every label and dimension uses one text style (SPEC-43.1). The DXF names the font; the viewer supplies it.
TEXT_STYLE = "FF_TEXT"
TEXT_FONT = "arial.ttf"
TEXT_FAMILY = "Arial"
TITLE_STYLE = "FF_TITLE"
TITLE_FONT = "ArchitectsDaughter-Regular.ttf"
TITLE_FAMILY = "Architects Daughter"

FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
fonts.font_manager.scan_folder(FONT_DIR)

# Space left around everything drawn, paper inches: 1/2" is 12" at 1/2" = 1'-0".
DRAWING_PADDING = 0.5


def create_dxf_document(*, include_accessories: bool = False, include_legs: bool = False,
                        include_fixtures: bool = False, include_sheet: bool = False,
                        include_notes: bool = False) -> Drawing:
    """Create a new DXF document with standard layers and linetypes."""
    doc = ezdxf.new("R2010")
    doc.units = units.IN
    doc.header["$MEASUREMENT"] = 0  # English/imperial
    doc.header["$LUNITS"] = 4       # Architectural
    doc.header["$LUPREC"] = 4       # Display to 1/16 inch
    doc.header["$PDMODE"] = 1       # Frame points contribute extents without drawing
    doc.header["$PDSIZE"] = 0

    # Ensure linetypes exist
    if "CENTER" not in doc.linetypes:
        doc.linetypes.add(
            "CENTER",
            pattern=[1.25, 0.75, -0.125, 0.125, -0.125],
            description="Center ____ _ ____ _ ____",
        )
    if "DASHED" not in doc.linetypes:
        doc.linetypes.add(
            "DASHED",
            pattern=[0.75, 0.5, -0.25],
            description="Dashed ---- ---- ----",
        )

    doc.header["$LWDISPLAY"] = 1    # show lineweights

    # Create layers
    layer_defs = (LAYER_DEFS | (ACCESSORY_LAYER_DEFS if include_accessories else {})
                  | (LEG_LAYER_DEFS if include_legs else {})
                  | (FIXTURE_LAYER_DEFS if include_fixtures else {})
                  | (SHEET_LAYER_DEFS if include_sheet else {})
                  | (NOTE_LAYER_DEFS if include_notes else {}))
    for layer_name, (color, linetype, lineweight) in layer_defs.items():
        doc.layers.add(layer_name, color=color, linetype=linetype, lineweight=lineweight)
    doc.layers.get("FRAME").dxf.plot = 1

    style = doc.styles.new(TEXT_STYLE, dxfattribs={"font": TEXT_FONT})
    style.set_extended_font_data(family=TEXT_FAMILY, italic=False, bold=False)
    if include_sheet:
        title_style = doc.styles.new(TITLE_STYLE, dxfattribs={"font": TITLE_FONT})
        title_style.set_extended_font_data(family=TITLE_FAMILY, italic=False, bold=False)

    return doc


# The dimension style (SPEC-43). Sizes are paper inches; DIMSCALE (the plot scale) makes them drawing inches.
DIMSTYLE = "FF"
DIMSTYLE_PAPER = {
    "dimtxt": 0.09375,  # 3/32" text (SPEC-43.1)
    "dimtsz": 0.0625,   # architectural ticks, not arrows
    "dimexo": 0.0625,   # extension lines start 1/16" off the drawing
    "dimexe": 0.0625,   # and run 1/16" past the dimension line
    "dimgap": 0.0625,   # 1/16" gap on each side of the centred text
}


def add_dimstyle(doc: Drawing, plot_scale: float) -> None:
    """The FF dimension style (SPEC-43, 43.1, DM7): fractional inches to 1/16", ticks, text centred on the line, in
    FF_TEXT. The inch mark comes with the designer's text; ezdxf doesn't write DIMPOST, so a dimension
    CAD re-measures has none."""
    style = doc.dimstyles.new(DIMSTYLE)
    for key, value in DIMSTYLE_PAPER.items():
        style.dxf.set(key, value)
    style.dxf.dimscale = plot_scale
    style.dxf.dimtxsty = TEXT_STYLE
    style.dxf.dimtad = 0        # text centred on the dimension line
    style.dxf.dimtix = 1        # keep text inside unless the designer moves it
    style.dxf.dimtih = 0        # text aligned with the line, inside
    style.dxf.dimtoh = 0        # and outside
    style.dxf.dimlunit = 5      # fractional
    style.dxf.dimdec = 4        # to 1/16"
    style.dxf.dimfrac = 2       # not stacked: 30 1/2
    style.dxf.dimdsep = ord(".")


def write_lines_to_layer(
    doc: Drawing,
    layer_name: str,
    lines: list[Line2D],
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    lineweight: int | None = None,
) -> None:
    """Write a list of Line2D segments to a named layer in modelspace."""
    msp = doc.modelspace()
    dxfattribs = {"layer": layer_name}
    if lineweight is not None:
        dxfattribs["lineweight"] = lineweight
    for line in lines:
        msp.add_line(
            (line.start.x + offset_x, line.start.y + offset_y),
            (line.end.x + offset_x, line.end.y + offset_y),
            dxfattribs=dxfattribs,
        )


def write_arcs_to_layer(doc: Drawing, layer_name: str, arcs: list[OutlineArc]) -> None:
    """Write circular edges in degrees; DXF ARC always walks counter-clockwise."""
    for arc in arcs:
        start, end = arc.start_angle, arc.end_angle
        if not arc.ccw:
            start, end = end, start
        doc.modelspace().add_arc(
            arc.center, arc.radius, degrees(start) % 360, degrees(end) % 360,
            dxfattribs={"layer": layer_name},
        )


def add_text(
    doc: Drawing,
    text: str,
    x: float,
    y: float,
    height: float = 3.0,
    layer: str = "TEXT",
) -> None:
    """Add a text entity to the DXF."""
    msp = doc.modelspace()
    msp.add_text(
        text,
        dxfattribs={
            "layer": layer,
            "height": height,
            "insert": (x, y),
        },
    )


def frame_drawing(doc: Drawing, plot_scale: float, *, padding: float = DRAWING_PADDING) -> None:
    """Frame all geometry with paper-inch padding; zero padding adds no FRAME points."""
    extents = bbox.extents(doc.modelspace())
    if not extents.has_data:
        return
    pad = padding * plot_scale
    x0, y0 = extents.extmin.x - pad, extents.extmin.y - pad
    x1, y1 = extents.extmax.x + pad, extents.extmax.y + pad
    # ezdxf copies these into $EXTMIN/$EXTMAX/$LIMMIN/$LIMMAX when it writes; setting the header directly gets overwritten.
    doc.modelspace().dxf.extmin = (x0, y0, 0)
    doc.modelspace().dxf.extmax = (x1, y1, 0)
    doc.modelspace().dxf.limmin = (x0, y0)
    doc.modelspace().dxf.limmax = (x1, y1)
    doc.set_modelspace_vport(
        height=y1 - y0,
        center=((x0 + x1) / 2, (y0 + y1) / 2),
        dxfattribs={"aspect_ratio": (x1 - x0) / (y1 - y0)},
    )
    if padding:
        for corner in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            doc.modelspace().add_point(corner, dxfattribs={"layer": "FRAME"})


def doc_to_bytes(doc: Drawing) -> bytes:
    """Serialize a DXF document to bytes."""
    import io
    stream = io.StringIO()
    doc.write(stream)
    return doc.encode(stream.getvalue())
