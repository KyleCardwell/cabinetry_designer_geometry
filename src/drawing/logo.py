"""Fit filled SVG outlines into the sheet company box as vector hatches (SL2)."""

import io
import logging
from math import isfinite

from ezdxf import path as ezpath
from ezdxf.document import Drawing
from svgelements import (
    SVG, Arc, Close, CubicBezier, Line, Move, Path, QuadraticBezier, Shape,
)

from .sheet_templates import ARCH_D, SheetTemplate


logger = logging.getLogger(__name__)
SHAPE_TAGS = {"path", "rect", "circle", "ellipse", "polygon", "polyline"}
CONTAINER_TAGS = {"svg", "g", "use"}


def _element_paths(svg_path: Path, point) -> list[ezpath.Path]:
    """Convert curves before flattening; filled open subpaths close implicitly."""
    paths = []
    for subpath in svg_path.as_subpaths():
        path = None
        for segment in subpath:
            if isinstance(segment, Move):
                path = ezpath.Path(point(segment.end))
            elif path is not None:
                if isinstance(segment, Close):
                    path.close()
                elif isinstance(segment, Line):
                    path.line_to(point(segment.end))
                elif isinstance(segment, QuadraticBezier):
                    path.curve3_to(point(segment.end), point(segment.control))
                elif isinstance(segment, CubicBezier):
                    path.curve4_to(point(segment.end), point(segment.control1), point(segment.control2))
                elif isinstance(segment, Arc):
                    for curve in segment.as_cubic_curves():
                        path.curve4_to(point(curve.end), point(curve.control1), point(curve.control2))
        if path is not None and len(path):
            path.close()
            paths.append(path)
    return paths


def add_logo(doc: Drawing, text: str, plot_scale: float,
             *, template: SheetTemplate = ARCH_D) -> None:
    """Insert one LOGO block; invalid or unfilled SVGs warn and leave it absent."""
    block = None
    try:
        svg = SVG.parse(io.StringIO(text), reify=True, on_error="raise")
        if not isinstance(svg, SVG):
            raise ValueError("document is not an SVG")
        elements = []
        ignored = set()
        for element in svg.elements():
            tag = element.values.get("tag")
            if tag in CONTAINER_TAGS:
                continue
            if tag not in SHAPE_TAGS or not isinstance(element, Shape):
                ignored.add(tag or type(element).__name__)
                continue
            if element.fill.value is None:
                continue
            path = Path(element)
            # Rectangles can retain rotations/skews even after SVG.parse(reify=True).
            path.reify()
            bounds = path.bbox()
            if bounds is not None and all(isfinite(v) for v in bounds):
                if bounds[2] > bounds[0] and bounds[3] > bounds[1]:
                    elements.append((path, bounds))
        if not elements:
            raise ValueError("no filled logo geometry")

        # Use transformed filled bounds, so SVG viewport padding cannot shrink the logo.
        left = min(bounds[0] for _, bounds in elements)
        top = min(bounds[1] for _, bounds in elements)
        right = max(bounds[2] for _, bounds in elements)
        bottom = max(bounds[3] for _, bounds in elements)
        uc, vc = (left + right) / 2, (top + bottom) / 2
        scale = min(template.logo_fit[0] / (bottom - top),
                    template.logo_fit[1] / (right - left))

        def point(p):
            return ((template.logo_center[0] + scale * (p.y - vc)) * plot_scale,
                    (template.logo_center[1] + scale * (p.x - uc)) * plot_scale)

        block = doc.blocks.new("LOGO")
        for path, _ in elements:
            # Separate SVG elements must never punch holes in one another.
            ezpath.render_hatches(
                block, _element_paths(path, point), edge_path=False,
                distance=.005 * plot_scale, segments=4,
                dxfattribs={"layer": "LOGO", "color": 256},
            )
        if not len(block):
            raise ValueError("no filled logo geometry")
    except Exception as exc:
        # SVG and geometry libraries raise different errors for malformed input.
        if block is not None:
            doc.blocks.delete_block("LOGO", safe=False)
        logger.warning("Sheet logo omitted (%s): %s", type(exc).__name__, exc)
        return

    doc.modelspace().add_blockref("LOGO", (0, 0), dxfattribs={"layer": "LOGO"})
    if ignored:
        logger.warning("Sheet logo ignored unsupported SVG elements: %s", ", ".join(sorted(ignored)))
