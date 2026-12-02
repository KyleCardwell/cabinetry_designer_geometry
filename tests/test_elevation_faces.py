"""Combined elevation face outlines and supplied depth notes (SPEC-CE step b)."""

import copy

import ezdxf
import pytest
from ezdxf.enums import TextEntityAlignment
from pydantic import ValidationError

from src.drawing.elevation_dxf import build_elevation_dxf, make_elevation_doc
from src.drawing.models import PayloadElevation, PayloadRoom


ROOM = PayloadRoom(id="room", name="Combined walls")
ELEVATION = {
    "key": "combined", "letter": "A", "wallId": "C", "side": "front",
    "title": "Elevation A", "wallLabel": "C / B / A", "length": 240, "height": 96,
}
FACES = [
    {"key": "C", "wallId": "C", "side": "front", "wallLabel": "C",
     "dx": 0, "depth": 0, "length": 80, "height": 96},
    {"key": "B:back", "wallId": "B", "side": "back", "wallLabel": "B",
     "dx": 80, "depth": -16, "length": 60, "height": 96, "note": '16" back'},
    {"key": "A", "wallId": "A", "side": "front", "wallLabel": "A",
     "dx": 140, "depth": 0, "length": 100, "height": 96, "note": None},
]


def _rectangles(modelspace):
    rectangles = list(modelspace.query('LWPOLYLINE[layer=="WALLS"]'))
    assert all(rectangle.closed for rectangle in rectangles)
    return [list(rectangle.get_points("xy")) for rectangle in rectangles]


def test_combined_face_rectangles_and_centred_note():
    for scale, middle_height in ((24, 96), (48, 72)):
        faces = copy.deepcopy(FACES)
        faces[1]["height"] = middle_height
        elevation = PayloadElevation.model_validate({**ELEVATION, "faces": faces})
        assert elevation.model_dump(exclude_defaults=True)["faces"] == [
            {key: value for key, value in face.items() if value is not None} for face in faces
        ]
        msp = make_elevation_doc(elevation, ROOM, scale).modelspace()
        assert _rectangles(msp) == [
            [(0, 0), (80, 0), (80, 96), (0, 96)],
            [(80, 0), (140, 0), (140, middle_height), (80, middle_height)],
            [(140, 0), (240, 0), (240, 96), (140, 96)],
        ]
        notes = list(msp.query('TEXT[layer=="DIMENSIONS"]'))
        assert len(notes) == 1
        note = notes[0]
        alignment, position, _ = note.get_placement()
        assert note.dxf.text == '16" back'
        assert alignment == TextEntityAlignment.MIDDLE_CENTER
        assert tuple(position) == (110, middle_height - 0.25 * scale, 0)
        assert note.dxf.style == "FF_TEXT"
        assert note.dxf.height == 0.09375 * scale


def test_without_faces_keeps_single_outline_and_null_has_identical_dxf(monkeypatch):
    monkeypatch.setattr(ezdxf.options, "write_fixed_meta_data_for_testing", True)
    elevation = PayloadElevation.model_validate(ELEVATION)
    assert "faces" not in elevation.model_dump(exclude_defaults=True)
    msp = make_elevation_doc(elevation, ROOM).modelspace()
    assert _rectangles(msp) == [[(0, 0), (240, 0), (240, 96), (0, 96)]]
    assert not list(msp.query('TEXT[layer=="DIMENSIONS"]'))
    explicit_null = PayloadElevation.model_validate({**ELEVATION, "faces": None})
    assert build_elevation_dxf(elevation, ROOM) == build_elevation_dxf(explicit_null, ROOM)


