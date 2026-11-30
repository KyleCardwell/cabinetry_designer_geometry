"""Hand-checked sheet logo geometry and rendering anchors (SL2)."""

import io
import logging

import ezdxf
import numpy as np
import pytest
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration, LineweightPolicy
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
from ezdxf.entities.boundary_paths import PolylinePath
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from pydantic import ValidationError

from src.drawing.models import PayloadSheet
from src.drawing.sheet import make_sheet_doc
from src.dxf.writer import doc_to_bytes


SHEET = {"jobTitle": "", "jobAddress": "", "date": "", "page": "", "revisions": []}
RING = '<path d="M0 0 H100 V20 H0 Z M40 5 H60 V15 H40 Z"/>'


def svg(body, viewbox="0 0 100 20"):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{viewbox}">{body}</svg>'


def sheet_doc(text):
    return make_sheet_doc([], PayloadSheet(**SHEET, logoSvg=text), 24)


def boundary_bounds(boundary):
    assert isinstance(boundary, PolylinePath)
    assert boundary.is_closed
    xs, ys, _ = zip(*boundary.vertices)
    return min(xs), min(ys), max(xs), max(ys)


@pytest.mark.parametrize("text, expected", [
    (svg(RING), [[(382.5, -56.25, 405, 56.25), (388.125, -11.25, 399.375, 11.25)]]),
    (svg('<path d="M0 0 H100 V2 H0 Z"/><path d="M0 18 H10 V20 H0 Z"/>'),
     [[(382.5, -56.25, 384.75, 56.25)], [(402.75, -56.25, 405, -45)]]),
    (svg('<g transform="scale(2)"><rect width="50" height="10"/></g>'),
     [[(382.5, -56.25, 405, 56.25)]]),
    (svg('<rect width="20" height="100" transform="translate(100 0) rotate(90)"/>'),
     [[(382.5, -56.25, 405, 56.25)]]),
    (svg('<rect width="200" height="10"/>', "0 0 200 10"),
     [[(389.925, -76.5, 397.575, 76.5)]]),
])
def test_fits_and_rotates_filled_elements_with_polyline_holes_sl2(text, expected):
    doc = sheet_doc(text)
    doc = ezdxf.read(io.StringIO(doc_to_bytes(doc).decode(doc.output_encoding)))
    inserts = list(doc.modelspace().query('INSERT[name=="LOGO"]'))
    assert len(inserts) == 1
    assert tuple(inserts[0].dxf.insert) == (0, 0, 0)
    layer = doc.layers.get("LOGO")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (7, "CONTINUOUS", 18)
    hatches = list(doc.blocks["LOGO"])
    assert len(hatches) == len(expected)
    for hatch, boundaries in zip(hatches, expected):
        assert hatch.dxftype() == "HATCH"
        assert hatch.dxf.solid_fill == 1
        assert (hatch.dxf.layer, hatch.dxf.color) == ("LOGO", 256)
        assert len(hatch.paths) == len(boundaries)
        for boundary, bounds in zip(hatch.paths, boundaries):
            assert boundary_bounds(boundary) == pytest.approx(bounds)


def test_pdf_frontend_draws_the_ring_black_and_its_hole_white_sl2():
    doc = sheet_doc(svg(RING))
    fig = Figure(figsize=(36, 24), dpi=50, facecolor="white")
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_axis_off()
    ax.set_xlim(-432, 432)
    ax.set_ylim(-288, 288)
    config = Configuration(
        background_policy=BackgroundPolicy.WHITE,
        lineweight_policy=LineweightPolicy.ABSOLUTE,
        lineweight_scaling=72 / 25.4,
        min_lineweight=0,
    )
    Frontend(RenderContext(doc), MatplotlibBackend(ax, adjust_figure=False), config=config).draw_layout(
        doc.modelspace(), finalize=False,
    )
    canvas.draw()
    pixels = np.asarray(canvas.buffer_rgba())
    for point, expected in [((393.75, 0), (255, 255, 255)), ((385, 0), (0, 0, 0))]:
        x, y = ax.transData.transform(point)
        assert tuple(pixels[int(pixels.shape[0] - y), int(x), :3]) == expected
    fig.clear()


def test_omits_invalid_or_unfilled_logos_and_limits_payload_text_sl2(caplog):
    for payload, warns in [
        ({"logoSvg": "not an svg"}, True),
        ({"logoSvg": svg('<rect width="100" height="20" fill="none"/>')}, True),
        ({"logoSvg": "<svg/>"}, True),
        ({"logoSvg": '<rect width="100" height="20"/>'}, True),
        ({"logoSvg": None}, False),
        ({}, False),
    ]:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="src.drawing.logo"):
            doc = make_sheet_doc([], PayloadSheet(**SHEET, **payload), 24)
        assert not doc.modelspace().query('INSERT[name=="LOGO"]')
        assert "LOGO" not in doc.blocks
        warnings = [record for record in caplog.records if record.name == "src.drawing.logo"]
        assert len(warnings) == int(warns)
    assert len(PayloadSheet(**SHEET, logoSvg="X" * 500_000).logoSvg) == 500_000
    with pytest.raises(ValidationError):
        PayloadSheet(**SHEET, logoSvg="X" * 500_001)
