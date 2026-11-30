"""Part number payloads and boxed elevation badges (GC5)."""

import base64
import copy
import io
import json
import zipfile
from pathlib import Path

import ezdxf
import pytest
from ezdxf import bbox
from ezdxf.enums import TextEntityAlignment
from pydantic import ValidationError

from src.drawing.bundle import draw
from src.drawing.models import PayloadElevation, PayloadPartNumber

PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "g1_payload.json").read_text())
BADGE = {"key": "a", "text": "1", "x": 15, "z": 19.25, "width": 6, "height": 4.5, "leader": None}
NOTE_PART = {"id": "cabinet", "kind": "cabinet", "x": 0, "z": 0, "width": 30,
             "height": 34.5, "back": 0, "front": 24, "coversBoxEdges": False}
NOTE = {"partId": "cabinet", "text": "MAPLE BOX", "x": 15, "z": 4.5, "maxWidth": 30}


def _dxf(badges=None, scale=24, notes=None):
    payload = copy.deepcopy(PAYLOAD)
    payload["elevations"] = payload["elevations"][:1]
    payload["plotScale"] = scale
    if badges is not None:
        payload["elevations"][0]["partNumbers"] = badges
    if notes is not None:
        payload["elevations"][0]["parts"] = [NOTE_PART]
        payload["elevations"][0]["notes"] = notes
    archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(draw(payload)["zip_base64"])))
    return ezdxf.read(io.StringIO(archive.read("elevation-A.dxf").decode("utf-8")))


def _entities(doc):
    return list(doc.modelspace().query('*[layer=="PART_NUMBERS"]'))


def _assert_box(hatch, outline, corners):
    assert hatch.dxf.solid_fill == 1
    assert hatch.dxf.hatch_style == 0
    assert hatch.dxf.color == 7
    assert hatch.rgb == (255, 255, 255)
    assert len(hatch.paths) == 1
    boundary = hatch.paths[0]
    assert boundary.is_closed
    assert [tuple(vertex) for vertex in boundary.vertices] == [(*corner, 0) for corner in corners]
    assert outline.closed
    assert list(outline.get_points("xy")) == corners
    assert outline.dxf.color == 256


def test_centred_boxed_badge_without_leader_matches_anchor_gc5():
    doc = _dxf([BADGE])
    entities = _entities(doc)
    assert [entity.dxftype() for entity in entities] == ["HATCH", "LWPOLYLINE", "TEXT"]
    hatch, outline, text = entities
    _assert_box(hatch, outline, [(12, 17), (18, 17), (18, 21.5), (12, 21.5)])
    assert text.dxf.text == "1"
    assert text.dxf.height == 3
    assert text.dxf.style == "FF_TEXT"
    assert text.get_align_enum() == TextEntityAlignment.MIDDLE_CENTER
    assert tuple(text.dxf.align_point) == (15, 19.25, 0)
    assert text.dxf.color == 256
    layer = doc.layers.get("PART_NUMBERS")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (1, "CONTINUOUS", 18)


def test_shifted_boxed_badge_and_leader_match_anchor_gc5():
    badge = {**BADGE, "text": "2", "x": 31.5, "z": 25.25,
             "leader": {"x1": 31.5, "z1": 23, "x2": 31.5, "z2": 19.25}}
    entities = _entities(_dxf([badge]))
    assert [entity.dxftype() for entity in entities] == ["HATCH", "LWPOLYLINE", "TEXT", "LINE"]
    hatch, outline, text, leader = entities
    _assert_box(hatch, outline, [(28.5, 23), (34.5, 23), (34.5, 27.5), (28.5, 27.5)])
    assert text.dxf.text == "2"
    assert text.dxf.height == 3
    assert text.dxf.style == "FF_TEXT"
    assert text.get_align_enum() == TextEntityAlignment.MIDDLE_CENTER
    assert tuple(text.dxf.align_point) == (31.5, 25.25, 0)
    assert leader.dxftype() == "LINE"
    assert tuple(leader.dxf.start) == (31.5, 23, 0)
    assert tuple(leader.dxf.end) == (31.5, 19.25, 0)
    assert all(entity.dxf.color == 256 for entity in (outline, text, leader))


def test_boxed_badge_renders_in_draw_pdf_gc5():
    payload = copy.deepcopy(PAYLOAD)
    payload["elevations"] = payload["elevations"][:1]
    payload["elevations"][0]["partNumbers"] = [BADGE]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(draw(payload)["zip_base64"]))) as archive:
        assert archive.read("drawings.pdf").startswith(b"%PDF-")