def test_faces_validate_shape_and_fit_with_tolerance():
    for patch in (
        {"dx": 200, "length": 60},  # Anchor: face ends at 260 in a 240 elevation.
        {"dx": 160 + 2e-6}, {"height": 96 + 2e-6},
        {"dx": -1}, {"length": 0}, {"height": 0},
        {"note": ""}, {"side": "left"}, {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            PayloadElevation.model_validate({**ELEVATION, "faces": [{**FACES[0], **patch}]})
    for field in ("key", "wallId", "side", "wallLabel", "dx", "depth", "length", "height"):
        face = {key: value for key, value in FACES[0].items() if key != field}
        with pytest.raises(ValidationError):
            PayloadElevation.model_validate({**ELEVATION, "faces": [face]})
    for patch in ({"dx": 160 + 0.5e-6}, {"height": 96 + 0.5e-6}, {"depth": 16, "note": '16" out'}):
        PayloadElevation.model_validate({**ELEVATION, "faces": [{**FACES[0], **patch}]})


def test_hidden_edge_spans_leave_the_seam_out_of_both_faces():
    """CS3 (Kyle 2026-10-23): a soffit or crown across a seam hides both faces' edges there."""
    faces = copy.deepcopy(FACES)
    faces[1]["hiddenEdges"] = {"left": [{"bottom": 84, "top": 96}], "right": [{"bottom": 84, "top": 96}]}
    faces[2]["hiddenEdges"] = {"left": [{"bottom": 30, "top": 40}, {"bottom": 84, "top": 96}]}
    elevation = PayloadElevation.model_validate({**ELEVATION, "faces": faces})
    msp = make_elevation_doc(elevation, ROOM, 24).modelspace()
    assert [list(r.get_points("xy")) for r in msp.query('LWPOLYLINE[layer=="WALLS"]')] == [
        [(0, 0), (80, 0), (80, 96), (0, 96)],
    ]
    lines = sorted(
        tuple(round(value, 6) for value in (line.dxf.start.x, line.dxf.start.y, line.dxf.end.x, line.dxf.end.y))
        for line in msp.query('LINE[layer=="WALLS"]')
    )
    assert lines == sorted([
        (80, 0, 140, 0), (80, 96, 140, 96), (80, 0, 80, 84), (140, 0, 140, 84),
        (140, 0, 240, 0), (140, 96, 240, 96), (140, 0, 140, 30), (140, 40, 140, 84), (240, 0, 240, 96),
    ])


def test_hidden_edge_span_must_run_upward():
    faces = copy.deepcopy(FACES)
    faces[1]["hiddenEdges"] = {"left": [{"bottom": 96, "top": 84}]}
    with pytest.raises(ValidationError):
        PayloadElevation.model_validate({**ELEVATION, "faces": faces})


@pytest.mark.parametrize(
    "hidden_edges, expected_rectangles, expected_lines",
    [
        (None, [[(0, 0), (120, 0), (120, 96), (0, 96)]], []),
        (
            {"left": [{"bottom": 0, "top": 96}]},
            [],
            [(0, 0, 120, 0), (0, 96, 120, 96), (120, 0, 120, 96)],
        ),
        (
            {"left": [{"bottom": 0, "top": 96}], "right": [{"bottom": 0, "top": 96}]},
            [],
            [(0, 0, 120, 0), (0, 96, 120, 96)],
        ),
    ],
    ids=["no-hidden-edges", "left-hidden", "both-sides-hidden"],
)
def test_single_face_hidden_edges_omit_cut_off_sides_sl5_3(hidden_edges, expected_rectangles, expected_lines):
    """Leave full-height cut-off sides out of a single-face wall outline (SL5.3)."""
    payload = {**ELEVATION, "length": 120}
    if hidden_edges is not None:
        payload["hiddenEdges"] = hidden_edges
    elevation = PayloadElevation.model_validate(payload)
    msp = make_elevation_doc(elevation, ROOM).modelspace()
    assert _rectangles(msp) == expected_rectangles
    lines = [
        (line.dxf.start.x, line.dxf.start.y, line.dxf.end.x, line.dxf.end.y)
        for line in msp.query('LINE[layer=="WALLS"]')
    ]
    assert sorted(lines) == sorted(expected_lines)


@pytest.mark.parametrize(
    "patch, expected_rectangles, expected_lines, expected_notes",
    [
        (
            {"trim": {"left": 20}}, [],
            [(20, 0, 120, 0), (20, 96, 120, 96), (120, 0, 120, 96)], [],
        ),
        (
            {"trim": {"left": 20, "right": 90}}, [],
            [(20, 0, 90, 0), (20, 96, 90, 96)], [],
        ),
        (
            {"faces": [
                {**FACES[0], "key": "A", "dx": 0, "length": 26.5,
                 "trim": {"left": 20.5}, "note": '16" back'},
                {**FACES[2], "key": "B", "dx": 26.5, "length": 84},
            ]},
            [[(26.5, 0), (110.5, 0), (110.5, 96), (26.5, 96)]],
            [(20.5, 0, 26.5, 0), (20.5, 96, 26.5, 96), (26.5, 0, 26.5, 96)],
            [('16" back', (23.5, 90, 0))],
        ),
        (
            {"faces": [{**FACES[0], "dx": 0, "length": 26.5,
                        "trim": {"left": 26.5}, "note": '16" back'}]},
            [], [], [],
        ),
    ],
    ids=["left-trim", "both-sides-trim", "combined-face-trim", "empty-face"],
)
def test_trimmed_wall_outlines_and_centred_notes_sl5_3_1(
    patch, expected_rectangles, expected_lines, expected_notes,
):
    """Stop wall outlines at cut-off ends and centre notes on the remaining span (SL5.3.1)."""
    elevation = PayloadElevation.model_validate({**ELEVATION, "length": 120, **patch})
    msp = make_elevation_doc(elevation, ROOM, 24).modelspace()
    assert _rectangles(msp) == expected_rectangles
    lines = [
        (line.dxf.start.x, line.dxf.start.y, line.dxf.end.x, line.dxf.end.y)
        for line in msp.query('LINE[layer=="WALLS"]')
    ]
    assert sorted(lines) == sorted(expected_lines)
    notes = list(msp.query('TEXT[layer=="DIMENSIONS"]'))
    assert [(note.dxf.text, tuple(note.get_placement()[1])) for note in notes] == expected_notes
    assert all(note.get_placement()[0] == TextEntityAlignment.MIDDLE_CENTER for note in notes)


def test_trim_requires_ordered_limits_within_owning_wall_sl5_3_1():
    """Reject reversed trim limits and limits outside the owning face or elevation (SL5.3.1)."""
    for trim in (
        {"left": 20, "right": 10},
        {"left": -1}, {"right": -1},
        {"left": 121}, {"right": 121},
        {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            PayloadElevation.model_validate({**ELEVATION, "length": 120, "trim": trim})
        with pytest.raises(ValidationError):
            PayloadElevation.model_validate({
                **ELEVATION, "faces": [{**FACES[0], "length": 120, "trim": trim}],
            })