def test_boxed_molding_text_matches_anchor_gc5():
    badge = {**BADGE, "text": "TK 7", "z": 2, "width": 9.6}
    del badge["leader"]
    entities = _entities(_dxf([badge]))
    assert [entity.dxftype() for entity in entities] == ["HATCH", "LWPOLYLINE", "TEXT"]
    _, _, text = entities
    assert text.dxf.text == "TK 7"
    assert text.dxf.height == 3
    assert text.dxf.style == "FF_TEXT"
    assert text.get_align_enum() == TextEntityAlignment.MIDDLE_CENTER
    assert tuple(text.dxf.align_point) == (15, 2, 0)
    assert text.dxf.color == 256


def test_omitted_badges_leave_empty_part_numbers_layer():
    doc = _dxf()
    layer = doc.layers.get("PART_NUMBERS")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (1, "CONTINUOUS", 18)
    assert _entities(doc) == []
    assert PayloadElevation.model_validate(PAYLOAD["elevations"][0]).partNumbers == []
    assert "NOTES" not in doc.layers
    assert PayloadElevation.model_validate(PAYLOAD["elevations"][0]).notes == []


def test_frame_includes_badge_below_fixture():
    doc = _dxf([{**BADGE, "z": -40}])
    bounds = bbox.extents(_entities(doc))
    assert doc.header["$EXTMIN"][1] == pytest.approx(bounds.extmin.y - 12)


def test_multiple_boxed_badges_keep_supplied_sizes_and_positions_at_other_plot_scale_gc5():
    badges = [BADGE, {**BADGE, "key": "round", "text": "9", "x": 30, "width": 4.5},
              {**BADGE, "key": "molding", "text": "TK 7", "x": 60, "width": 9.6}]
    entities = _entities(_dxf(badges, scale=48))
    assert [entity.dxftype() for entity in entities] == ["HATCH", "LWPOLYLINE", "TEXT"] * 3
    for badge, text in zip(badges, entities[2::3]):
        assert tuple(text.dxf.align_point) == (badge["x"], badge["z"], 0)
        assert text.dxf.text == badge["text"]
        assert text.dxf.height == 3
        assert text.dxf.style == "FF_TEXT"
        assert text.get_align_enum() == TextEntityAlignment.MIDDLE_CENTER
        assert text.dxf.color == 256


def test_badge_payload_rejects_unknown_keys_empty_text_and_nonpositive_sizes():
    invalid = [
        {"unknown": True}, {"text": ""}, {"width": 0}, {"width": -1},
        {"height": 0}, {"height": -1},
        {"leader": {"x1": 0, "z1": 0, "x2": 1, "z2": 1, "unknown": True}},
    ]
    for changes in invalid:
        with pytest.raises(ValidationError):
            PayloadPartNumber.model_validate({**BADGE, **changes})


@pytest.mark.parametrize(("max_width", "width_factor"), [(30, 1), (2, 0.5)])
def test_elevation_notes_fit_supplied_width_on_notes_layer_sl4(max_width, width_factor):
    doc = _dxf([BADGE], notes=[{**NOTE, "maxWidth": max_width}])
    entities = list(doc.modelspace().query('*[layer=="NOTES"]'))
    assert len(entities) == 1
    text = entities[0]
    assert text.dxftype() == "TEXT"
    assert text.dxf.text == "MAPLE BOX"
    assert text.dxf.height == 2.25
    assert text.dxf.style == "FF_TEXT"
    assert text.get_align_enum() == TextEntityAlignment.MIDDLE_CENTER
    assert tuple(text.dxf.align_point) == (NOTE["x"], NOTE["z"], 0)
    assert text.dxf.width == width_factor
    assert text.dxf.color == 256
    layer = doc.layers.get("NOTES")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (7, "CONTINUOUS", 18)
    modelspace = list(doc.modelspace())
    assert modelspace.index(text) > max(modelspace.index(entity) for entity in _entities(doc))


def test_elevation_notes_reject_unknown_parts_and_invalid_payloads_sl4():
    elevation = {**PAYLOAD["elevations"][0], "parts": [NOTE_PART]}
    with pytest.raises(ValidationError, match="Notes name unknown part ids: missing"):
        PayloadElevation.model_validate({**elevation, "notes": [{**NOTE, "partId": "missing"}]})
    for changes in ({"text": ""}, {"text": "x" * 81}, {"maxWidth": 0}, {"extra": True}):
        with pytest.raises(ValidationError):
            PayloadElevation.model_validate({**elevation, "notes": [{**NOTE, **changes}]})
